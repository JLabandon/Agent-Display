#!/usr/bin/env python3
"""Run comparable ordinary-VD B0/B1/B2 workload phases on an explicit test device."""
import argparse
import collections
import csv
import datetime
import hashlib
import json
import re
import time
from pathlib import Path

from hwui_probe import PACKAGE, DISPLAY_NAME, ROOT, run


def wait_for(function, message, seconds=7):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if (result := function()):
            return result
        time.sleep(.1)
    raise RuntimeError(message)


def trial(device, variant, scene, seconds, out, apk, low_hz):
    out.mkdir(parents=True)
    (out / "environment.json").write_text(json.dumps({
        "fingerprint": device("shell", "getprop", "ro.build.fingerprint"),
        "apk_sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
        "variant": variant, "scene": scene, "requested_hz": low_hz if variant == "B1" else 0,
        "target_think_s": seconds,
    }, indent=2) + "\n")
    controller = PACKAGE + "/.Main"
    receiver = PACKAGE + "/.Control"
    device("shell", "am", "force-stop", PACKAGE)
    try:
        device("shell", "am", "start", "-W", "-n", controller,
               "--ef", "refresh", str(low_hz) if variant == "B1" else "0.0")
        pid = device("shell", "pidof", PACKAGE).split()[0]

        def logs():
            return device("logcat", "-d", "-s", "-v", "brief", "--pid", pid, "AgentDisplayProbe:I")

        def records():
            return [(int(t), n, int(v)) for t, n, v in
                    re.findall(r": (\d+) ([A-Za-z]+) (\d+)$", logs(), re.MULTILINE)]

        display = wait_for(lambda: next((v for _, k, v in records() if k == "display"), None),
                           "VD display ID unavailable")
        device("shell", "am", "start", "-W", "--display", str(display), "-n",
               PACKAGE + "/.Workload", "--es", "scene", scene)
        wait_for(lambda: any(k == "workloadDisplay" and v == display for _, k, v in records()),
                 "Workload did not land on target")
        device("shell", "am", "broadcast", "-n", receiver, "--ei", "phase", "1")
        if variant == "B2":
            device("shell", "am", "broadcast", "-n", receiver, "--ez", "surface", "false")
        time.sleep(seconds)
        device("shell", "am", "broadcast", "-n", receiver, "--ei", "phase", "2")
        if variant == "B2":
            old_sink = sum(k == "sink" for _, k, _ in records())
            device("shell", "am", "broadcast", "-n", receiver, "--ez", "surface", "true")
            wait_for(lambda: sum(k == "sink" for _, k, _ in records()) > old_sink,
                     "No new VD sink frame after reattach")
            device("shell", "am", "broadcast", "-n", receiver, "--ei", "phase", "4")
            after_attach = records()
            mark = next(t for t, k, v in after_attach if k == "phase" and v == 4)
            if not any(k == "vdState" and v == 2 and t >= mark for t, k, v in after_attach):
                raise RuntimeError("Target VD not ON after reattach")
        ready = device("shell", "dumpsys", "input")
        target_line = re.search(rf"(?m)^.*{re.escape(PACKAGE)}.*displayId[=: ]+{display}\b.*$", ready)
        if target_line:
            (out / "input-display.txt").write_text(target_line.group(0) + "\n")
        elif variant == "B2":
            raise RuntimeError("Target display not present in input dump after reattach")
        # W3 can move by 180 pixels, so use both candidate centres and count actual ACK.
        device("shell", "input", "-d", str(display), "tap", "360", "640")
        if scene == "W3":
            device("shell", "input", "-d", str(display), "tap", "360", "820")
        wait_for(lambda: any(k == "workloadAck" for _, k, _ in records()), "No fixture ACK")
        sf = device("shell", "dumpsys", "SurfaceFlinger")
        native = re.search(r'Display (\d+) \(Virtual display\): displayName="' + DISPLAY_NAME, sf)
        if not native:
            raise RuntimeError("Native screenshot target missing")
        image = device("exec-out", "screencap", "-p", "-d", native[1], binary=True)
        if not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError("Invalid screenshot")
        (out / "after.png").write_bytes(image)
        device("shell", "am", "broadcast", "-n", receiver, "--ei", "phase", "3")
        events = records()
        phases = {v: t for t, k, v in events if k == "phase"}
        rows = []
        for phase in (1, 2):
            start, end = phases[phase], phases[phase + 1]
            count = collections.Counter(k for t, k, _ in events if start <= t < end)
            rows.append(dict(phase=phase, seconds=(end - start) / 1e9,
                             business=count["business"], sink=count["sink"],
                             ack=count["workloadAck"], pause=count["workloadPause"],
                             stop=count["workloadStop"]))
        with (out / "summary.csv").open("w") as file:
            writer = csv.DictWriter(file, fieldnames=rows[0].keys(), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        print(variant, rows, flush=True)
    except Exception as error:
        (out / "failure.txt").write_text(str(error) + "\n")
        raise
    finally:
        if "pid" in locals():
            (out / "logcat.txt").write_text(logs() + "\n")
        device("shell", "am", "force-stop", PACKAGE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--scene", choices=("W1", "W2", "W3"), default="W2")
    parser.add_argument("--variant", choices=("B0", "B1", "B2"), nargs="+",
                        default=["B0", "B1", "B2"])
    parser.add_argument("--low-hz", type=float, default=1)
    parser.add_argument("--think", type=float, default=4)
    parser.add_argument("--out", type=Path, default=ROOT / "results/raw")
    args = parser.parse_args()
    adb = lambda *a, **kw: run(args.adb, args.serial, *a, **kw)
    apk = ROOT / "build/out/hwui/probe.apk"
    adb("install", "--no-incremental", "-r", str(apk))
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    failed = 0
    for variant in args.variant:
        out = args.out / f"{variant}-{args.scene}-{stamp}"
        try:
            trial(adb, variant, args.scene, args.think, out, apk, args.low_hz)
        except RuntimeError as error:
            failed += 1
            print(f"{variant}: {error}", flush=True)
    return bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
