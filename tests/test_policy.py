import asyncio
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from agentdisplay import Client, save_frame
from event_loop import Runtime
from policy import Policy
from test_event_loop import FakeDevice, frame, pushed


def payload(pair, *texts):
    pair[0]["events"] = [dict(type="live", text=text) for text in texts]
    return pair


class PolicyTests(unittest.TestCase):
    def test_map(self):
        self.assertEqual(Policy("selective").wire, "0222110")
        self.assertEqual(Policy("selective", ("ADDED=immediate",)).wire, "0222210")
        self.assertFalse(Policy("pull-only").describe()["pushAllowed"])
        self.assertNotEqual(Policy().describe()["sha256"], Policy("pull-only").describe()["sha256"])

    def test_invalid(self):
        for bad in [("invalid",), ("legacy", ("ADDED=ignore",)), ("selective", ("BAD=ignore",)),
                    ("selective", ("ADDED=bad",)), ("selective", (), 33),
                    ("selective", ("ADDED=ignore", "ADDED=defer"))]:
            with self.assertRaises(ValueError):
                Policy(*bad)

    def test_old_guest(self):
        class Old(Client):
            def run(self, *args):
                return b"protocol=7"
        with self.assertRaisesRegex(RuntimeError, "protocol 8"):
            Old("adb", "serial").create()

    def test_redaction(self):
        data, _ = payload(frame(1, 1, "a"), "again")
        self.assertNotIn("again", json.dumps(save_frame((data, b""), None)))
        self.assertEqual(data["events"][0]["text"], "again")
        for key in ("RESERVED", "MESSAGE"):
            with self.assertRaises(ValueError):
                Policy("selective", (key + "=immediate",))


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_before_entry_and_superseded(self):
        calls = []
        async def plan(epoch, obs):
            calls.append(obs[0])
            return 1, 1
        rt = Runtime(FakeDevice(), plan, lambda row: None)
        rt.phase, rt.phase_seq, rt.ready = "THINK", 2, True
        rt.accept(payload(frame(1, 1, "a"), "first"))
        rt.maybe_plan()
        abandoned = rt.plans[rt.epoch]
        rt.invalidate()
        with self.assertRaises(asyncio.CancelledError):
            await abandoned
        rt.receive_push(payload(pushed(3, 2, "b"), "new"))
        rt.maybe_plan()
        await asyncio.gather(*list(rt.tasks))
        self.assertEqual([[m["text"] for m in c["events"]] for c in calls], [["new"]])

    async def test_deferred_next_round(self):
        class Device(FakeDevice):
            def pull_after(self, *args):
                return payload(super().pull_after(*args), *(["new"] if len(self.pulls) == 1 else []))
        calls = []
        async def plan(epoch, obs):
            calls.append(obs[0]["events"])
            return 1, 1
        device = Device()
        rt = Runtime(device, plan, lambda row: None)
        await rt.run(payload(frame(1, 1, "old")), subscribe=True, rounds=3)
        self.assertEqual([len(items) for items in calls], [0, 1, 0])
        self.assertEqual(len(device.pulls), 3)

    async def test_blocking_push_delivers_message_and_later_arrival_once(self):
        rt = Runtime(FakeDevice(), None, lambda row: None)
        rt.phase, rt.phase_seq, rt.ready = "THINK", 2, True
        rt.accept(payload(frame(1, 1, "initial")))
        update = payload(pushed(2, 2, "modal"), "first")
        rt.receive_push(update)
        self.assertEqual(rt.current[0]["events"], update[0]["events"])


class PlanHandoff(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, ignore=False, twice=False):
        class Device(FakeDevice):
            def pull_after(self, *args):
                return payload(super().pull_after(*args), *(["new"] if len(self.pulls) == 1 else []))
        device = Device()
        seen, log = [], []
        entered = asyncio.Queue()
        futures = []
        async def planner(epoch, obs):
            messages = obs[0]["events"]
            seen.append([m["text"] for m in messages])
            future = asyncio.get_running_loop().create_future()
            futures.append(future)
            entered.put_nowait(None)
            try:
                return await future
            except asyncio.CancelledError:
                if ignore:
                    return (99, 99)
                raise
        rt = Runtime(device, planner, log.append)
        first = payload(frame(1, 1, "a"), "first")
        job = asyncio.create_task(rt.run(first, subscribe=True, rounds=2, timeout=4))
        await asyncio.wait_for(entered.get(), 1)
        for seq in range(2, 4 if twice else 3):
            packet = payload(pushed(seq, seq, "update"))
            await device.waiting.put(packet)
            await asyncio.wait_for(entered.get(), 1)
        futures[-1].set_result((2, 2))
        await asyncio.wait_for(entered.get(), 1)
        futures[-1].set_result((3, 3))
        await job
        self.assertEqual(seen, [["first"], [], [], ["new"]] if twice else [["first"], [], ["new"]])
        self.assertEqual(device.received, [(2, 2, "3" if twice else "2"), (3, 3, "5")])
        self.assertTrue(any(x["event"] == ("planner_result_discarded" if ignore
                                            else "planner_cancelled") for x in log))

    async def test_cancel(self):
        await self.exercise()

    async def test_ignore_cancel(self):
        await self.exercise(ignore=True)

    async def test_twice(self):
        await self.exercise(twice=True)

    async def test_failed_plan(self):
        async def fail(*args):
            raise RuntimeError("plan failed")
        rt = Runtime(FakeDevice(), fail, lambda row: None)
        with self.assertRaisesRegex(RuntimeError, "plan failed"):
            await rt.run(payload(frame(1, 1, "a"), "first"), subscribe=False)
