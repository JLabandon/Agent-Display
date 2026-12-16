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

    async def watch(self, seconds, phase_seq, after):
        async with contextlib.aclosing(
                self.client.watch(self.handle, seconds, after, phase_seq=phase_seq)) as stream:
            async for frame in stream:
                print_json(save_frame(frame, self.output))
                yield frame

    def think(self, observation, push, covered_after):
        return self.client.think(self.handle, observation, push=push, covered_after=covered_after)

    def replacement(self, phase_seq, cursor, reason):
        return self.client.replacement(self.handle, phase_seq, cursor, reason)

    def observe(self, phase_seq):
        return self.client.observe(self.handle, phase_seq)

    def act(self, observation, phase_seq, kind, *payload):
        return self.client.send_input(self.handle, observation, kind, *payload, phase_seq=phase_seq)

    def pull_after(self, action_id, phase_seq):
        return self.client.pull(self.handle, after=action_id, phase_seq=phase_seq)

    def stop(self):
        return self.client.stop(self.handle)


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
    if mode == "phases":
        extras += ("--ez", "input", "true")
    initial = launch_ready(client, handle, extras, allow_unverified=allow_unverified)
    print_json(save_frame(initial, out))
    movement_sent = False

    def record(row):
        nonlocal movement_sent
        print_json(dict(runId=run_id, displayId=handle["displayId"],
                        generation=handle["generation"], **row))
        if mode != "loop" and not movement_sent and row["event"] == "planner_started":
            movement_sent = True
            response = client.run("shell", "am", "broadcast", "-n", FIXTURE + "/.Control",
                                  "--es", "fixture_change", "move", "--ei", "display",
                                  str(handle["displayId"]))
            if b"result=1" not in response:
                raise RuntimeError("Fixture movement failed")

    async def plan(epoch, frame):
        await asyncio.sleep(think_seconds if epoch == 1 else think_seconds / 2)
        metadata = frame[0]
        if mode == "phases" and metadata.get("afterActionId"):
            width, height = metadata["width"], metadata["height"]
            return "swipe", width / 2, height - 147, width / 2, height - 294, 520
        return await asyncio.to_thread(lambda: target_center(decode(frame[1])))

    runtime = Runtime(DeviceTransport(client, handle, out), plan, record,
                      allow_unverified=allow_unverified, cancel_planner=not late_planner)
    result = asyncio.run(runtime.run(initial, subscribe=mode != "loop",
                                     rounds=2 if mode == "phases" else 1,
                                     timeout=max(25, 5 * think_seconds)))
    completed = result if mode == "phases" else [result]
    events = fixture_events(client, handle["displayId"], run_id)
    for action, updated in completed:
        print_json(save_frame(updated, out))
        code = state_code(decode(updated[1]))
        kind = "swipe_ack" if action["actionType"] == "swipe" else "tap_ack"
        ack = [event for event in events if event["kind"] == kind
               and action["dispatchNs"] <= event["guestNs"] <= updated[0]["captureStartNs"]]
        print_json({"oracle": {"imageState": code, "events": ack, "actionId": action["actionId"]}})
        if len(ack) != 1 or ack[0]["state"] != code:
            raise RuntimeError("Fixture ACK and screenshot state do not agree")
        if kind == "tap_ack" and mode != "loop" and not any(
                event["kind"] == "change_move" and event["guestNs"] < ack[0]["guestNs"] for event in events):
            raise RuntimeError("Executed before the fixture movement")
        if kind == "swipe_ack":
            offsets = [event["value"] for event in events if event["kind"] == "scroll_offset"
                       and action["dispatchNs"] <= event["guestNs"] <= ack[0]["guestNs"]]
            if len(set(offsets)) < 2 or offsets[-1] != ack[0]["value"]:
                raise RuntimeError("The swipe did not produce interval scroll offsets")
            counters = client.status(handle)["phaseCounters"]
            if any(".pushDemand.ACT" in key or ".pushDemand.OBSERVE" in key for key in counters):
                raise RuntimeError("A Push demand was admitted outside THINK")
            if not counters.get("THINK.pushDemand.THINK"):
                raise RuntimeError("The THINK positive control did not produce a Push")
            print_json(dict(scrollOffsets=offsets, counters=counters,
                            pullCoveredRevision=updated[0]["interactionRevisionAtSnapshot"]))
    return completed[-1][0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=os.environ.get("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--mode", choices=("loop", "push", "phases"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--think", type=float)
    parser.add_argument("--late-planner", action="store_true")
    parser.add_argument("--experimental-unverified", action="store_true",
                        help="Allow known scoped UNVERIFIED images with the server gate off")
    args = parser.parse_args()
    think = args.think if args.think is not None else 8.0 if args.mode != "loop" else 4.0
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
