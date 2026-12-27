"""Arbitrate observations, offline plans, and a single in-flight action."""
import asyncio
import contextlib
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    epoch: int
    phase_seq: int
    observation: str
    kind: str
    payload: tuple


class History:
    """Candidates read the tail. Only the submitted plan consumes it."""

    def __init__(self):
        self.scope = None
        self.cursor = self.seen = 0

    def commit(self, high):
        if high != self.seen:
            raise ValueError("Plan watermark differs from the current observation")
        self.cursor = high

    def deliver(self, frame):
        metadata, image = frame
        scope = (metadata.get("generation"), metadata.get("displayId"))
        if self.scope is not None and scope != self.scope:
            raise ValueError("Cross-session history")
        tail = metadata.get("history", [])
        high = metadata.get("messageWatermark", 0)
        floor = metadata.get("historyEvicted", 0)
        if (not 0 <= floor <= high or high < self.seen or high - floor != len(tail)
                or any(item["id"] != i for i, item in enumerate(tail, floor + 1))):
            raise ValueError("Invalid history range")
        messages = [dict(item, historical=True) for item in tail if item["id"] > self.cursor]
        result = dict(metadata, messages=messages, missedHistory=max(0, floor - self.cursor))
        result.pop("history", None)
        self.scope, self.seen = scope, high
        return result, image


class Runtime:
    def __init__(self, transport, planner, record, *, cancel_planner=True,
                 settlement_timeout=20, clock=time.monotonic):
        self.transport, self.planner, self.record = transport, planner, record
        self.cancel_planner = cancel_planner
        self.settlement_timeout = settlement_timeout
        self.clock = clock
        self.history = History()
        self.inbox = asyncio.Queue(maxsize=2)
        self.tasks = set()
        self.plans = {}
        self.pending_input = None
        self.phase = "OBSERVE"
        self.phase_seq = self.epoch = 0
        self.capture_sequence = -1
        self.current = None
        self.planned_epoch = -1
        self.scope = None
        self.ready = False

    def log(self, event, **fields):
        self.record(dict(event=event, hostNs=time.monotonic_ns(), **fields))

    def spawn(self, coroutine):
        job = asyncio.create_task(coroutine)
        self.tasks.add(job)
        job.add_done_callback(self.tasks.discard)
        return job

    async def read_stream(self, seconds):
        try:
            async with contextlib.aclosing(self.transport.watch(seconds)) as stream:
                async for frame in stream:
                    await self.inbox.put(("push", frame))
            raise EOFError("SUBSCRIPTION_DISCONNECTED")
        except (EOFError, OSError, RuntimeError, ValueError, asyncio.TimeoutError) as error:
            await self.inbox.put(("fault", error))

    def invalidate(self):
        if self.epoch in self.plans and not self.plans[self.epoch].done():
            self.log("planner_invalidated", epoch=self.epoch, phaseSeq=self.phase_seq)
        self.epoch += 1
        if self.cancel_planner:
            for task in tuple(self.plans.values()):
                task.cancel()
        self.current = None

    def accept(self, frame):
        metadata, image = frame
        scope = (metadata["generation"], metadata["displayId"])
        if self.scope is not None and self.scope != scope:
            raise ValueError("Cross-session observation")
        if not image or metadata.get("captureStatus") != "CAPTURED":
            raise RuntimeError("Observation capture failed")
        sequence = int(metadata["observationId"])
        if sequence <= self.capture_sequence:
            return False
        self.scope = scope
        self.invalidate()
        self.current = frame
        self.capture_sequence = sequence
        self.log("snapshot_accepted", epoch=self.epoch, phaseSeq=metadata["phaseSeq"],
                 observationId=metadata["observationId"], trigger=metadata.get("trigger"))
        return True

    def maybe_plan(self):
        if (self.phase != "THINK" or not self.ready or self.pending_input is not None
                or self.current is None or self.planned_epoch == self.epoch):
            return
        if len(self.plans) >= 8:
            raise RuntimeError("Too many outstanding plans")
        epoch = self.planned_epoch = self.epoch
        job = self.spawn(self.plan(epoch, self.phase_seq, self.current))
        self.plans[epoch] = job
        job.add_done_callback(lambda _: self.plans.pop(epoch, None))

    async def plan(self, epoch, phase_seq, frame):
        observation = frame[0]["observationId"]
        try:
            if epoch != self.epoch or phase_seq != self.phase_seq:
                return
            frame = self.history.deliver(frame)
            self.log("planner_started", epoch=epoch, phaseSeq=phase_seq, observationId=observation,
                     messageIds=[item["id"] for item in frame[0]["messages"]],
                     watermark=self.history.seen, missedHistory=frame[0]["missedHistory"])
            decision = tuple(await self.planner(epoch, frame))
            if len(decision) == 2 and not isinstance(decision[0], str):
                kind, payload = "tap", decision
            elif decision and isinstance(decision[0], str):
                kind, *payload = decision
                if len(payload) != {"tap": 2, "swipe": 5, "text": 1}.get(kind):
                    raise ValueError("Unsupported offline decision")
            else:
                raise ValueError("Unsupported offline decision")
            await self.inbox.put(("plan", Plan(epoch, phase_seq, observation, kind, tuple(payload))))
        except asyncio.CancelledError:
            self.log("planner_cancelled", epoch=epoch)
            raise
        except Exception as error:
            await self.inbox.put(("planner_error", (epoch, error)))

    def remaining(self):
        remaining = self.expires - self.clock()
        if remaining <= 0:
            raise TimeoutError("Runtime deadline exceeded")
        return remaining

    async def receive(self):
        remaining = self.remaining()
        return await asyncio.wait_for(self.inbox.get(), remaining)

    async def device_call(self, operation, *args):
        remaining = self.remaining()
        return await asyncio.wait_for(asyncio.to_thread(operation, *args), remaining)

    async def start_think(self, subscribe):
        metadata = self.current[0]
        control = await self.device_call(self.transport.think, metadata, subscribe)
        if control["phase"] != "THINK" or control["phaseSeq"] != self.phase_seq + 1:
            raise RuntimeError("Wrong THINK phase")
        self.phase, self.phase_seq = "THINK", control["phaseSeq"]
        self.ready = not subscribe
        self.log("think_started", phaseSeq=self.phase_seq, observationId=metadata["observationId"])

    def receive_push(self, frame):
        metadata, image = frame
        seq = metadata["phaseSeq"]
        if seq < self.phase_seq or self.pending_input is not None:
            self.log("obsolete_push", phaseSeq=seq)
            return
        if self.phase != "THINK" or seq != self.phase_seq or metadata["phase"] != "THINK":
            raise RuntimeError("Unexpected Push phase")
        if metadata.get("type") == "THINK_READY":
            if self.ready or image:
                raise RuntimeError("Bad THINK handshake")
            self.ready = True
            if metadata["pending"]:
                self.invalidate()
            self.log("think_ready", phaseSeq=seq)
            return
        if not self.ready or metadata.get("trigger") != "PUSH":
            raise RuntimeError("Unexpected Push packet")
        self.log("push_received", phaseSeq=seq)
        if not self.accept(frame):
            self.log("obsolete_snapshot", phaseSeq=seq)

    async def complete_action(self, pending):
        try:
            await self.inbox.put(("action", await asyncio.shield(pending)))
        except Exception as error:
            await self.inbox.put(("fault", error))

    async def take_observation(self, outcome):
        if outcome["phase"] != "OBSERVE" or outcome["phaseSeq"] <= self.phase_seq:
            raise RuntimeError("Expected OBSERVE after input")
        self.phase, self.phase_seq = "OBSERVE", outcome["phaseSeq"]
        self.ready = False
        action = outcome.get("actionId")
        frame = await self.device_call(self.transport.pull_after, action, self.phase_seq)
        metadata = frame[0]
        if (metadata["phase"] != "OBSERVE" or metadata["phaseSeq"] != self.phase_seq
                or metadata.get("afterActionId") != action):
            raise RuntimeError("Pull does not match OBSERVE or its action")
        return frame

    async def stop_session(self):
        try:
            stopped = await asyncio.to_thread(self.transport.stop)
            self.log("session_stopped", summary=stopped)
        except Exception as error:
            self.log("session_stop_unconfirmed", reason=str(error))

    async def run(self, initial, *, subscribe, timeout=25, rounds=1):
        completed = 0
        stop_requested = False
        self.expires = self.clock() + timeout
        try:
            if rounds < 1 or initial[0]["phase"] != "OBSERVE" or not self.accept(initial):
                raise RuntimeError("Invalid initial observation")
            self.phase_seq = initial[0]["phaseSeq"]
            del initial
            if subscribe:
                self.spawn(self.read_stream(min(120, max(1, int(timeout) + 1))))
                kind, payload = await self.receive()
                if kind == "fault":
                    raise payload
                ready, image = payload
                if image or ready.get("type") != "READY" or ready["phaseSeq"] != self.phase_seq:
                    raise RuntimeError("Invalid subscription handshake")
            await self.start_think(subscribe)
            while True:
                self.maybe_plan()
                kind, value = await self.receive()
                if kind == "fault":
                    if self.pending_input is not None:
                        self.log("input_outcome_pending", reason=str(value),
                                 actionId=getattr(value, "action_id", None))
                    raise value
                if kind == "push":
                    self.receive_push(value)
                elif kind == "plan":
                    if (value.epoch != self.epoch or value.phase_seq != self.phase_seq
                            or self.current is None or self.pending_input is not None):
                        self.log("planner_result_discarded", epoch=value.epoch, phaseSeq=value.phase_seq)
                        continue
                    metadata = self.current[0]
                    previous = self.history.cursor
                    self.history.commit(metadata.get("messageWatermark", 0))
                    self.pending_input = asyncio.create_task(asyncio.to_thread(
                        self.transport.act, value.observation, value.phase_seq, value.kind, *value.payload))
                    self.log("action_started", epoch=value.epoch, phaseSeq=value.phase_seq,
                             observationId=value.observation, kind=value.kind,
                             committedWatermark=self.history.cursor,
                             missedHistory=max(0, metadata.get("historyEvicted", 0) - previous))
                    self.spawn(self.complete_action(self.pending_input))
                elif kind == "action":
                    self.pending_input = None
                    self.log("action_result", phaseSeq=self.phase_seq, action=value)
                    status = value["dispatchStatus"]
                    if status == "INPUT_FINISHED":
                        frame = await self.take_observation(value)
                        if not self.accept(frame):
                            raise RuntimeError("Post-action observation lacks current evidence")
                        completed += 1
                        self.log("round_complete", action=value,
                                 observationId=frame[0]["observationId"],
                                 captureStartNs=frame[0].get("captureStartNs"))
                        if completed == rounds:
                            # Let the guest record the explicit stop while the subscription is open.
                            stop_requested = True
                            await self.stop_session()
                            return value, frame
                        del frame
                        await self.start_think(subscribe)
                    else:
                        self.log("terminal_input", outcome=status, actionId=value.get("actionId"))
                        raise RuntimeError("Input failed: " + status)
                elif kind == "planner_error":
                    epoch, error = value
                    if epoch == self.epoch:
                        raise error
        except Exception as error:
            self.log("task_failed", phaseSeq=self.phase_seq, reason=str(error))
            raise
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
                    self.log("input_outcome_unknown_after_stop", reason=str(error),
                             actionId=getattr(error, "action_id", None))
            if not stop_requested:
                await self.stop_session()
