#!/usr/bin/env python3
"""Run fixed AgentDisplay device checks and preserve one record per attempt."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, redirect_stdout
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
from agentdisplay import Client, print_json, save_frame
from demo import COMPONENT, FIXTURE, fixture_events, run
from fixture_pixels import decode, state_code, target_center

COMPONENTS = [COMPONENT, FIXTURE + "/.SecondaryWorkload",
              FIXTURE + "/.SecondaryWorkload$Third", FIXTURE + "/.SecondaryWorkload$Fourth"]


class Blocked(RuntimeError):
    pass


class Unsupported(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def wait_until(probe, seconds=5, description="condition"):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = probe()
        if result:
            return result
        time.sleep(.09)
    raise RuntimeError(f"Timed out waiting for {description}")


def reject(call, expect):
    try:
        call()
    except RuntimeError as error:
        require(expect in str(error), str(error))
        return
    raise RuntimeError("Operation unexpectedly succeeded")


class Trial:
    def __init__(self, client, out, options):
        self.client, self.out, self.options = client, out, options

    @contextmanager
    def display(self, **config):
        handle = self.client.create(**config)
        try:
            print_json(dict(display={k: v for k, v in handle.items() if k != "ownerToken"}))
            yield handle
        finally:
            self.client.release(handle)

    def launch(self, display, *, scene="W1", component=COMPONENT, extra=(), slot=0,
               strict=True):
        self.client.launch(display, component,
                           ("--es", "scene", scene, "--ei", "slot", str(slot), *extra))
        if strict:
            wait_until(lambda: self.client.status(display)["windowCoverage"] == "NATIVE_VIEW",
                       seconds=3, description="widget enrollment")
        return self.pull(display, strict=strict)

    def pull(self, display, *, after=None, strict=True):
        frame = self.client.pull(display, after=after)
        self.save(frame)
        if strict:
            require(frame[0]["freshnessStatus"] == "VERIFIED"
                    and frame[0]["pixelEvidenceLevel"] == "SF_CAPTURE_LAYER_LOWER_BOUND",
                    "Screenshot lacks checked SF frame bounds")
        return frame

    def save(self, frame):
        print_json(save_frame(frame, self.out))

    def events(self, display):
        return fixture_events(self.client, display["displayId"])

    def stimulate(self, display, kind):
        output = self.client.run("shell", "am", "broadcast", "-n", FIXTURE + "/.Control",
                                 "--es", "fixture_change", kind, "--ei", "display",
                                 str(display["displayId"])).decode()
        require("result=1" in output, "Fixture stimulus did not reach the selected display")

    def ack(self, display, action, frame, kind):
        md, png = frame
        events = [e for e in self.events(display) if e["kind"] == kind
                  and action["dispatchNs"] <= e["guestNs"] <= md["captureStartNs"]]
        observed = state_code(decode(png))
        print_json(dict(ack=kind, imageState=observed, events=events,
                        captureAttempt=md.get("captureAttempt")))
        require(events and events[-1]["state"] == observed,
                f"Fixture {kind} and image state differ")
        return events[-1]

    def tap(self, display, frame):
        before = frame[0]
        result = self.client.act(display, *target_center(decode(frame[1])),
                                 before["observationId"])
        print_json(result)
        require(result["dispatchStatus"] == "INPUT_FINISHED", "Tap rejected")
        after = self.pull(display, after=result["actionId"])
        require(after[0]["afterActionId"] == result["actionId"], "Action correlation lost")
        self.ack(display, result, after, "tap_ack")
        return after

    @contextmanager
    def stream(self, display, frame, seconds=8):
        cursor = frame[0]["interactionRevisionAtSnapshot"]
        with closing(self.client.subscribe(display, seconds, cursor)) as stream:
            ready = next(stream)
            require(ready[0].get("type") == "READY"
                    and ready[0].get("resumeFromRevision") == cursor, "Invalid Push handshake")
            yield stream

    def next_push(self, stream, kinds):
        for frame in stream:
            self.save(frame)
            md, png = frame
            if set(kinds).intersection(md.get("changedKinds", ())) and png:
                require(md["interactionRevisionAtSnapshot"] >= md["eventRevision"],
                        "Image claim precedes event revision")
                return frame
        raise RuntimeError(f"No combined event/screenshot for {kinds}")

    def f01(self):
        with self.display() as display:
            frame = self.launch(display, slot=1)
            raw = self.client.run("shell", "dumpsys", "display").decode()
            (self.out / "display.txt").write_text(raw)
            require("AgentDisplayAdapter" in raw and display["captureLocator"] in raw,
                    "Adapter or display binding missing")
            require(state_code(decode(frame[1])) >> 11 == 1, "Wrong fixture on display")
            self.tap(display, frame)
        reject(lambda: self.client.status(display), "INVALID_HANDLE")
        wait_until(lambda: display["captureLocator"] not in
                   self.client.run("shell", "dumpsys", "display").decode(),
                   description="DMS device release")

    def f02(self):
        for mode in ("control", "suspended"):
            with self.display(control_hz=0 if mode == "control" else None) as display:
                frame = self.launch(display, scene=self.options.scene)
                start = frame[0]["captureEndNs"]
                initial = self.events(display)
                for cycle in range(self.options.cycles):
                    time.sleep(self.options.think)
                    status = self.client.status(display)
                    require(status["activeDemands"] == 0 and status["displayState"] == "ON",
                            "Think demand or display power policy changed")
                    print_json(dict(mode=mode, cycle=cycle + 1, status=status))
                final = self.events(display)
                recent = [event for event in final if event["guestNs"] >= start]
                require(any(e["kind"] == "layout" for e in initial), "Missing fixture layout")
                require(sum(e["kind"] == "heartbeat" for e in recent) >= self.options.cycles,
                        "No sustained heartbeat")
                require(not any(e["kind"] in {"pause", "stop"} for e in recent),
                        "Active display interrupted lifecycle")

    def f03(self):
        with self.display() as display:
            first = self.launch(display, extra=("--ez", "input", "true"))
            tapped = self.tap(display, first)
            md = tapped[0]
            width, height = md["width"], md["height"]
            swipe = self.client.send_input(display, md["observationId"], "swipe",
                                           width / 2 - 80, height - 250,
                                           width / 2 + 80, height - 250, 350)
            require(swipe["dispatchStatus"] == "INPUT_FINISHED", "Swipe dispatch rejected")
            after_swipe = self.pull(display, after=swipe["actionId"])
            self.ack(display, swipe, after_swipe, "swipe_ack")
            focus = self.client.act(display, width / 2, height - 55, after_swipe[0]["observationId"])
            require(focus["dispatchStatus"] == "INPUT_FINISHED", "Editor focus rejected")
            focused = self.pull(display, after=focus["actionId"])
            action = self.client.send_input(display, focused[0]["observationId"], "text", "ad7")
            require(action["dispatchStatus"] == "INPUT_FINISHED", "Text dispatch rejected")
            result = self.pull(display, after=action["actionId"])
            require(self.ack(display, action, result, "text_ack")["value"] == 3,
                    "Editor did not receive complete text")

    def f04(self):
        for mode, refresh in (("B0", 0), ("B1", 1), ("B2", 0), ("Agent", None)):
            with self.display(control_hz=refresh) as display:
                first = self.launch(display, component=FIXTURE + "/.LifecycleWorkload")
                if mode == "B2":
                    self.client.control_surface(display, False)
                    wait_until(lambda: self.client.status(display)["displayState"] == "OFF",
                               description="VD detached")
                time.sleep(self.options.think)
                if mode == "B2":
                    last = self.client.status(display)["sinkFrames"]
                    self.client.control_surface(display, True)
                    wait_until(lambda: self.client.status(display)["displayState"] == "ON"
                               and self.client.status(display)["sinkFrames"] > last,
                               description="VD restored with a new sink frame")
                final = self.pull(display)
                events = [e for e in self.events(display)
                          if first[0]["captureEndNs"] <= e["guestNs"] <= final[0]["captureStartNs"]]
                print_json(dict(mode=mode, lifecycle=events))
                if mode != "B2":
                    require(any(e["kind"] == "subscription_tick" for e in events)
                            and not any(e["kind"] == "subscription_inactive" for e in events),
                            f"{mode} did not maintain its active subscription")
                self.tap(display, final)

    def f05(self):
        if not self.options.trace_processor:
            raise Blocked("Perfetto Trace Processor path required for actual buffer counts")
        samples = {}
        for mode, suspend, control in (("control", False, 0), ("always", False, None),
                                       ("suspended", True, None)):
            with self.display(suspend=suspend, control_hz=control) as display:
                self.launch(display, scene="W2")
                path = self.out / f"{mode}.perfetto-trace"
                env = dict(os.environ, ADB=self.options.adb)
                trace = subprocess.Popen(["bash", str(ROOT / "tests/trace.sh"),
                                          self.options.serial, str(path)], env=env)
                try:
                    time.sleep(2)
                    start = self.pull(display)[0]["captureStartNs"]
                    for _ in range(self.options.cycles):
                        time.sleep(self.options.think)
                        finish = self.pull(display)[0]["captureEndNs"]
                    require(trace.wait(timeout=80) == 0 and path.is_file(), "Trace collection failed")
                finally:
                    if trace.poll() is None:
                        trace.terminate()
                        trace.wait(timeout=5)
                display_id = int(display["displayId"])
                query = ("SELECT name, COUNT(*) AS total FROM slice "
                         f"WHERE ts BETWEEN {int(start)} AND {int(finish)} AND "
                         f"(name = 'AgentDisplay#bufferProduced d={display_id}' "
                         "OR name GLOB 'AgentDisplay#captureBound *' "
                         "OR name GLOB 'AgentDisplay#regularQueue *' "
                         "OR name = 'AgentDisplay#widgetSnapshot') GROUP BY name")
                rows = list(csv.DictReader(io.StringIO(subprocess.check_output(
                    [self.options.trace_processor, "query", "--quiet", "--format", "csv",
                     str(path), query], text=True))))
                print_json(dict(mode=mode, counts=rows))
                samples[mode] = dict(
                    buffers=sum(int(row["total"]) for row in rows if "bufferProduced" in row["name"]),
                    regular=sum(int(row["total"]) for row in rows if "regularQueue" in row["name"]))
                require(any("captureBound" in row["name"] for row in rows),
                        "Missing actual SF snapshot evidence")
        require(samples["always"]["buffers"] > samples["suspended"]["buffers"] > 0,
                "No measured buffer suppression")
        require(samples["control"]["regular"] > 0, "No successful GPU queue for the positive control")
        require(samples["always"]["regular"] == samples["suspended"]["regular"] == 0,
                "T1 submitted a regular output frame")

    def f06(self):
        with self.display() as display:
            frame = self.launch(display, scene=self.options.scene)
            for _ in range(self.options.cycles):
                frame = self.tap(display, frame)
            require(self.client.status(display)["activeDemands"] == 0, "Capture demand leaked")

    def f07(self):
        kind = self.options.change
        with self.display() as display:
            if kind == "rotation":
                first = self.launch(display)
                with self.stream(display, first, seconds=12) as stream:
                    result = self.client.run("shell", "wm", "user-rotation", "-d",
                                             str(display["displayId"]), "lock", "1")
                    print_json(dict(rotationCommand=result.decode()))
                    try:
                        pushed = self.next_push(stream, ("DISPLAY",))
                    except RuntimeError as error:
                        if self.client.status(display)["rotation"] == first[0]["rotation"]:
                            raise Unsupported("The target display preserved its rotation") from error
                        raise
                require(pushed[0]["rotation"] != first[0]["rotation"], "Rotation image is obsolete")
                require(pushed[0]["freshnessStatus"] == "VERIFIED", "Rotated capture is unverified")
                return
            extras = ()
            if kind == "ime":
                extras += ("--ez", "input", "true")
            first = self.launch(display, extra=extras)
            with self.stream(display, first) as stream:
                self.stimulate(display, kind)
                pushed = self.next_push(stream, ("WIDGET", "WINDOW"))
            md, image = pushed
            observed = state_code(decode(image))
            matching = [event for event in self.events(display)
                        if event["kind"] == "change_" + kind and event["state"] == observed
                        and event["guestNs"] <= md["captureStartNs"]]
            require(matching, "Push screenshot state does not match the structural fixture event")
            require(md["freshnessStatus"] == "VERIFIED", "Push frame proof unavailable")

    def f08(self):
        with self.display() as display, self.display() as neighbor:
            self.launch(neighbor, component=COMPONENTS[1],
                        extra=("--es", "change", "move", "--ei", "change_ms", "4500"))
            first = self.launch(display, scene="W2", extra=("--ez", "repeat_notice", "true"))
            with self.stream(display, first, seconds=7) as stream:
                changes = [md for md, _ in stream]
            print_json(dict(observedEvents=changes))
            require(not changes, "Visual changes or another display caused a target event")
            require(any(e["kind"] == "change_move" for e in self.events(neighbor)),
                    "Other-display stimulus did not run")

    def f09(self):
        with self.display() as display:
            first = self.launch(display, extra=("--es", "change", "move", "--ei", "change_ms",
                                               "3500", "--ei", "change_count", "60",
                                               "--ei", "change_spacing_ms", "90"))
            cursor = first[0]["interactionRevisionAtSnapshot"]
            with self.stream(display, first) as stream, ThreadPoolExecutor(max_workers=1) as worker:
                time.sleep(3.5)
                capture = worker.submit(self.client.pull, display)
                for frame in stream:
                    self.save(frame)
                try:
                    self.save(capture.result(timeout=10))
                except RuntimeError as error:
                    require(any(tag in str(error) for tag in ("UNSTABLE", "PRODUCER_BUSY",
                            "STRUCTURE_UPDATE_PENDING", "DEADLINE_EXCEEDED", "CAPTURE_FAILED")),
                            str(error))
                    print_json(dict(concurrentPullFailure=str(error)))
            wait_until(lambda: self.client.status(display)["interactionRevision"] > cursor + 32,
                       description="revision history overflow")
            reject(lambda: self.client.journal(display, cursor), "EVENT_HISTORY_OVERFLOW")
            require(self.client.status(display)["activeDemands"] == 0, "Demand survived timeout")

    def f10(self):
        for gate in (True, False):
            with self.display(gate=gate) as display:
                first = self.launch(display, extra=("--es", "change", "insert",
                                                   "--ei", "change_ms", "3500"))
                md, image = first
                old = md["interactionRevisionAtSnapshot"]
                wait_until(lambda: self.client.status(display)["interactionRevision"] > old,
                           description="confirmed stale revision")
                result = self.client.act(display, *target_center(decode(image)), md["observationId"])
                print_json(dict(gate=gate, action=result))
                require(result["dispatchStatus"] == ("STALE_OBSERVATION" if gate else "INPUT_FINISHED"),
                        "Unexpected stale-input outcome")
                if not gate:
                    final = self.pull(display, after=result["actionId"])
                    self.ack(display, result, final, "tap_ack")
        # Repeat with real planner futures and capture actual replacement/ACK evidence.
        with self.display() as display:
            run(self.client, display, "push", self.out, 8, late_planner=True)

    def f11(self):
        with self.display() as display:
            reject(lambda: self.client.status(dict(display, ownerToken=str(uuid4()))), "INVALID_HANDLE")
            first = self.launch(display)
            with self.stream(display, first):
                pass
            wait_until(lambda: not self.client.status(display)["watching"],
                       description="disconnected subscriber cleanup")
            self.client.run("shell", "am", "force-stop", FIXTURE)
            wait_until(lambda: self.client.status(display)["windowCoverage"] != "NATIVE_VIEW",
                       description="crashed window removal")
            previous = {event["guestNs"] for event in self.events(display) if event["kind"] == "create"}
            self.client.launch(display, COMPONENT, ("--ez", "secure", "true"))
            wait_until(lambda: any(e["kind"] == "create" and e["guestNs"] not in previous
                                   for e in self.events(display)), description="secure fixture launch")
            reject(lambda: self.client.pull(display), "SECURE_OR_CROSS_USER_WINDOW")

    def f12(self):
        with self.display() as target, self.display(control_hz=30) as control:
            self.client.run("shell", "am", "start", "-W", "--display", "0", "-n",
                            COMPONENTS[2], "--es", "scene", "W2")
            self.launch(control, scene="W2", component=COMPONENTS[1], slot=2)
            frame = self.launch(target, slot=1)
            first = self.client.status(control).get("sinkFrames", 0)
            self.tap(target, frame)
            wait_until(lambda: self.client.status(control).get("sinkFrames", 0) > first,
                       description="regular VD frame production")
            require(any(e["kind"] == "heartbeat" for e in self.events({"displayId": 0})),
                    "Physical fixture heartbeat missing")
            reject(lambda: self.client.run("shell", "run-as", FIXTURE, "cmd", "display",
                                           "agentdisplay", "help"), "ADB command failed")

    def f13(self):
        with ExitStack() as resources:
            displays = [resources.enter_context(self.display()) for _ in range(self.options.displays)]
            frames = [self.launch(d, component=COMPONENTS[i], slot=i + 1)
                      for i, d in enumerate(displays)]
            require(len({d["displayId"] for d in displays}) == len(displays), "Duplicate display identity")
            for i, (display, frame) in enumerate(zip(displays, frames)):
                require(state_code(decode(frame[1])) >> 11 == i + 1, "Display content was crossed")
                foreign = frames[(i + 1) % len(frames)][0]["observationId"]
                result = self.client.act(display, 360, 640, foreign)
                require(result["dispatchStatus"] == "UNKNOWN_OBSERVATION",
                        "Cross-display observation was accepted")
                updated = self.tap(display, frame)
                with self.stream(display, updated) as stream:
                    self.stimulate(display, "move")
                    pushed = self.next_push(stream, ("WIDGET",))
                require(state_code(decode(pushed[1])) >> 11 == i + 1
                        and pushed[0]["displayId"] == display["displayId"],
                        "Push crossed display boundaries")

    def f14(self):
        with self.display() as external:
            frame = self.launch(external, scene="Surface", strict=False)
            require(frame[0]["freshnessStatus"] == "UNVERIFIED", "Independent surface was overclaimed")
            require(any(e["kind"] == "external_frame" for e in self.events(external)),
                    "Independent producer did not submit")
        with self.display() as display:
            self.client.launch(display, "com.android.settings/.Settings")
            first = self.pull(display, strict=False)
            if first[0]["freshnessStatus"] != "VERIFIED":
                raise Unsupported("Settings has unsupported window/producer coverage on this image")
            with self.stream(display, first) as stream:
                before = first[0]
                action = self.client.send_input(display, before["observationId"], "swipe",
                                                360, 900, 360, 400, 400)
                require(action["dispatchStatus"] == "INPUT_FINISHED", "Settings swipe not dispatched")
                self.next_push(stream, ("WIDGET", "WINDOW"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=os.getenv("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cases", nargs="+", choices=[f"F{i:02d}" for i in range(1, 15)],
                        default=[f"F{i:02d}" for i in range(1, 15)])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--cycles", type=int, default=1)
    parser.add_argument("--think", type=float, default=4)
    parser.add_argument("--scene", choices=("W1", "W2", "W3"), default="W1")
    parser.add_argument("--change", choices=("move", "disable", "remove", "insert", "popup", "ime", "rotation"),
                        default="move")
    parser.add_argument("--displays", type=int, choices=(2, 4), default=2)
    parser.add_argument("--trace-processor")
    args = parser.parse_args()
    if args.repeat < 1 or args.cycles < 1 or args.think <= 0:
        parser.error("Repetitions, cycles, and Think must be positive")

    args.out.mkdir(parents=True, exist_ok=False)
    client = Client(args.adb, args.serial)
    prerequisite_error = None
    try:
        props = {key: client.run("shell", "getprop", key).decode().strip() for key in
                 ("ro.build.fingerprint", "ro.build.type", "ro.debuggable", "ro.product.cpu.abi")}
        if props["ro.debuggable"] != "1":
            raise Blocked("ADB target is a stock user image. Patched userdebug Cuttlefish required")
        client.run("shell", "cmd", "display", "agentdisplay", "help")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        prerequisite_error = str(error)
    else:
        prerequisite_error = None
    environment = {"serial": args.serial, "scene": args.scene, "thinkSeconds": args.think,
                   "cycles": args.cycles, "change": args.change}
    environment.update(locals().get("props", {}))
    (args.out / "environment.json").write_text(json.dumps(environment, indent=2) + "\n")

    results = []
    for case in args.cases:
        for attempt in range(1, args.repeat + 1):
            out = args.out / f"{case}-{attempt:02d}"
            out.mkdir()
            trial = Trial(client, out, args)
            with (out / "events.jsonl").open("w") as log, redirect_stdout(log):
                try:
                    if prerequisite_error:
                        raise Blocked(prerequisite_error)
                    client.run("shell", "am", "force-stop", FIXTURE)
                    getattr(trial, case.lower())()
                    status = {"status": "PASS"}
                except Blocked as error:
                    status = {"status": "BLOCKED", "reason": str(error)}
                except Unsupported as error:
                    status = {"status": "UNSUPPORTED", "reason": str(error)}
                except (RuntimeError, OSError, ValueError, EOFError, StopIteration, subprocess.TimeoutExpired) as error:
                    status = {"status": "FAIL", "reason": str(error)}
                finally:
                    if not prerequisite_error:
                        try:
                            fixture_log = client.run("shell", "logcat", "-d", "-s", "-v", "brief",
                                                     "AgentDisplayFixture:I")
                            (out / "fixture.log").write_bytes(fixture_log)
                            client.run("shell", "am", "force-stop", FIXTURE)
                        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                            status = {"status": "FAIL", "reason": f"Evidence or cleanup: {error}"}
                (out / "result.json").write_text(json.dumps(status, indent=2) + "\n")
            row = dict(case=case, attempt=attempt, **status)
            results.append(row)
            print_json(row)
    (args.out / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    return int(any(row["status"] != "PASS" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
