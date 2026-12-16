#!/usr/bin/env python3
"""Drive the native fixture with a real asynchronous offline planner."""
import argparse
import asyncio
import contextlib
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

from agentdisplay import Client, print_json, save_frame
from event_loop import Runtime
from fixture_pixels import decode, state_code, target_center

FIXTURE = "dev.jlab.agentdisplay.tests"
COMPONENT = FIXTURE + "/.Workload"


def verified(frame):
    metadata, image = frame
    if not image or metadata.get("freshnessStatus") != "VERIFIED":
        raise RuntimeError("Observation lacks the supported frame barrier")
    return metadata


def launch_ready(client, handle, extras, *, allow_unverified=False):
    client.launch(handle, COMPONENT, extras)
    for attempt in range(5):
        try:
            frame = client.pull(handle)
            if not allow_unverified:
                verified(frame)
            return frame
        except RuntimeError:
            if attempt == 4:
                raise
            time.sleep(.15)


class DeviceTransport:
    def __init__(self, client, handle, output):
        self.client, self.handle, self.output = client, handle, output

    async def watch(self, seconds, after):
        async with contextlib.aclosing(self.client.watch(self.handle, seconds, after)) as stream:
            async for frame in stream:
                print_json(save_frame(frame, self.output))
                yield frame

    def act(self, x, y, observation):
        return self.client.act(self.handle, x, y, observation)

    def pull_after(self, action_id):
        return self.client.pull(self.handle, after=action_id)


def fixture_events(client, display, run_id=None):
    root = client.run("shell", "logcat", "-d", "-s", "-v", "brief",
                      "AgentDisplayFixture:I").decode(errors="replace")
    pattern = r": (\d+) (\d+) (\d+) ([a-z_]+) (\d+) (\d+)(?: ([a-zA-Z0-9_-]+))?$"
    return [dict(guestNs=int(t), display=int(d), slot=int(s), kind=k, value=int(v), state=int(n))
            for t, d, s, k, v, n, run in re.findall(pattern, root, re.MULTILINE)
            if int(d) == display and (run_id is None or run == run_id)]


def run(client, handle, mode, out, think_seconds, *, allow_unverified=False, late_planner=False):
    run_id = uuid4().hex
    extras = ("--es", "scene", "W1", "--es", "fixture_run", run_id)
    if mode == "push":
        extras += ("--es", "change", "move", "--ei", "change_ms", "3500")
    initial = launch_ready(client, handle, extras, allow_unverified=allow_unverified)
    print_json(save_frame(initial, out))

    async def plan(epoch, frame):
        # Delay is for the controlled offline workload. The actual target comes from this frame.
        await asyncio.sleep(think_seconds if epoch == 1 else think_seconds / 2)
        return await asyncio.to_thread(lambda: target_center(decode(frame[1])))

    runtime = Runtime(DeviceTransport(client, handle, out), plan, print_json,
                      allow_unverified=allow_unverified, cancel_planner=not late_planner)
    action, updated = asyncio.run(runtime.run(initial, subscribe=mode == "push",
                                              timeout=max(20, 4 * think_seconds)))
    print_json(save_frame(updated, out))
    code = state_code(decode(updated[1]))
    events = fixture_events(client, handle["displayId"], run_id)
    taps = [event for event in events if event["kind"] == "tap_ack"
            and action["dispatchNs"] <= event["guestNs"] <= updated[0]["captureStartNs"]]
    print_json({"oracle": {"imageState": code, "tapEvents": taps}})
    if len(taps) != 1 or taps[0]["state"] != code:
        raise RuntimeError("Fixture ACK and screenshot state do not agree")
    if mode == "push" and not any(event["kind"] == "change_move"
                                  and event["guestNs"] < taps[0]["guestNs"] for event in events):
        raise RuntimeError("Executed before the fixture movement")
    return action


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=os.environ.get("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--mode", choices=("loop", "push"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--think", type=float)
    parser.add_argument("--late-planner", action="store_true")
    parser.add_argument("--experimental-unverified", action="store_true",
                        help="Allow known scoped UNVERIFIED images with the server gate off")
    args = parser.parse_args()
    think = args.think if args.think is not None else 8.0 if args.mode == "push" else 4.0
    if think <= 0:
        parser.error("--think must be positive")
    client = Client(args.adb, args.serial)
    handle = client.create(gate=not args.experimental_unverified)
    try:
        run(client, handle, args.mode, args.out, think, allow_unverified=args.experimental_unverified,
            late_planner=args.late_planner)
    finally:
        with contextlib.suppress(RuntimeError, subprocess.TimeoutExpired):
            client.release(handle)


if __name__ == "__main__":
    main()
