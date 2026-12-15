#!/usr/bin/env python3
"""Run a real Observe/Think/Act loop with an offline deterministic planner."""
import argparse
import contextlib
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

from agentdisplay import Client, print_json, save_frame

FIXTURE = "dev.jlab.agentdisplay.tests"
COMPONENT = FIXTURE + "/.Workload"


def verified(frame):
    metadata, image = frame
    if not image or metadata.get("freshnessStatus") != "VERIFIED":
        raise RuntimeError("Observation lacks the supported frame barrier")
    return metadata


def launch_ready(client, handle, extras):
    client.launch(handle, COMPONENT, extras)
    for attempt in range(5):
        try:
            frame = client.pull(handle)
            verified(frame)
            return frame
        except RuntimeError:
            if attempt == 4:
                raise
            time.sleep(.15)


def wait_ready(client, handle, events, seconds):
    def receive():
        try:
            for frame in client.subscribe(handle, seconds):
                events.put(frame, timeout=2)
        except Exception as error:
            events.put(error, timeout=2)

    threading.Thread(target=receive, daemon=True).start()
    try:
        frame = events.get(timeout=5)
    except queue.Empty as error:
        raise RuntimeError("Push subscription did not confirm readiness") from error
    if isinstance(frame, Exception):
        raise frame
    if frame[0].get("type") != "READY":
        raise RuntimeError("Subscription did not establish a baseline")


def run(client, handle, mode, out, think_seconds):
    extras = ("--es", "scene", "W1")
    if mode == "push":
        extras += ("--es", "change", "move", "--ei", "change_ms", "3500")
    initial = launch_ready(client, handle, extras)
    observation = verified(initial)
    print_json(save_frame(initial, out))
    x, y = observation["width"] / 2, observation["height"] / 2
    if mode == "push":
        events = queue.Queue(maxsize=32)
        wait_ready(client, handle, events, 20)
        started = time.monotonic()
        try:
            frame = events.get(timeout=think_seconds)
        except queue.Empty as error:
            raise RuntimeError("Push did not arrive during the offline decision") from error
        discarded = time.monotonic_ns()
        if isinstance(frame, Exception):
            raise frame
        push = verified(frame)
        if push.get("trigger") != "PUSH" or "WIDGET" not in push.get("changedKinds", []):
            raise RuntimeError("Expected native widget movement")
        if push["interactionRevisionAtSnapshot"] <= observation["interactionRevisionAtSnapshot"]:
            raise RuntimeError("Push revision did not advance")
        print_json(save_frame(frame, out))
        print_json({"planner": "DISCARD", "generation": 1,
                    "observationId": observation["observationId"], "hostNs": discarded})
        # Deliver the first mock result after replacement to exercise stale-result rejection.
        time.sleep(max(0, think_seconds - (time.monotonic() - started)))
        print_json({"planner": "REJECT_RESULT", "generation": 1, "currentGeneration": 2,
                    "hostNs": time.monotonic_ns()})
        observation = push
        y += 180
    else:
        time.sleep(think_seconds)

    action = client.act(handle, x, y, observation["observationId"])
    print_json(action)
    if action["dispatchStatus"] != "INPUT_FINISHED":
        raise RuntimeError("Tap failed: " + action["dispatchStatus"])
    updated = client.pull(handle, after=action["actionId"])
    verified(updated)
    print_json(save_frame(updated, out))
    return action


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=os.environ.get("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--mode", choices=("loop", "push"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--think", type=float, default=4.0)
    args = parser.parse_args()
    if args.think <= 0:
        parser.error("--think must be positive")
    client = Client(args.adb, args.serial)
    handle = client.create()
    try:
        run(client, handle, args.mode, args.out, args.think)
    finally:
        with contextlib.suppress(RuntimeError, subprocess.TimeoutExpired):
            client.release(handle)


if __name__ == "__main__":
    main()
