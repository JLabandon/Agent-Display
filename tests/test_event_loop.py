"""Use controllable futures and fake transport to exercise decision arbitration."""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from event_loop import Runtime


def frame(revision, sequence, identifier, **fields):
    return dict(observationId=identifier, captureSequence=sequence,
                interactionRevisionAtSnapshot=revision, freshnessStatus="VERIFIED",
                trigger="PULL", **{"phase": "OBSERVE", "phaseSeq": 1, **fields}), b"fixture"


def pushed(revision, sequence, identifier, event_revision=None, phase_seq=2):
    metadata, image = frame(revision, sequence, identifier)
    metadata.update(trigger="PUSH", phase="THINK", phaseSeq=phase_seq,
                    eventRevision=event_revision or revision)
    return metadata, image


def replacement(head, cursor):
    return dict(replacementState="PENDING" if head > cursor else "NO_SUCCESSOR",
                replacementExpectedRevision=head, replacementBudgetMs=7250 if head > cursor else 0)


def failed_event(revision, reason, head=None):
    return dict(eventRevision=revision, phaseSeq=2, freshnessStatus="FAILED", error=reason,
                **replacement(revision if head is None else head, revision)), b""


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.waiters = []

    def __call__(self):
        return self.now

    async def sleep(self, delay):
        if delay <= 0:
            return
        waiter = asyncio.get_running_loop().create_future()
        self.waiters.append((self.now + delay, waiter))
        await waiter

    def advance(self, seconds):
        self.now += seconds
        for deadline, waiter in self.waiters:
            if self.now >= deadline and not waiter.done():
                waiter.set_result(None)


class FakeDevice:
    def __init__(self):
        self.waiting = asyncio.Queue()
        self.loop = asyncio.get_running_loop()
        self.received = []
        self.responses = []
        self.watcher_closed = False
        self.requested_after = []
        self.thought = []
        self.pulls = []
        self.stopped = False
        self.head = 1
        self.phase_seq = 1
        self.action_number = 0

    async def watch(self, seconds, phase_seq, after):
        self.requested_after.append(after)
        try:
            while (value := await self.waiting.get()) is not None:
                yield value
        finally:
            self.watcher_closed = True

    def think(self, metadata, push, covered_after):
        assert metadata["phaseSeq"] == self.phase_seq
        baseline = metadata["interactionRevisionAtSnapshot"]
        if not push and self.head > baseline:
            raise RuntimeError("THINK_BASELINE_STALE")
        self.phase_seq += 1
        self.thought.append((self.phase_seq, baseline))
        ready = dict(type="THINK_READY", phase="THINK", phaseSeq=self.phase_seq,
                     observationId=metadata["observationId"], coveredThroughRevision=baseline,
                     coveredAfterRevision=covered_after,
                     resumeFromRevision=baseline, headRevision=max(baseline, self.head),
                     **replacement(max(baseline, self.head), baseline))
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

    def replacement(self, phase_seq, cursor, reason):
        assert phase_seq == self.phase_seq
        return replacement(max(cursor, self.head), cursor)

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

        timing = {} if clock is None else dict(clock=clock, sleep=clock.sleep)
        self.runtime = Runtime(self.device, planner, record, cancel_planner=cancel, **timing)
        self.job = asyncio.create_task(self.runtime.run(
            frame(1, 1, "old"), subscribe=subscribe, timeout=3, rounds=rounds))
        self.addAsyncCleanup(self.clean_up)
        if subscribe:
            await self.ready(head)
            await self.expect("think_ready")

    async def clean_up(self):
        if not self.job.done():
            self.job.cancel()
        await asyncio.gather(self.job, return_exceptions=True)

    async def ready(self, head):
        await self.device.waiting.put((dict(type="READY", resumeFromRevision=1,
                                            headRevision=head), b""))

    async def next_plan(self):
        return await asyncio.wait_for(self.futures.get(), 1)

    async def expect(self, event):
        while True:
            item = await asyncio.wait_for(self.logs.get(), 1)
            if item["event"] == event:
                return item

    async def test_late_old_result_does_not_issue_input(self):
        await self.start()
        _, _, old = await self.next_plan()
        await self.device.waiting.put(pushed(2, 2, "new"))
        _, name, new = await self.next_plan()
        self.assertEqual(name, "new")
        old.set_result((1, 1))
        await self.expect("planner_result_discarded")
        new.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.received, [(2, 2, "new")])
        self.assertEqual(self.device.requested_after, [1])
        self.assertTrue(self.device.watcher_closed)

    async def test_running_future_is_actually_cancelled(self):
        await self.start(cancel=True)
        _, _, old = await self.next_plan()
        await self.device.waiting.put(pushed(2, 2, "new"))
        await self.expect("planner_cancelled")
        self.assertTrue(old.cancelled())
        _, _, new = await self.next_plan()
        new.set_result((2, 2))
        await self.job

    async def test_superseded_event_invalidates_until_image(self):
        await self.start()
        _, _, old = await self.next_plan()
        await self.device.waiting.put(failed_event(2, "SUPERSEDED", head=3))
        await self.expect("awaiting_replacement")
        old.set_result((1, 1))
        await self.expect("planner_result_discarded")
        await self.device.waiting.put(pushed(3, 3, "new"))
        _, _, new = await self.next_plan()
        new.set_result((2, 2))
        await self.job
        self.assertEqual(len(self.device.received), 1)

    async def test_gap_fails_without_dispatch(self):
        await self.start()
        await self.next_plan()
        await self.device.waiting.put(pushed(3, 2, "gap"))
        with self.assertRaisesRegex(RuntimeError, "event gap"):
            await self.job
        self.assertEqual(self.device.received, [])

    async def test_gate_reject_waits_for_replacement(self):
        await self.start()
        self.device.responses = ["STALE_OBSERVATION"]
        self.device.head = 2
        _, _, old = await self.next_plan()
        old.set_result((1, 1))
        await self.expect("action_result")
        await self.device.waiting.put(pushed(2, 2, "new"))
        _, _, new = await self.next_plan()
        new.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.received, [(1, 1, "old"), (2, 2, "new")])

    async def test_stale_sequence_does_not_replace_latest_capture(self):
        await self.start()
        await self.next_plan()
        await self.device.waiting.put(pushed(3, 4, "new", event_revision=2))
        _, _, new = await self.next_plan()
        await self.device.waiting.put(pushed(3, 3, "late", event_revision=3))
        await self.expect("snapshot_out_of_order")
        new.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.received, [(2, 2, "new")])

    async def test_ready_replays_changes_before_starting_first_plan(self):
        await self.start(head=3)
        await self.device.waiting.put(failed_event(2, "SUPERSEDED", head=3))
        await self.expect("awaiting_replacement")
        self.assertTrue(self.futures.empty())
        await self.device.waiting.put(pushed(3, 3, "replacement"))
        _, name, current = await self.next_plan()
        self.assertEqual(name, "replacement")
        current.set_result((3, 3))
        await self.job
        self.assertEqual(self.device.received, [(3, 3, "replacement")])

    async def test_last_failed_push_terminates_without_input(self):
        await self.start(cancel=True)
        _, _, old = await self.next_plan()
        await self.device.waiting.put(failed_event(2, "CAPTURE_FAILED"))
        with self.assertRaisesRegex(RuntimeError, "No replacement observation after CAPTURE_FAILED"):
            await self.job
        self.assertTrue(old.cancelled())
        self.assertEqual(self.device.received, [])
        self.assertEqual(self.runtime.plans, {})

    async def test_gate_reject_without_successor_recovers_once_then_stops(self):
        await self.start()
        self.device.responses = ["STRUCTURE_UPDATE_PENDING", "STRUCTURE_UPDATE_PENDING"]
        _, _, old = await self.next_plan()
        old.set_result((1, 1))
        _, observed, recovered = await self.next_plan()
        self.assertEqual(observed, "after-3")
        recovered.set_result((2, 2))
        with self.assertRaisesRegex(RuntimeError, "Repeated pre-dispatch rejection"):
            await self.job
        self.assertEqual(self.device.received, [(1, 1, "old"), (2, 2, "after-3")])
        self.assertEqual(self.device.pulls, [(None, 3)])
        await self.expect("terminal_no_replacement")

    async def test_reconnect_stops_on_journal_overflow(self):
        await self.start(cancel=True)
        await self.next_plan()
        await self.device.waiting.put(None)
        await self.expect("stream_lost")

        async def overflowing_watch(seconds, phase_seq, after):
            self.device.requested_after.append(after)
            if False:
                yield None
            raise RuntimeError("EVENT_HISTORY_OVERFLOW")

        self.device.watch = overflowing_watch
        with self.assertRaisesRegex(RuntimeError, "EVENT_HISTORY_OVERFLOW"):
            await self.job
        self.assertEqual(self.device.requested_after, [1, 1])
        self.assertEqual(self.device.received, [])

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
        self.assertEqual(self.device.received, [(1, 1, "old")])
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
            await self.expect("push_received")
            new = await self.expect("snapshot_accepted")
            self.assertEqual(new["observationId"], "newer")
        finally:
            finish.set()
        with self.assertRaisesRegex(RuntimeError, "lacks current evidence"):
            await self.job
        self.assertEqual(self.device.received, [(1, 1, "old")])
        self.assertEqual(self.runtime.current[0]["observationId"], "newer")

    async def test_duplicate_event_and_serial_replacements_release_futures(self):
        await self.start(cancel=True)
        _, _, previous = await self.next_plan()
        for revision in range(2, 30):
            message = pushed(revision, revision, f"observation-{revision}")
            await self.device.waiting.put(message)
            _, _, current = await self.next_plan()
            self.assertTrue(previous.cancelled())
            await self.device.waiting.put(message)
            await self.expect("duplicate_event")
            self.assertLessEqual(len(self.runtime.plans), 1)
            previous = current
        previous.set_result((2, 2))
        self.device.pull_after = lambda after, seq: frame(29, 30, "after", phaseSeq=seq, afterActionId=after)
        await self.job
        self.assertEqual(self.device.received, [(2, 2, "observation-29")])
        self.assertEqual(self.runtime.plans, {})

    async def test_two_rounds_skip_revisions_covered_by_post_action_pull(self):
        await self.start(rounds=2)
        _, _, first = await self.next_plan()
        self.device.pull_after = lambda after, seq: frame(
            35 if seq == 4 else 42, 5 if seq == 4 else 7, f"after-{seq}",
            phaseSeq=seq, afterActionId=after)
        first.set_result((1, 1))
        _, name, next_round_old = await self.next_plan()
        self.assertEqual(name, "after-4")
        self.assertEqual(self.device.thought, [(2, 1), (5, 35)])
        await self.device.waiting.put(pushed(2, 3, "late-old-phase", phase_seq=2))
        await self.expect("obsolete_push")
        await self.device.waiting.put(pushed(36, 6, "successor", phase_seq=5))
        _, name, next_round = await self.next_plan()
        self.assertEqual(name, "successor")
        next_round_old.set_result((9, 9))
        await self.expect("planner_result_discarded")
        next_round.set_result(("swipe", 1, 2, 1, 7, 520))
        output = await self.job
        self.assertEqual([pair[0]["actionId"] for pair in output], ["act-1", "act-2"])
        self.assertEqual([pair[1][0]["phaseSeq"] for pair in output], [4, 7])
        self.assertEqual(len(self.device.thought), 2)
        self.assertEqual(self.device.received, [(1, 1, "old"), (1, 2, 1, 7, 520, "successor")])
        self.assertTrue(self.device.stopped)

    async def test_pull_only_reenters_observe_after_pre_dispatch_rejection(self):
        await self.start(subscribe=False)
        self.device.responses = ["STALE_OBSERVATION"]
        _, _, first = await self.next_plan()
        first.set_result((1, 1))
        _, name, second = await self.next_plan()
        self.assertEqual(name, "after-3")
        second.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.pulls, [(None, 3), ("act-2", 6)])
        self.assertEqual(self.device.requested_after, [])

    async def test_partial_input_is_not_dispatched_again(self):
        await self.start()
        self.device.responses = ["PARTIAL_INPUT"]
        _, _, plan = await self.next_plan()
        plan.set_result((1, 1))
        with self.assertRaisesRegex(RuntimeError, "PARTIAL_INPUT"):
            await self.job
        self.assertEqual(self.device.received, [(1, 1, "old")])
        self.assertEqual(self.device.pulls, [])
        self.assertEqual((await self.expect("terminal_input"))["actionId"], "act-1")
        self.assertTrue(self.device.stopped)

    async def test_pull_only_refreshes_a_raced_baseline_before_planning(self):
        await self.start(subscribe=False, head=2)
        _, name, decision = await self.next_plan()
        self.assertEqual(name, "after-1")
        self.assertEqual(self.device.pulls, [(None, 1)])
        decision.set_result((1, 1))
        await self.job
        self.assertEqual(self.device.received, [(1, 1, "after-1")])

    async def test_first_dispatch_abort_draws_from_the_new_observe_phase(self):
        await self.start()
        original = self.device.act

        def abort_first(source, phase_seq, kind, *payload):
            if self.device.received:
                return original(source, phase_seq, kind, *payload)
            self.device.received.append((*payload, source))
            self.device.phase_seq += 2
            return dict(dispatchStatus="REJECTED_BEFORE_DISPATCH", phase="OBSERVE",
                        phaseSeq=self.device.phase_seq)

        self.device.act = abort_first
        _, _, first = await self.next_plan()
        first.set_result((1, 1))
        _, name, recovered = await self.next_plan()
        self.assertEqual(name, "after-4")
        self.assertEqual(self.device.pulls, [(None, 4)])
        recovered.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.received, [(1, 1, "old"), (2, 2, "after-4")])
        self.assertEqual(self.device.thought, [(2, 1), (5, 4)])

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
            self.assertEqual((await self.expect("obsolete_push"))["currentPhaseSeq"], 4)
        finally:
            finish.set()
        action, frame_after = await self.job
        self.assertEqual(frame_after[0]["observationId"], "after-4")
        self.assertEqual(frame_after[0]["afterActionId"], action["actionId"])
        self.assertTrue(self.futures.empty())

    async def test_reconnect_resumes_same_think_through_a_replacement(self):
        await self.start(cancel=True)
        _, _, old = await self.next_plan()

        async def resumed_watch(seconds, seq, cursor):
            self.device.requested_after.append(cursor)
            self.assertEqual(seq, 2)
            self.assertEqual(cursor, 1)
            yield dict(type="READY"), b""
            yield dict(type="THINK_READY", phaseSeq=2, coveredThroughRevision=1,
                       coveredAfterRevision=1, resumeFromRevision=1, headRevision=2,
                       **replacement(2, 1)), b""
            yield pushed(2, 2, "resumed")
            await asyncio.Future()

        self.device.watch = resumed_watch
        await self.device.waiting.put(None)
        await self.expect("stream_lost")
        _, name, current = await self.next_plan()
        self.assertTrue(old.cancelled())
        self.assertEqual(name, "resumed")
        current.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.thought, [(2, 1)])
        self.assertEqual(self.device.pulls, [("act-1", 4)])

    async def test_delayed_successor_uses_producer_budget(self):
        clock = FakeClock()
        await self.start(clock=clock)
        _, _, old = await self.next_plan()
        await self.device.waiting.put(failed_event(2, "SUPERSEDED", head=3))
        pending = await self.expect("awaiting_replacement")
        self.assertEqual(pending["expectedRevision"], 3)
        clock.advance(1.25)
        old.set_result((1, 1))
        await self.expect("planner_result_discarded")
        self.assertFalse(self.job.done())
        await self.device.waiting.put(pushed(3, 3, "slow-successor"))
        _, name, plan = await self.next_plan()
        self.assertEqual(name, "slow-successor")
        plan.set_result((2, 2))
        await self.job
        self.assertEqual(self.device.received, [(2, 2, "slow-successor")])
        self.assertEqual(self.device.pulls, [("act-1", 4)])

    async def test_replacement_budget_never_extends_past_task_deadline(self):
        clock = FakeClock()
        await self.start(clock=clock, cancel=True)
        await self.next_plan()
        for revision in range(2, 5):
            await self.device.waiting.put(failed_event(revision, "SUPERSEDED", head=revision + 1))
            budget = await self.expect("awaiting_replacement")
            self.assertEqual(budget["hostDeadlineNs"], 3_000_000_000)
            clock.advance(.75)
        clock.advance(1)
        with self.assertRaises(TimeoutError):
            await self.job
        self.assertEqual(self.device.received, [])

    async def test_terminal_think_overflow_does_not_retry_stream(self):
        await self.start()
        await self.next_plan()
        await self.runtime.inbox.put(("stream_lost", (0, RuntimeError("EVENT_HISTORY_OVERFLOW"))))
        with self.assertRaisesRegex(RuntimeError, "EVENT_HISTORY_OVERFLOW"):
            await self.job
        self.assertEqual(self.device.requested_after, [1])
        self.assertTrue(self.device.stopped)

    async def test_disconnect_during_in_flight_action_rejects_stale_think_ready(self):
        from threading import Event

        await self.start()
        entered, finish = Event(), Event()
        old_action = self.device.act

        def pending_act(*args):
            entered.set()
            if not finish.wait(2):
                raise RuntimeError("input remained blocked")
            return old_action(*args)

        async def reconnected(seconds, seq, cursor):
            self.device.requested_after.append(cursor)
            self.assertEqual((seq, cursor), (2, 1))
            yield dict(type="READY", phase="ACT", phaseSeq=3), b""
            yield dict(type="THINK_READY", phaseSeq=1, coveredThroughRevision=0), b""
            await asyncio.Future()

        self.device.act = pending_act
        _, _, plan = await self.next_plan()
        plan.set_result((1, 1))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            self.device.watch = reconnected
            await self.device.waiting.put(None)
            await self.expect("stream_lost")
            self.assertEqual((await self.expect("obsolete_push"))["phaseSeq"], 1)
            self.assertTrue(self.futures.empty())
        finally:
            finish.set()
        result, final = await self.job
        self.assertEqual(result["actionId"], final[0]["afterActionId"])
        self.assertEqual(self.device.thought, [(2, 1)])
        self.assertEqual(self.device.received, [(1, 1, "old")])
