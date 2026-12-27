import asyncio
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from agentdisplay import Client, save_frame
from event_loop import History, Runtime
from policy import Policy
from test_event_loop import FakeDevice, frame, pushed


def payload(pair, low, high, display=1):
    pair[0].update(displayId=display, generation="test", messageWatermark=high,
                   historyEvicted=low, history=[dict(id=i, phase="ACT", kind="MESSAGE", text="again")
                                               for i in range(low + 1, high + 1)])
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
                return b"protocol=5"
        with self.assertRaisesRegex(RuntimeError, "protocol 6"):
            Old("adb", "serial").create()

    def test_replay_eviction_and_isolation(self):
        history = History()
        initial = payload(frame(1, 1, "a"), 0, 1)
        self.assertEqual(history.deliver(initial)[0]["messages"][0]["text"], "again")
        self.assertEqual(history.deliver(initial)[0]["messages"], [])
        later = history.deliver(payload(frame(1, 2, "b"), 3, 5))[0]
        self.assertEqual([m["id"] for m in later["messages"]], [4, 5])
        self.assertEqual(later["missedHistory"], 2)
        self.assertNotIn("history", later)
        with self.assertRaises(ValueError):
            history.deliver(payload(frame(1, 3, "c"), 3, 6, 2))
        self.assertEqual(history.cursor, 5)
        self.assertEqual(History().deliver(initial)[0]["messages"][0]["id"], 1)

    def test_redaction_and_gap(self):
        data, _ = payload(frame(1, 1, "a"), 0, 2)
        self.assertNotIn("again", json.dumps(save_frame((data, b""), None)))
        data["history"].pop()
        with self.assertRaises(ValueError):
            History().deliver((data, b""))


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_before_entry_and_superseded(self):
        calls = []
        async def plan(epoch, obs):
            calls.append(obs[0])
            return 1, 1
        rt = Runtime(FakeDevice(), plan, lambda row: None)
        rt.phase, rt.phase_seq, rt.ready = "THINK", 2, True
        rt.cursor = rt.head = 1
        rt.accept(payload(frame(1, 1, "a"), 0, 1))
        rt.maybe_plan()
        abandoned = rt.plans[rt.epoch]
        rt.invalidate()
        with self.assertRaises(asyncio.CancelledError):
            await abandoned
        self.assertEqual(rt.history.cursor, 0)
        rt.receive_push(payload(pushed(3, 2, "b"), 0, 2))
        rt.maybe_plan()
        await asyncio.gather(*list(rt.tasks))
        self.assertEqual([[m["id"] for m in c["messages"]] for c in calls], [[1, 2]])

    async def test_deferred_next_round(self):
        class Device(FakeDevice):
            def pull_after(self, *args):
                return payload(super().pull_after(*args), 0, 2)
        calls = []
        async def plan(epoch, obs):
            calls.append(obs[0]["messages"])
            return 1, 1
        device = Device()
        rt = Runtime(device, plan, lambda row: None)
        await rt.run(payload(frame(1, 1, "old"), 0, 0), subscribe=True, rounds=3)
        self.assertEqual([len(items) for items in calls], [0, 2, 0])
        self.assertEqual(len(device.pulls), 3)

    async def test_blocking_push_delivers_message_and_later_arrival_once(self):
        rt = Runtime(FakeDevice(), None, lambda row: None)
        rt.phase, rt.phase_seq, rt.ready = "THINK", 2, True
        rt.accept(payload(frame(1, 1, "initial"), 0, 0))
        update = payload(pushed(2, 2, "modal"), 0, 1)
        rt.receive_push(update)
        self.assertEqual(rt.history.cursor, 0)
        self.assertEqual([m["id"] for m in rt.history.deliver(rt.current)[0]["messages"]], [1])
        newer = payload(frame(3, 3, "later"), 0, 2)
        self.assertEqual([m["id"] for m in rt.history.deliver(newer)[0]["messages"]], [2])
        self.assertFalse(rt.history.deliver(newer)[0]["messages"])
