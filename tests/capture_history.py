"""Exercise planner delivery with the host Java sampling scenario."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from event_loop import Runtime
from test_event_loop import FakeDevice, frame


async def check():
    attempt, revision, high, key, phase, text = sys.stdin.read().split()
    history = [dict(id=int(key), phase=phase, text=text, kind="MESSAGE")]
    calls = []

    class Device(FakeDevice):
        def pull_after(self, after, seq):
            result = super().pull_after(after, seq)
            result[0].update(history=history, messageWatermark=int(high), historyEvicted=0)
            return result

    async def plan(epoch, observation):
        calls.append([m["text"] for m in observation[0]["messages"]])
        return 10, 10

    device = Device()
    device.head = int(revision)
    initial = frame(device.head, 1, "stable", captureAttempt=int(attempt),
                    history=history, messageWatermark=int(high), historyEvicted=0)
    runtime = Runtime(device, plan, lambda row: None)
    await runtime.run(initial, subscribe=True, rounds=2, timeout=3)
    if (attempt != "2" or phase != "OBSERVE" or calls != [["notice"], []]
            or len(device.received) != 2 or device.received[0][-1] != "stable"):
        raise AssertionError((calls, device.received))
    print("Simulated Pull captureAttempt=2 status=VERIFIED planner deliveries=[1, 0]")


if __name__ == "__main__":
    asyncio.run(check())
