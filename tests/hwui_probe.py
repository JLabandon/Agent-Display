#!/usr/bin/env python3
"""Measure the public process-wide HWUI toggle in a disposable fixture."""
import argparse
import collections
import csv
import datetime
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "dev.jlab.agentdisplay.tests"
DISPLAY_NAME = "AgentDisplay-HWUI-Probe"


def run(adb, serial, *args, binary=False, timeout=25):
    output = subprocess.check_output([adb, "-s", serial, *args], timeout=timeout)
    return output if binary else output.decode(errors="replace").strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=str(Path.home() / "Library/Android/sdk/platform-tools/adb"))
    parser.add_argument("--serial", default="emulator-5554")
    parser.add_argument("--avd", default="Mobile-Agent-test")
    parser.add_argument("--refresh", type=float, default=0)
    options = parser.parse_args()
    device = lambda *args, **kwargs: run(options.adb, options.serial, *args, **kwargs)
    if device("emu", "avd", "name").splitlines()[0] != options.avd:
        raise RuntimeError("Unexpected AVD")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ROOT / "results/raw" / f"B3-{stamp}"
    out.mkdir(parents=True)
    apk = ROOT / "build/out/hwui/probe.apk"
    properties = ["ro.build.fingerprint", "ro.build.type", "ro.debuggable",
                  "ro.product.cpu.abi", "ro.build.version.sdk"]
    config = {key: device("shell", "getprop", key) for key in properties}
    config.update(serial=options.serial, avd=options.avd, requested_hz=options.refresh,
                  apk_sha256=hashlib.sha256(apk.read_bytes()).hexdigest())
    (out / "environment.json").write_text(json.dumps(config, indent=2) + "\n")
    (out / "install.txt").write_text(device("install", "--no-incremental", "-r", str(apk)) + "\n")
    try:
        device("shell", "am", "force-stop", PACKAGE)
        device("shell", "am", "start", "-W", "-n", PACKAGE + "/.Main",
               "--ef", "refresh", str(options.refresh))
        pid = device("shell", "pidof", PACKAGE).split()[0]
        def events():
            raw = device("logcat", "-d", "-s", "-v", "brief", "--pid", pid,
                         "AgentDisplayProbe:I")
            return raw, [(int(t), k, int(v)) for t, k, v in
                         re.findall(r": (\d+) ([A-Za-z]+) (\d+)$", raw, re.MULTILINE)]
        _, initial = events()
        display = [value for _, kind, value in initial if kind == "display"][-1]
        device("shell", "am", "start", "-W", "--display", str(display), "-n", PACKAGE + "/.Probe")
        time.sleep(.5)
        sf = device("shell", "dumpsys", "SurfaceFlinger")
        native = re.search(r'Display (\d+) \(Virtual display\): displayName="' + DISPLAY_NAME, sf)
        if native is None:
            raise RuntimeError("Capture target unavailable")
        (out / "display-map.json").write_text(json.dumps({"logical": display, "native": native[1]}))
        for phase, enabled in enumerate((True, False, True), 1):
            result = device("shell", "am", "broadcast", "-n", PACKAGE + "/.Control",
                            "--ez", "enabled", str(enabled).lower())
            (out / f"broadcast-{phase}.txt").write_text(result + "\n")
            time.sleep(.5)
            device("shell", "input", "-d", str(display), "tap", "360", "640")
            time.sleep(2)
            image = device("exec-out", "screencap", "-p", "-d", native[1], binary=True)
            if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("Invalid capture")
            (out / f"phase-{phase}.png").write_bytes(image)
        # End measurement before killing the app, which itself legitimately stops its Activity.
        raw, records = events()
        (out / "logcat.txt").write_text(raw + "\n")
        marks = [(t, value) for t, kind, value in records if kind == "drawing"]
        if [value for _, value in marks] != [1, 0, 1]:
            raise RuntimeError("Drawing phases not acknowledged")
        stop = records[-1][0] + 1
        rows = []
        for phase, (start, enabled) in enumerate(marks, 1):
            end = marks[phase][0] if phase < len(marks) else stop
            counts = collections.Counter(kind for t, kind, _ in records if start <= t < end)
            rows.append(dict(phase=phase, drawing_enabled=enabled, duration_s=(end-start)/1e9,
                             ticks=counts["tick"], draws=counts["onDraw"], sink=counts["sink"],
                             ack=counts["ack"], pause=counts["pause"], stop=counts["stop"]))
        with (out / "summary.csv").open("w") as file:
            writer = csv.DictWriter(file, fieldnames=rows[0].keys(), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        print(out)
        print((out / "summary.csv").read_text())
    finally:
        device("shell", "am", "force-stop", PACKAGE)
        leftovers = device("shell", "dumpsys", "display")
        if DISPLAY_NAME in leftovers:
            raise RuntimeError("Fixture display remains after force-stop")


if __name__ == "__main__":
    main()
