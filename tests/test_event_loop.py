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
                trigger="PULL", **fields), b"fixture"


def pushed(revision, sequence, identifier, event_revision=None):
    metadata, image = frame(revision, sequence, identifier)
    metadata.update(trigger="PUSH", eventRevision=event_revision or revision)
    return metadata, image


class FakeDevice:
    def __init__(self):
        self.waiting = asyncio.Queue()
        self.received = []
        self.responses = []
        self.watcher_closed = False
        self.requested_after = []

    async def watch(self, seconds, after):
        self.requested_after.append(after)
        try:
            while (value := await self.waiting.get()) is not None:
                yield value
        finally:
            self.watcher_closed = True

    def act(self, x, y, source):
        self.received.append((x, y, source))
        status = self.responses.pop(0) if self.responses else "INPUT_FINISHED"
        return {"actionId": "act-1", "dispatchStatus": status}

    def pull_after(self, after):
        return frame(4, 5, "after", afterActionId=after)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, cancel=False, head=1):
        self.device = FakeDevice()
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

        self.runtime = Runtime(self.device, planner, record, cancel_planner=cancel)
        self.job = asyncio.create_task(self.runtime.run(
            frame(1, 1, "old"), subscribe=True, timeout=3))
        self.addAsyncCleanup(self.clean_up)
        await self.ready(head)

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
        await self.device.waiting.put((dict(eventRevision=2, freshnessStatus="FAILED",
                                            error="SUPERSEDED"), b""))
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
        await self.device.waiting.put((dict(eventRevision=2, freshnessStatus="FAILED",
                                            error="SUPERSEDED"), b""))
        await self.expect("awaiting_replacement")
        self.assertTrue(self.futures.empty())
        await self.device.waiting.put(pushed(3, 3, "replacement"))
        _, name, current = await self.next_plan()
        self.assertEqual(name, "replacement")
        current.set_result((3, 3))
        await self.job
        self.assertEqual(self.device.received, [(3, 3, "replacement")])
