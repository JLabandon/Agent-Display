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
    x: float
    y: float


class Runtime:
    def __init__(self, transport, planner, record, *, allow_unverified=False,
                 cancel_planner=True, stream_seconds=35):
        self.transport = transport
        self.planner = planner
        self.record = record
        self.allow_unverified = allow_unverified
        self.cancel_planner = cancel_planner
        self.stream_seconds = stream_seconds
        self.inbox = asyncio.Queue(maxsize=64)
        self.tasks = set()
        self.plans = {}
        self.epoch = 0
        self.current = None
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
        self.current = frame
        self.capture_sequence = sequence
        self.minimum_revision = revision
        self.log("snapshot_accepted", epoch=self.epoch, sequence=sequence, revision=revision,
                 observationId=metadata["observationId"], trigger=metadata.get("trigger"))
        self.maybe_plan()
        return True

    def maybe_plan(self):
        if (not self.ready or self.cursor < self.ready_head or self.inflight
                or self.awaiting_final or self.current is None):
            return
        if self.epoch not in self.plans:
            self.plans[self.epoch] = self.spawn(self.invoke_planner(self.epoch, self.current))

    async def invoke_planner(self, epoch, frame):
        observation = frame[0]["observationId"]
        task_id = f"plan-{epoch}-{observation}"
        self.log("planner_started", epoch=epoch, taskId=task_id, observationId=observation)
        try:
            x, y = await self.planner(epoch, frame)
            await self.enqueue("plan", Plan(epoch, observation, task_id, x, y))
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
                        self.transport.watch(self.stream_seconds, self.cursor)) as stream:
                    async for frame in stream:
                        await self.enqueue("push", frame)
                raise EOFError("Push stream closed")
            except asyncio.CancelledError:
                raise
            except (EOFError, OSError, ValueError, RuntimeError, asyncio.TimeoutError) as error:
                await self.enqueue("stream_lost", (attempt, error))
                if attempt == 0:
                    await asyncio.sleep(.2)

    async def invoke_action(self, plan):
        try:
            outcome = await asyncio.to_thread(
                self.transport.act, plan.x, plan.y, plan.observation_id)
            await self.enqueue("action", (plan, outcome))
        except Exception as error:
            await self.enqueue("fault", error)

    async def finish_observation(self, action):
        try:
            frame = await asyncio.to_thread(self.transport.pull_after, action["actionId"])
            await self.enqueue("final", (action, frame))
        except Exception as error:
            await self.enqueue("fault", error)

    def handle_push(self, frame):
        metadata, _ = frame
        if metadata.get("type") == "READY":
            if metadata.get("resumeFromRevision", -1) > self.cursor:
                raise RuntimeError("Push READY skipped the requested revision")
            self.ready_head = metadata.get("headRevision", self.cursor)
            self.ready = True
            if self.current is None and self.cursor >= self.ready_head and not self.awaiting_final:
                self.spawn(self.refresh_after_reconnect())
            self.maybe_plan()
            return
        revision = metadata.get("eventRevision", -1)
        if revision <= self.cursor:
            self.log("duplicate_event", eventRevision=revision)
            return
        if revision != self.cursor + 1:
            raise RuntimeError(f"Push event gap from {self.cursor} to {revision}")
        self.cursor = revision
        self.log("push_received", eventRevision=revision, status=metadata["freshnessStatus"],
                 snapshotRevision=metadata.get("interactionRevisionAtSnapshot"))
        if not self.accept(frame) and revision > self.minimum_revision:
            self.minimum_revision = revision
            self.replace()
            self.log("awaiting_replacement", eventRevision=revision)
        self.maybe_plan()

    async def refresh_after_reconnect(self):
        try:
            await self.enqueue("recovered", await asyncio.to_thread(self.transport.pull_after, None))
        except Exception as error:
            await self.enqueue("fault", error)

    async def run(self, initial, *, subscribe, timeout=25):
        if not self.accept(initial):
            raise RuntimeError("Initial observation lacks required evidence")
        self.ready = not subscribe
        if subscribe:
            self.cursor = initial[0]["interactionRevisionAtSnapshot"]
            self.spawn(self.observe_push())
        self.maybe_plan()
        expires = time.monotonic() + timeout
        try:
            while True:
                remaining = expires - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Runtime deadline exceeded")
                kind, value = await asyncio.wait_for(self.inbox.get(), remaining)
                if kind == "push":
                    self.handle_push(value)
                elif kind == "plan":
                    plan = value
                    self.plans.pop(plan.epoch, None)
                    if plan.epoch != self.epoch or self.current is None or self.inflight or not self.ready:
                        self.log("planner_result_discarded", epoch=plan.epoch, taskId=plan.task_id,
                                 currentEpoch=self.epoch)
                        continue
                    self.inflight = True
                    self.log("action_started", epoch=plan.epoch, taskId=plan.task_id,
                             observationId=plan.observation_id)
                    self.spawn(self.invoke_action(plan))
                elif kind == "action":
                    plan, outcome = value
                    self.inflight = False
                    self.log("action_result", epoch=plan.epoch, action=outcome)
                    if outcome["dispatchStatus"] == "INPUT_FINISHED":
                        self.awaiting_final = True
                        self.spawn(self.finish_observation(outcome))
                    elif (subscribe and outcome["dispatchStatus"]
                          in {"STALE_OBSERVATION", "ACTION_CONFIG_CHANGED"}):
                        if plan.epoch == self.epoch:
                            self.replace()
                        self.maybe_plan()
                    else:
                        raise RuntimeError("Input failed: " + outcome["dispatchStatus"])
                elif kind == "final":
                    action, frame = value
                    if not self.eligible(frame):
                        raise RuntimeError("Post-action observation lacks required evidence")
                    if frame[0].get("afterActionId") != action["actionId"]:
                        raise RuntimeError("Post-action observation is not bound to the action")
                    return action, frame
                elif kind == "recovered":
                    self.accept(value)
                elif kind == "planner_error":
                    epoch, error = value
                    if epoch == self.epoch:
                        raise error
                    self.log("planner_error_obsolete", epoch=epoch)
                elif kind == "stream_lost":
                    attempt, error = value
                    self.ready = False
                    self.replace()
                    self.log("stream_lost", attempt=attempt, cursor=self.cursor)
                    if attempt:
                        raise error
                else:
                    raise value
        finally:
            jobs = tuple(self.tasks)
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
