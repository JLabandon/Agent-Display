"""Async arbitration of OS observations, planner futures, and in-flight input."""
import asyncio
import contextlib
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    epoch: int
    observation_id: str
    task_id: str
    phase_seq: int
    kind: str
    payload: tuple


class Runtime:
    def __init__(self, transport, planner, record, *, allow_unverified=False,
                 cancel_planner=True, stream_seconds=35, replacement_grace=.25, settlement_timeout=20):
        self.transport = transport
        self.planner = planner
        self.record = record
        self.allow_unverified = allow_unverified
        self.cancel_planner = cancel_planner
        self.stream_seconds = stream_seconds
        self.replacement_grace = replacement_grace
        self.settlement_timeout = settlement_timeout
        self.planned_epoch = -1
        self.pending_input = None
        self.replacement_timer = None
        self.inbox = asyncio.Queue(maxsize=64)
        self.tasks = set()
        self.plans = {}
        self.epoch = 0
        self.current = None
        self.latest = None
        self.phase_seq = 0
        self.phase = "OBSERVE"
        self.connected = False
        self.needs_think = False
        self.baseline = 0
        self.covered_after = 0
        self.capture_sequence = -1
        self.minimum_revision = 0
        self.cursor = 0
        self.ready = False
        self.ready_head = 0
        self.inflight = False
        self.awaiting_final = False

    def log(self, event, **fields):
        self.record(dict(event=event, hostNs=time.monotonic_ns(), **fields))

    def spawn(self, coroutine):
        job = asyncio.create_task(coroutine)
        self.tasks.add(job)
        job.add_done_callback(self.tasks.discard)
        return job

    async def enqueue(self, kind, value):
        await asyncio.wait_for(self.inbox.put((kind, value)), 2)

    def replace(self):
        self.epoch += 1
        for epoch, job in tuple(self.plans.items()):
            if not job.done():
                self.log("planner_invalidated", obsoleteEpoch=epoch, epoch=self.epoch)
                if self.cancel_planner:
                    job.cancel()
        self.current = None

    def eligible(self, frame):
        metadata, image = frame
        return bool(image) and (
            metadata.get("freshnessStatus") == "VERIFIED"
            or (self.allow_unverified and metadata.get("freshnessStatus") == "UNVERIFIED")
        )

    def accept(self, frame):
        metadata, _ = frame
        sequence = metadata.get("captureSequence", -1)
        revision = metadata.get("interactionRevisionAtSnapshot", -1)
        if not self.eligible(frame) or revision < self.minimum_revision:
            return False
        if sequence <= self.capture_sequence:
            self.log("snapshot_out_of_order", sequence=sequence, current=self.capture_sequence)
            return False
        if self.current is not None and revision <= self.minimum_revision and metadata.get("trigger") == "PUSH":
            self.log("snapshot_same_revision", sequence=sequence, revision=revision)
            return False
        self.replace()
        self.current = self.latest = frame
        self.capture_sequence = sequence
        self.minimum_revision = revision
        self.log("snapshot_accepted", epoch=self.epoch, sequence=sequence, revision=revision,
                 observationId=metadata["observationId"], trigger=metadata.get("trigger"))
        return True

    def maybe_plan(self):
        if (self.phase != "THINK" or not self.ready or self.cursor < self.ready_head
                or self.inflight or self.awaiting_final or self.current is None):
            return
        if self.planned_epoch != self.epoch:
            epoch = self.epoch
            self.planned_epoch = epoch
            task = self.spawn(self.invoke_planner(epoch, self.phase_seq, self.current))
            self.plans[epoch] = task
            task.add_done_callback(lambda _: self.plans.pop(epoch, None))

    def await_replacement(self, reason):
        if self.replacement_timer is not None:
            self.replacement_timer.cancel()
        epoch = self.epoch

        async def after_grace():
            await asyncio.sleep(self.replacement_grace)
            await self.enqueue("replacement_missing", (epoch, reason))

        self.replacement_timer = self.spawn(after_grace())

    async def invoke_planner(self, epoch, phase_seq, frame):
        observation = frame[0]["observationId"]
        task_id = f"plan-{epoch}-{observation}"
        try:
            self.log("planner_started", epoch=epoch, phaseSeq=phase_seq, taskId=task_id,
                     observationId=observation, revision=frame[0]["interactionRevisionAtSnapshot"])
            decision = tuple(await self.planner(epoch, frame))
            if len(decision) == 2:
                kind, payload = "tap", decision
            else:
                kind, *payload = decision
                if kind != "swipe" or len(payload) != 5:
                    raise ValueError("Unsupported offline decision")
            await self.enqueue("plan", Plan(epoch, observation, task_id, phase_seq, kind, tuple(payload)))
        except asyncio.CancelledError:
            self.log("planner_cancelled", epoch=epoch, taskId=task_id)
            raise
        except Exception as error:
            await self.enqueue("planner_error", (epoch, error))

    async def observe_push(self):
        # The watcher may race the consumer, so reconnect from the last frame consumed by the loop.
        for attempt in range(2):
            try:
                async with contextlib.aclosing(
                        self.transport.watch(self.stream_seconds, self.phase_seq, self.cursor)) as stream:
                    async for frame in stream:
                        await self.enqueue("push", frame)
                raise EOFError("Push stream closed")
            except asyncio.CancelledError:
                raise
            except (EOFError, OSError, ValueError, RuntimeError, asyncio.TimeoutError) as error:
                await self.enqueue("stream_lost", (attempt, error))
                if attempt == 0:
                    await asyncio.sleep(.35)

    async def invoke_action(self, plan):
        try:
            self.pending_input = asyncio.create_task(asyncio.to_thread(
                self.transport.act, plan.observation_id, plan.phase_seq, plan.kind, *plan.payload))
            outcome = await asyncio.shield(self.pending_input)
            await self.enqueue("action", (plan, outcome))
        except Exception as error:
            # Only explicit pre-dispatch structure failures are eligible for replacement.
            reason = str(error).rsplit(":", 1)[-1].strip()
            if reason in {"STRUCTURE_UPDATE_PENDING", "ACTION_CONFIG_CHANGED", "PUSH_DISCONNECTED"}:
                await self.enqueue("action", (plan, {"dispatchStatus": reason}))
            else:
                self.log("input_transport_error", epoch=plan.epoch, outcome="UNKNOWN")
                await self.enqueue("fault", error)

    async def finish_observation(self, action, phase_seq):
        try:
            frame = await asyncio.to_thread(self.transport.pull_after, action["actionId"], phase_seq)
            await self.enqueue("final", (action, frame))
        except Exception as error:
            await self.enqueue("fault", error)

    async def start_think(self, subscribe):
        if not self.needs_think or (subscribe and not self.connected):
            return
        meta = self.current[0]
        covered_after = self.cursor
        try:
            control = await asyncio.to_thread(self.transport.think, meta, subscribe, covered_after)
        except RuntimeError as error:
            if subscribe or str(error).rsplit(":", 1)[-1].strip() != "THINK_BASELINE_STALE":
                raise
            # Pull-only has no replacement stream. Refresh once while still in OBSERVE.
            frame = await asyncio.to_thread(
                self.transport.pull_after, meta.get("afterActionId"), self.phase_seq)
            if frame[0]["phaseSeq"] != self.phase_seq or not self.accept(frame):
                raise RuntimeError("Pull-only baseline refresh lacks current evidence")
            meta = frame[0]
            self.log("pull_only_baseline_refresh", phaseSeq=self.phase_seq,
                     observationId=meta["observationId"])
            control = await asyncio.to_thread(self.transport.think, meta, False, covered_after)
        revision = meta["interactionRevisionAtSnapshot"]
        if (control["observationId"] != meta["observationId"]
                or control["coveredThroughRevision"] != revision
                or control["coveredAfterRevision"] != covered_after
                or control["phaseSeq"] <= self.phase_seq
                or control["phase"] != "THINK"):
            raise RuntimeError("THINK baseline does not match the accepted observation")
        self.phase, self.phase_seq = control["phase"], control["phaseSeq"]
        self.needs_think = False
        self.covered_after = covered_after
        self.baseline = self.cursor = revision
        self.ready_head = control["headRevision"] if subscribe else revision
        self.ready = not subscribe
        self.log("think_started", phaseSeq=self.phase_seq, coveredAfter=covered_after, coveredThrough=revision,
                 headRevision=control["headRevision"], observationId=meta["observationId"])
        self.maybe_plan()

    def handle_push(self, frame):
        metadata, _ = frame
        seq = metadata.get("phaseSeq")
        if self.phase != "THINK" or seq != self.phase_seq:
            self.log("obsolete_push", phaseSeq=seq, currentPhaseSeq=self.phase_seq,
                     eventRevision=metadata.get("eventRevision"))
            return
        if metadata.get("type") == "THINK_READY":
            if (metadata["resumeFromRevision"] != self.cursor
                    or metadata["coveredThroughRevision"] != self.baseline
                    or metadata["coveredAfterRevision"] != self.covered_after):
                raise RuntimeError("Push resumed outside the accepted phase coverage")
            self.ready_head = max(self.ready_head, metadata["headRevision"])
            self.ready = True
            self.log("think_ready", phaseSeq=seq, cursor=self.cursor, head=self.ready_head)
            if (self.current is None and self.latest is not None
                    and self.latest[0]["interactionRevisionAtSnapshot"] >= self.ready_head):
                self.current = self.latest
            if self.current is None:
                self.await_replacement("reconnect")
            self.maybe_plan()
            return
        revision = metadata.get("eventRevision", -1)
        if revision <= self.cursor:
            self.log("duplicate_event", eventRevision=revision, phaseSeq=seq)
            return
        if revision != self.cursor + 1:
            raise RuntimeError(f"Push event gap from {self.cursor} to {revision}")
        self.cursor = revision
        self.log("push_received", eventRevision=revision, status=metadata["freshnessStatus"],
                 phaseSeq=seq, snapshotRevision=metadata.get("interactionRevisionAtSnapshot"))
        if not self.accept(frame) and revision > self.minimum_revision:
            self.minimum_revision = revision
            self.replace()
            self.log("awaiting_replacement", eventRevision=revision, phaseSeq=seq)
            self.await_replacement(metadata["freshnessStatus"])
        self.maybe_plan()

    async def recover_before_dispatch(self, outcome, subscribe):
        if outcome.get("phase") != "OBSERVE":
            control = await asyncio.to_thread(self.transport.observe, self.phase_seq)
            outcome = control
        self.phase, self.phase_seq = outcome["phase"], outcome["phaseSeq"]
        frame = await asyncio.to_thread(self.transport.pull_after, None, self.phase_seq)
        if frame[0]["phaseSeq"] != self.phase_seq or not self.accept(frame):
            raise RuntimeError("Recovery observation lacks current evidence")
        self.log("recovery_pull", phaseSeq=self.phase_seq, observationId=frame[0]["observationId"])
        self.needs_think = True
        await self.start_think(subscribe)

    async def run(self, initial, *, subscribe, timeout=25, rounds=1):
        completed = []
        recovery_used = False
        if rounds < 1 or initial[0]["phase"] != "OBSERVE" or not self.accept(initial):
            raise RuntimeError("Initial observation lacks required evidence")
        self.phase_seq = initial[0]["phaseSeq"]
        self.cursor = initial[0]["interactionRevisionAtSnapshot"]
        self.needs_think = True
        if subscribe:
            self.spawn(self.observe_push())
        expires = time.monotonic() + timeout
        try:
            await self.start_think(subscribe)
            while True:
                remaining = expires - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Runtime deadline exceeded")
                kind, value = await asyncio.wait_for(self.inbox.get(), remaining)
                if kind == "push":
                    if value[0].get("type") == "READY":
                        self.connected = True
                        await self.start_think(subscribe)
                    else:
                        self.handle_push(value)
                elif kind == "plan":
                    plan = value
                    self.plans.pop(plan.epoch, None)
                    if (plan.epoch != self.epoch or plan.phase_seq != self.phase_seq
                            or self.current is None or self.inflight or not self.ready):
                        self.log("planner_result_discarded", epoch=plan.epoch, taskId=plan.task_id,
                                 currentEpoch=self.epoch)
                        continue
                    self.inflight = True
                    self.log("action_started", epoch=plan.epoch, phaseSeq=plan.phase_seq,
                             taskId=plan.task_id, observationId=plan.observation_id, kind=plan.kind)
                    self.spawn(self.invoke_action(plan))
                elif kind == "action":
                    plan, outcome = value
                    self.inflight = False
                    self.pending_input = None
                    self.log("action_result", epoch=plan.epoch, action=outcome)
                    status = outcome["dispatchStatus"]
                    if status == "INPUT_FINISHED":
                        if outcome.get("phase") != "OBSERVE" or outcome["phaseSeq"] <= self.phase_seq:
                            raise RuntimeError("Completed input did not advance to OBSERVE")
                        self.phase, self.phase_seq = outcome["phase"], outcome["phaseSeq"]
                        self.ready = False
                        self.awaiting_final = True
                        self.spawn(self.finish_observation(outcome, self.phase_seq))
                    elif status in {"STALE_OBSERVATION", "ACTION_CONFIG_CHANGED",
                                    "STRUCTURE_UPDATE_PENDING", "REJECTED_BEFORE_DISPATCH",
                                    "PUSH_DISCONNECTED"}:
                        if outcome.get("phase") == "OBSERVE" or not subscribe:
                            if recovery_used:
                                raise RuntimeError("Repeated pre-dispatch rejection: " + status)
                            recovery_used = True
                            await self.recover_before_dispatch(outcome, subscribe)
                        else:
                            if plan.epoch == self.epoch:
                                self.replace()
                            if self.current is None:
                                self.await_replacement(status)
                            self.maybe_plan()
                    else:
                        self.log("terminal_input", outcome=status)
                        raise RuntimeError("Input failed: " + status)
                elif kind == "final":
                    action, frame = value
                    if (frame[0]["phaseSeq"] != self.phase_seq or frame[0]["phase"] != "OBSERVE"
                            or frame[0].get("afterActionId") != action["actionId"]):
                        raise RuntimeError("Post-action observation is not bound to the action and phase")
                    if not self.accept(frame):
                        raise RuntimeError("Post-action observation lacks current evidence")
                    completed.append((action, frame))
                    self.awaiting_final = False
                    recovery_used = False
                    if len(completed) == rounds:
                        return completed[0] if rounds == 1 else completed
                    self.needs_think = True
                    await self.start_think(subscribe)
                elif kind == "replacement_missing":
                    epoch, reason = value
                    if (self.phase == "THINK" and epoch == self.epoch and self.current is None
                            and not self.inflight and not self.awaiting_final):
                        self.log("terminal_no_replacement", epoch=epoch, reason=reason)
                        raise RuntimeError(f"No replacement observation after {reason}")
                elif kind == "planner_error":
                    epoch, error = value
                    if epoch == self.epoch:
                        raise error
                    self.log("planner_error_obsolete", epoch=epoch)
                elif kind == "stream_lost":
                    attempt, error = value
                    self.ready = self.connected = False
                    if self.phase == "THINK":
                        self.replace()
                    self.log("stream_lost", attempt=attempt, cursor=self.cursor, phaseSeq=self.phase_seq)
                    if attempt:
                        raise error
                else:
                    raise value
        finally:
            jobs = tuple(self.tasks)
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            if self.pending_input is not None:
                self.log("input_settlement_started")
                try:
                    outcome = await asyncio.wait_for(
                        asyncio.shield(self.pending_input), self.settlement_timeout)
                    self.log("input_settled_after_stop", action=outcome)
                except Exception as error:
                    self.log("input_outcome_unknown_after_stop", reason=type(error).__name__)
            try:
                await asyncio.to_thread(self.transport.stop)
            except Exception as error:
                self.log("session_stop_unconfirmed", reason=type(error).__name__)
