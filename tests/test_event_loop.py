"""Use controllable futures and fake transport to exercise decision arbitration."""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from event_loop import Runtime


def frame(revision, sequence, identifier, **fields):
    return dict(observationId=str(sequence), captureStatus="CAPTURED", generation="test", displayId=1,
                trigger="PULL", **{"phase": "OBSERVE", "phaseSeq": 1, **fields}), b"fixture"


def pushed(revision, sequence, identifier, event_revision=None, phase_seq=2, head=None):
    metadata, image = frame(revision, sequence, identifier)
    metadata.update(trigger="PUSH", phase="THINK", phaseSeq=phase_seq)
    return metadata, image



class FakeClock:
    now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeDevice:
    def __init__(self):
        self.waiting = asyncio.Queue()
        self.loop = asyncio.get_running_loop()
        self.received = []
        self.responses = []
        self.watcher_closed = False
        self.lifecycle = []
        self.subscriptions = 0
        self.thought = []
        self.pulls = []
        self.stopped = False
        self.head = 1
        self.phase_seq = 1
        self.action_number = 0

    async def watch(self, seconds):
        self.subscriptions += 1
        try:
            yield dict(type="READY", phaseSeq=1), b""
            while (value := await self.waiting.get()) is not None:
                if isinstance(value, Exception):
                    raise value
                yield value
        finally:
            self.watcher_closed = True
            self.lifecycle.append("subscription_closed")

    def think(self, metadata, push):
        assert metadata["phaseSeq"] == self.phase_seq
        baseline = int(metadata["observationId"])
        self.phase_seq += 1
        self.thought.append((self.phase_seq, baseline))
        ready = dict(type="THINK_READY", phase="THINK", phaseSeq=self.phase_seq,
                     pending=self.head > baseline)
        if push:
            self.loop.call_soon_threadsafe(self.waiting.put_nowait, (ready, b""))
        return ready

    def act(self, source, phase_seq, kind, *payload):
        assert phase_seq == self.phase_seq
        self.received.append((*payload, source))
        status = self.responses.pop(0) if self.responses else "INPUT_FINISHED"
        self.action_number += 1
        if status == "INPUT_FINISHED":
            self.phase_seq += 2
            return dict(actionId=f"act-{self.action_number}", dispatchStatus=status,
                        phase="OBSERVE", phaseSeq=self.phase_seq)
        return dict(actionId=f"act-{self.action_number}", dispatchStatus=status,
                    phase="THINK", phaseSeq=self.phase_seq)

    def observe(self, phase_seq):
        assert phase_seq == self.phase_seq
        self.phase_seq += 1
        return dict(phase="OBSERVE", phaseSeq=self.phase_seq)

    def pull_after(self, after, seq):
        self.pulls.append((after, seq))
        return frame(4 + len(self.pulls) - 1, 5 + len(self.pulls) - 1, f"after-{seq}",
                     phaseSeq=seq, afterActionId=after)

    def stop(self):
        self.stopped = True
        self.lifecycle.append("stop")


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, cancel=False, head=1, rounds=1, subscribe=True, clock=None):
        self.device = FakeDevice()
        self.device.head = head
        self.futures = asyncio.Queue()
        self.logs = asyncio.Queue()
        self.history = []

        async def planner(epoch, obs):
            future = asyncio.get_running_loop().create_future()
            await self.futures.put((epoch, obs[0]["observationId"], future))
            return await future

        def record(value):
            self.history.append(value)
            self.logs.put_nowait(value)

        timing = {} if clock is None else dict(clock=clock)
        self.runtime = Runtime(self.device, planner, record, cancel_planner=cancel, **timing)
        self.job = asyncio.create_task(self.runtime.run(
            frame(1, 1, "1"), subscribe=subscribe, timeout=3, rounds=rounds))
        self.addAsyncCleanup(self.clean_up)
        if subscribe:
            await self.expect("think_ready")

    async def clean_up(self):
        if not self.job.done():
            self.job.cancel()
        await asyncio.gather(self.job, return_exceptions=True)

    async def next_plan(self):
        return await asyncio.wait_for(self.futures.get(), 1)

    async def expect(self, event):
        while True:
            item = await asyncio.wait_for(self.logs.get(), 1)
            if item["event"] == event:
                return item

    async def test_normal_completion_stops_before_closing_subscription(self):
        await self.start()
        _, _, decision = await self.next_plan()
        decision.set_result((1, 1))
        await self.job
        self.assertEqual(self.device.lifecycle, ["stop", "subscription_closed"])

    async def test_late_old_result_does_not_issue_input(self):
        await self.start()
        _, _, old = await self.next_plan()
        await self.device.waiting.put(pushed(2, 2, "2"))
        _, name, new = await self.next_plan()
        self.assertEqual(name, "2")
        old.set_result((1, 1))
        await self.expect("planner_result_discarded")
        new.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.received, [(2, 2, "2")])
        self.assertEqual(self.device.subscriptions, 1)
        self.assertTrue(self.device.watcher_closed)

    async def test_running_future_is_actually_cancelled(self):
        await self.start(cancel=True)
        _, _, old = await self.next_plan()
        await self.device.waiting.put(pushed(2, 2, "2"))
        await self.expect("planner_cancelled")
        self.assertTrue(old.cancelled())
        _, _, new = await self.next_plan()
        new.set_result((2, 2))
        await self.job

    async def test_stale_sequence_does_not_replace_latest_capture(self):
        await self.start()
        await self.next_plan()
        await self.device.waiting.put(pushed(3, 4, "2", event_revision=2))
        await self.expect("snapshot_accepted")
        await self.device.waiting.put(pushed(3, 3, "late", event_revision=3))
        await self.expect("obsolete_snapshot")
        _, name, new = await self.next_plan()
        self.assertEqual(name, "4")
        new.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.received, [(2, 2, "4")])

    async def test_ready_delivers_opening_changes_before_starting_first_plan(self):
        await self.start(head=3)
        self.assertTrue(self.futures.empty())
        await self.device.waiting.put(pushed(3, 3, "3"))
        _, name, current = await self.next_plan()
        self.assertEqual(name, "3")
        current.set_result((3, 3))
        await self.job
        self.assertEqual(self.device.received, [(3, 3, "3")])

    async def test_cancelling_loop_settles_in_flight_input(self):
        from threading import Event

        await self.start()
        entered, finish = Event(), Event()
        original = self.device.act

        def controlled_act(*args):
            entered.set()
            if not finish.wait(2):
                raise RuntimeError("test input did not settle")
            return original(*args)

        self.device.act = controlled_act
        _, _, old = await self.next_plan()
        old.set_result((1, 1))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            self.job.cancel()
            await self.expect("input_settlement_started")
            self.assertFalse(self.job.done())
        finally:
            finish.set()
        with self.assertRaises(asyncio.CancelledError):
            await self.job
        self.assertEqual((await self.expect("input_settled_after_stop"))["action"]["dispatchStatus"],
                         "INPUT_FINISHED")
        self.assertEqual(self.device.received, [(1, 1, "1")])
        self.assertEqual(self.runtime.plans, {})

    async def test_in_flight_action_cannot_overwrite_newer_push(self):
        from threading import Event

        await self.start()
        entered, finish = Event(), Event()
        original = self.device.act

        def controlled_act(*args):
            entered.set()
            if not finish.wait(2):
                raise RuntimeError("test input did not settle")
            return original(*args)

        self.device.act = controlled_act
        _, _, old = await self.next_plan()
        old.set_result((1, 1))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            await self.device.waiting.put(pushed(5, 6, "newer", event_revision=2))
            await self.expect("obsolete_push")
        finally:
            finish.set()
        await self.job
        self.assertEqual(self.device.received, [(1, 1, "1")])
        self.assertEqual(self.runtime.current[0]["observationId"], "5")

    async def test_serial_changes_release_obsolete_futures(self):
        await self.start(cancel=True)
        _, _, previous = await self.next_plan()
        for revision in range(2, 70):
            message = pushed(revision, revision, f"observation-{revision}")
            await self.device.waiting.put(message)
            _, _, current = await self.next_plan()
            self.assertTrue(previous.cancelled())
            self.assertLessEqual(len(self.runtime.plans), 1)
            previous = current
        previous.set_result((2, 2))
        self.device.pull_after = lambda after, seq: frame(69, 70, "after", phaseSeq=seq, afterActionId=after)
        await self.job
        self.assertEqual(self.device.received, [(2, 2, "69")])
        self.assertEqual(self.runtime.plans, {})

    async def test_partial_input_is_not_dispatched_again(self):
        await self.start()
        self.device.responses = ["PARTIAL_INPUT"]
        _, _, plan = await self.next_plan()
        plan.set_result((1, 1))
        with self.assertRaisesRegex(RuntimeError, "PARTIAL_INPUT"):
            await self.job
        self.assertEqual(self.device.received, [(1, 1, "1")])
        self.assertEqual(self.device.pulls, [])
        self.assertEqual((await self.expect("terminal_input"))["actionId"], "act-1")
        self.assertTrue(self.device.stopped)

    async def test_first_dispatch_abort_ends_without_retry(self):
        await self.start()
        self.device.responses = ["REJECTED_BEFORE_DISPATCH"]
        _, _, candidate = await self.next_plan()
        candidate.set_result((1, 1))
        with self.assertRaisesRegex(RuntimeError, "REJECTED_BEFORE_DISPATCH"):
            await self.job
        self.assertEqual(self.device.received, [(1, 1, "1")])
        self.assertEqual(self.device.pulls, [])

    async def test_old_packet_delivered_during_post_action_pull_is_ignored(self):
        from threading import Event

        await self.start()
        entered, finish = Event(), Event()
        original = self.device.pull_after

        def blocked_pull(*args):
            entered.set()
            if not finish.wait(2):
                raise RuntimeError("test observation did not finish")
            return original(*args)

        self.device.pull_after = blocked_pull
        _, _, first = await self.next_plan()
        first.set_result((1, 1))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            await self.device.waiting.put(pushed(2, 2, "in-transport"))
        finally:
            finish.set()
        action, frame_after = await self.job
        self.assertEqual(frame_after[0]["observationId"], "5")
        self.assertEqual(frame_after[0]["afterActionId"], action["actionId"])
        self.assertTrue(self.futures.empty())

    async def test_continuous_changes_do_not_extend_task_deadline(self):
        clock = FakeClock()
        await self.start(clock=clock, cancel=True)
        await self.next_plan()
        for revision in range(2, 5):
            await self.device.waiting.put(pushed(revision, revision, "update"))
            await self.expect("push_received")
            clock.advance(.75)
        clock.advance(1)
        await self.device.waiting.put(pushed(5, 5, "update"))
        with self.assertRaises(TimeoutError):
            await self.job
        self.assertEqual(self.device.received, [])

    async def test_terminal_think_and_source_overflow_never_retry_stream(self):
        for reason in ("DRAW_TIMEOUT", "SOURCE_OVERFLOW"):
            with self.subTest(reason=reason):
                await self.start()
                await self.next_plan()
                await self.device.waiting.put(RuntimeError(reason))
                with self.assertRaisesRegex(RuntimeError, reason):
                    await self.job
                self.assertEqual(self.device.subscriptions, 1)
                self.assertTrue(self.device.stopped)

    async def test_disconnect_during_in_flight_action_stops_only_this_task(self):
        from threading import Event

        await self.start()
        entered, finish = Event(), Event()
        old_action = self.device.act

        def pending_act(*args):
            entered.set()
            if not finish.wait(2):
                raise RuntimeError("input remained blocked")
            return old_action(*args)

        self.device.act = pending_act
        _, _, plan = await self.next_plan()
        plan.set_result((1, 1))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            await self.device.waiting.put(None)
            await self.expect("input_settlement_started")
        finally:
            finish.set()
        with self.assertRaisesRegex(EOFError, "SUBSCRIPTION_DISCONNECTED"):
            await self.job
        self.assertEqual(self.device.subscriptions, 1)
        self.assertEqual(self.device.thought, [(2, 1)])
        self.assertEqual(self.device.received, [(1, 1, "1")])
        self.assertEqual(self.device.pulls, [])
        self.assertTrue(self.device.stopped)

    async def test_captured_observation_allows_text_decision(self):
        await self.start(subscribe=False)
        _, _, decision = await self.next_plan()
        decision.set_result(("text", "sample"))
        action, image = await self.job
        self.assertEqual(self.device.received, [("sample", "1")])
        self.assertEqual(image[0]["afterActionId"], action["actionId"])

    async def test_cross_display_push_stops_without_input(self):
        await self.start()
        await self.next_plan()
        other = pushed(2, 2, "other")
        other[0]["displayId"] = 2
        await self.device.waiting.put(other)
        with self.assertRaisesRegex(ValueError, "Cross-session"):
            await self.job
        self.assertFalse(self.device.received)

    async def test_failed_capture_never_enters_planner(self):
        await self.start()
        await self.next_plan()
        failed = pushed(2, 2, "failed")
        failed[0].update(captureStatus="FAILED", messageWatermark=1, history=[dict(id=1)])
        await self.device.waiting.put(failed)
        with self.assertRaisesRegex(RuntimeError, "capture failed"):
            await self.job
        self.assertEqual(self.runtime.history.cursor, 0)
        self.assertFalse(self.device.received)

    async def test_pull_only_does_not_need_subscription(self):
        await self.start(head=4, subscribe=False)
        _, _, plan = await self.next_plan()
        plan.set_result(("swipe", 2, 3, 4, 5, 400))
        await self.job
        self.assertEqual(self.device.subscriptions, 0)
        self.assertEqual(self.device.received, [(2, 3, 4, 5, 400, "1")])
