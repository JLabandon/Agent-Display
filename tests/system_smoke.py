#!/usr/bin/env python3
"""Exercise a patched test image and persist each attempt under --out."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from agentdisplay import Client
from demo import COMPONENT, FIXTURE, launch_ready, run, verified


def expect_failure(operation, expected):
    try:
        operation()
    except RuntimeError as error:
        if expected not in str(error):
            raise
        return str(error)
    raise RuntimeError("Operation unexpectedly succeeded")


def run_case(client, case, out, think):
    handle = client.create()
    released = False
    try:
        print(json.dumps({key: value for key, value in handle.items() if key != "ownerToken"}))
        if case in {"loop", "push", "phases"}:
            run(client, handle, case, out, think)
        elif case == "authorization":
            forged = {**handle, "ownerToken": str(uuid4())}
            print(expect_failure(lambda: client.status(forged), "INVALID_HANDLE"))
            client.release(handle)
            released = True
            print(expect_failure(lambda: client.status(handle), "INVALID_HANDLE"))
        elif case == "secure":
            client.launch(handle, COMPONENT, ("--ez", "secure", "true"))
            import time
            for attempt in range(5):
                try:
                    print(expect_failure(lambda: client.pull(handle), "SECURE_OR_CROSS_USER_WINDOW"))
                    break
                except RuntimeError as error:
                    if attempt == 4 or "NO_ACTIVE_WINDOWS" not in str(error):
                        raise
                    time.sleep(.15)
        elif case == "ordinary-app":
            client.launch(handle, "com.android.settings/.Settings")
            metadata, png = client.pull(handle)
            print(json.dumps(metadata))
            if not png:
                raise RuntimeError("No screenshot from ordinary offline app")
            if metadata["freshnessStatus"] != "VERIFIED":
                raise RuntimeError("Ordinary app coverage is UNVERIFIED")
        elif case == "two-displays":
            second = client.create()
            try:
                first_obs = verified(launch_ready(client, handle, ("--es", "scene", "W1")))
                client.launch(second, FIXTURE + "/.SecondaryWorkload", ("--es", "scene", "W1"))
                second_obs = verified(client.pull(second))
                if first_obs["displayId"] == second_obs["displayId"]:
                    raise RuntimeError("Logical ID collision")
                seq = client.think(second, second_obs, push=False)["phaseSeq"]
                denied = client.act(second, 360, 640, first_obs["observationId"], phase_seq=seq)
                if denied["dispatchStatus"] != "UNKNOWN_OBSERVATION":
                    raise RuntimeError("Cross-display source was accepted")
                print(json.dumps(denied))
                held = verified(client.pull(handle))
                print(json.dumps(held))
            finally:
                client.release(second)
        if not released:
            status = client.status(handle)
            print(json.dumps(status))
            if status["activeDemands"] != 0:
                raise RuntimeError("Observation demand leaked")
    finally:
        if not released:
            client.release(handle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=os.environ.get("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--think", type=float, default=4.0)
    parser.add_argument("--cases", nargs="+", default=["loop", "push", "authorization", "secure",
                                                       "ordinary-app", "two-displays"],
                        choices=("loop", "push", "authorization", "secure",
                                 "ordinary-app", "two-displays"))
    opts = parser.parse_args()
    client = Client(opts.adb, opts.serial)
    state = client.run("shell", "getprop", "ro.debuggable").strip()
    if state != b"1":
        parser.error("A patched debuggable build is required")
    opts.out.mkdir(parents=True, exist_ok=False)
    properties = ["ro.build.fingerprint", "ro.build.type", "ro.debuggable", "ro.product.cpu.abi"]
    config = {prop: client.run("shell", "getprop", prop).decode().strip() for prop in properties}
    (opts.out / "environment.json").write_text(json.dumps(config, indent=2) + "\n")
    failed = False
    import contextlib
    for case in opts.cases:
        for attempt in range(1, opts.repeat + 1):
            out = opts.out / f"{case}-{attempt}"
            out.mkdir()
            with (out / "events.jsonl").open("w") as log, contextlib.redirect_stdout(log):
                try:
                    client.run("shell", "am", "force-stop", FIXTURE)
                    run_case(client, case, out, opts.think)
                    status = {"status": "PASS"}
                except (RuntimeError, OSError, EOFError, ValueError, subprocess.TimeoutExpired) as e:
                    failed = True
                    status = {"status": "FAIL", "error": str(e)}
                finally:
                    client.run("shell", "am", "force-stop", FIXTURE)
                (out / "result.json").write_text(json.dumps(status) + "\n")
            print(case, attempt, status)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
