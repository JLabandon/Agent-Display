"""One attempt per case on a protocol 7 guest with the fixture installed."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from acceptance import Client, Trial, COMPONENTS, FIXTURE, decode, require, state_code
from observation import EXT


def commands(args):
    for encoding in EXT:
        ms = "10000" if encoding == "webp_lossless" else "5000"
        for case in ("tap", "move"):
            yield [sys.executable, str(Path(__file__).with_name("draw_sync.py")),
                   "--adb", args.adb, "--serial", args.serial, "--case", case,
                   "--mode", "committed", "--encoding", encoding,
                   "--observation-timeout-ms", ms, "--out", str(args.out / f"{case}-{encoding}")]
    yield [sys.executable, str(Path(__file__).with_name("draw_sync.py")),
           "--adb", args.adb, "--serial", args.serial, "--case", "tap", "--display", "VD",
           "--out", str(args.out / "vd-default")]


def isolation(args):
    client = Client(args.adb, args.serial)
    client.run("shell", "am", "force-stop", FIXTURE)
    trial = Trial(client, args.out, None)
    with trial.display() as a, trial.display(encoding="rgba8888", observation_timeout_ms=10000) as b:
        for slot, h in enumerate((a, b), 1):
            trial.launch_fixture(h, COMPONENTS[slot-1], "--es", "scene", "W1", "--ei", "slot", str(slot))
        time.sleep(10)
        for slot, h in enumerate((a, b), 1):
            require(state_code(decode(trial.pull(h))) >> 11 == slot, "Crossed fixture")
        with trial.display(observation_timeout_ms=1) as short:
            trial.launch_fixture(short, COMPONENTS[2], "--es", "scene", "W1")
            time.sleep(10)
            try:
                frame = trial.pull(short)
            except RuntimeError as error:
                require("limit=observation" in str(error), str(error))
                print(json.dumps({"expectedTimeout": str(error)}))
            else:
                raise AssertionError("1 ms observation succeeded, timeout recovery untested")
            require(client.status(short)["activeDemands"] == 0, "Leaked demand")
        for slot, h in ((2, b), (1, a)):
            client.status(h)
            require(state_code(decode(trial.pull(h))) >> 11 == slot, "Recovery failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serial", required=True)
    parser.add_argument("--adb", default=os.getenv("ADB", "adb"))
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        for command in commands(args):
            print(json.dumps(command))
        sys.exit(0)
    args.out.mkdir(parents=True, exist_ok=False)
    failed = []
    for command in commands(args):
        if subprocess.run(command).returncode:
            failed.append(command[-1])
    from contextlib import redirect_stdout
    with (args.out / "isolation.jsonl").open("x") as log, redirect_stdout(log):
        isolation(args)
    if failed:
        sys.exit("Failed cases " + ", ".join(failed))
