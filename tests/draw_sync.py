"""One independent protocol 7 observation. Never retry the first image."""
import argparse
import asyncio
from contextlib import aclosing
import json
import os
from pathlib import Path
import time

from acceptance import (Client, Trial, COMPONENT, FIXTURE, decode, policy, save_frame,
                        state_code, target_center)
import observation


async def observe(args, record):
    move = args.case == "move"
    client = Client(args.adb, args.serial, policy.Policy("selective" if move else "pull-only"))
    trial = Trial(client, args.out, args)
    client.run("shell", "am", "force-stop", FIXTURE)
    with trial.display(mode=args.mode, suspend=args.display == "AD",
                       control_hz=0 if args.display == "VD" else None) as h:
        record.update(encoding=h["encoding"], observationTimeoutMs=h["observationTimeoutMs"],
                      display=h["displayId"], generation=h["generation"], mode=h.get("drawMode"))
        if args.display == "AD" and h.get("drawMode") != (args.mode or "committed"):
            raise RuntimeError("Draw mode mismatch")
        trial.launch_fixture(h, COMPONENT, "--es", "scene", args.scene)
        await asyncio.sleep(10)
        initial = trial.pull(h)
        pixels = decode(initial)
        if state_code(pixels) != 0 or target_center(pixels) != (360, 640):
            raise RuntimeError("Unexpected initial image")
        if args.pause:
            input("Set capture filters and start tracing, then press Enter: ")
        try:
            if move:
                async with aclosing(client.watch(h, 45)) as stream:
                    if (await anext(stream))[0]["type"] != "READY":
                        raise RuntimeError("Subscription failed")
                    trial.begin(h, initial, push=True)
                    if (await anext(stream))[0]["type"] != "THINK_READY":
                        raise RuntimeError("THINK failed")
                    await asyncio.to_thread(trial.stimulate, h, "move")
                    frame = await asyncio.wait_for(anext(stream), max(25, h["observationTimeoutMs"]/1000 + 10))
                    client.stop(h)
            else:
                seq = trial.begin(h, initial, push=False)
                await asyncio.sleep(4)
                action = record["action"] = client.act(h, 360, 640, phase_seq=seq)
                if action["dispatchStatus"] != "INPUT_FINISHED":
                    raise RuntimeError("Dispatch failed")
                record["returnedNs"] = time.monotonic_ns()
                frame = client.pull(h, after=action["actionId"], phase_seq=action["phaseSeq"])
            try:
                image = decode(frame)
            finally:
                record["first"] = save_frame(frame, args.out)
            record.update(state=state_code(image), center=target_center(image))
            record["pixelOK"] = record["state"] == 1 and record["center"] == (
                (360, 820) if move else (360, 640))
        finally:
            record["events"] = trial.events(h)
        if not move:
            acks = [e for e in record["events"] if e["kind"].endswith("_ack")
                    and e["guestNs"] >= action["dispatchNs"]]
            record["ackOK"] = (len(acks) == 1 and acks[0]["kind"] == "tap_ack"
                               and acks[0]["value"] == acks[0]["state"] == 1)
        return record["pixelOK"] and record.get("ackOK", True)


def parse_args(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--adb", default=os.getenv("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=("committed", "produced"))
    parser.add_argument("--case", choices=("tap", "move"), required=True)
    parser.add_argument("--scene", choices=("W1", "W2"), default="W1")
    parser.add_argument("--display", choices=("AD", "VD", "AD-ALWAYS"), default="AD")
    parser.add_argument("--pause", action="store_true")
    observation.options(parser)
    opts = parser.parse_args(argv)
    if opts.mode and opts.display != "AD":
        parser.error("Only suspended AD supports a draw mode")
    return opts


if __name__ == "__main__":
    opts = parse_args()
    opts.out.mkdir(parents=True, exist_ok=False)
    data = {}
    try:
        raise SystemExit(0 if asyncio.run(observe(opts, data)) else 1)
    except Exception as exc:
        data["error"] = repr(exc)
        raise
    finally:
        (opts.out / "result.json").write_text(json.dumps(data, indent=2))
