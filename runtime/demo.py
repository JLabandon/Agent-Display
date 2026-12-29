#!/usr/bin/env python3
"""Drive the native fixture with a real asynchronous offline planner."""
import argparse
import policy
import asyncio
import contextlib
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

import observation
from agentdisplay import Client, print_json, save_frame
from event_loop import Runtime
from fixture_pixels import decode, state_code, target_center

FIXTURE = "dev.jlab.agentdisplay.tests"
COMPONENT = FIXTURE + "/.Workload"


def captured(frame):
    metadata, image = frame
    if not image or metadata.get("captureStatus") != "CAPTURED":
        raise RuntimeError("Observation capture failed")
    return metadata


def launch_ready(client, handle, extras):
    client.launch(handle, COMPONENT, extras)
    frame = client.pull(handle, phase_seq=handle["phaseSeq"])
    captured(frame)
    return frame


class DeviceTransport:
    def __init__(self, client, handle, output):
        self.client, self.handle, self.output = client, handle, output

    async def watch(self, seconds):
        async with contextlib.aclosing(self.client.watch(self.handle, seconds)) as stream:
            async for frame in stream:
                print_json(save_frame(frame, self.output))
                yield frame

    def think(self, observation, push):
        return self.client.think(self.handle, observation, push=push)

    def observe(self, phase_seq):
        return self.client.observe(self.handle, phase_seq)

    def act(self, observation, phase_seq, kind, *payload):
        return self.client.send_input(self.handle, kind, *payload, phase_seq=phase_seq)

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


def run(client, handle, mode, out, think_seconds, *, late_planner=False, timeout=None):
    run_id = uuid4().hex
    extras = ("--es", "scene", "W1", "--es", "fixture_run", run_id)
    if mode == "phases":
        extras += ("--ez", "input", "true")
    initial = launch_ready(client, handle, extras)
    print_json(save_frame(initial, out))
    movement_sent = False
    completed = []
    saved = {}

    def record(row):
        nonlocal movement_sent
        if row["event"] == "round_complete":
            completed.append((row["action"], row))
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
        return await asyncio.to_thread(lambda: target_center(decode(frame)))

    class Recorder(DeviceTransport):
        def pull_after(self, action_id, phase_seq):
            result = super().pull_after(action_id, phase_seq)
            saved[result[0]["observationId"]] = result[0]
            print_json(save_frame(result, self.output))
            return result

    runtime = Runtime(Recorder(client, handle, out), plan, record,
                      cancel_planner=not late_planner)
    asyncio.run(runtime.run(initial, subscribe=mode != "loop",
                                     rounds=2 if mode == "phases" else 1,
                                     timeout=timeout if timeout is not None else max(25, 5 * think_seconds)))
    events = fixture_events(client, handle["displayId"], run_id)
    for action, updated in completed:
        updated = saved[updated["observationId"]]
        path = observation.path(out, updated)
        code = state_code(decode((updated, path.read_bytes())))
        kind = "swipe_ack" if action["actionType"] == "swipe" else "tap_ack"
        ack = [event for event in events if event["kind"] == kind
               and action["dispatchNs"] <= event["guestNs"] <= updated["captureStartNs"]]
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
                            observationId=updated["observationId"]))
    return completed[-1][0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=os.environ.get("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--mode", choices=("loop", "push", "phases"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--think", type=float)
    parser.add_argument("--late-planner", action="store_true")
    parser.add_argument("--timeout", type=float, help="Overall Runtime deadline in seconds")
    policy.options(parser)
    observation.options(parser)
    args = parser.parse_args()
    if args.policy == "pull-only" and args.mode != "loop":
        parser.error("Use --mode loop with --policy pull-only")
    think = args.think if args.think is not None else 8.0 if args.mode != "loop" else 4.0
    if think <= 0:
        parser.error("--think must be positive")
    client = Client(args.adb, args.serial, policy.selected(args))
    print_json(client.policy.describe())
    if args.timeout is not None and not 0 < args.timeout <= 120:
        parser.error("--timeout must be in (0, 120]")
    handle = client.create(**observation.selected(args))
    try:
        run(client, handle, args.mode, args.out, think, late_planner=args.late_planner,
            timeout=args.timeout)
    finally:
        with contextlib.suppress(RuntimeError, subprocess.TimeoutExpired):
            client.release(handle)


if __name__ == "__main__":
    main()
