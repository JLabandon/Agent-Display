#!/usr/bin/env python3
"""Run fixed AgentDisplay device checks and preserve one record per attempt."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, redirect_stdout
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from threading import Barrier, Lock
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
import policy
from agentdisplay import Client, print_json, save_frame
from demo import COMPONENT, FIXTURE, fixture_events, run
from fixture_pixels import decode, state_code, target_center
from f05_trace import BUFFER, CAPTURE, REGULAR, SKIP, count_trace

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
        self.fixture_runs = {}
        self.subscriptions = {}
        self.evidence_lock = Lock()

    @contextmanager
    def display(self, **config):
        handle = self.client.create(**config)
        try:
            print_json(dict(display={k: v for k, v in handle.items() if k != "ownerToken"}))
            yield handle
        finally:
            try:
                self.client.release(handle)
            finally:
                stream = self.subscriptions.pop(handle["generation"], None)
                if stream is not None:
                    stream.close()

    def launch(self, display, *, scene="W1", component=COMPONENT, extra=(), slot=0,
               strict=True):
        self.launch_fixture(display, component, "--es", "scene", scene,
                            "--ei", "slot", str(slot), *extra)
        if strict:
            wait_until(lambda: self.client.status(display)["windowCoverage"] == "NATIVE_VIEW",
                       seconds=3, description="ENROLLMENT_TIMEOUT after 3s, expected NATIVE_VIEW")
        return self.pull(display, strict=strict)

    def launch_fixture(self, display, component, *extra):
        self.fixture_runs[display["displayId"]] = run_id = uuid4().hex
        return self.client.launch(display, component, ("--es", "fixture_run", run_id, *extra))

    def pull(self, display, *, after=None, strict=True):
        frame = self.client.pull(display, after=after)
        self.save(frame)
        if strict:
            require(frame[0]["freshnessStatus"] == "VERIFIED"
                    and frame[0]["pixelEvidenceLevel"] == "SF_CAPTURE_LAYER_LOWER_BOUND",
                    "Screenshot lacks checked SF frame bounds")
        return frame

    def save(self, frame):
        with self.evidence_lock:
            print_json(save_frame(frame, self.out))

    def events(self, display):
        return fixture_events(self.client, display["displayId"],
                              self.fixture_runs[display["displayId"]])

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

    def begin(self, display, frame, *, push=False):
        return self.client.think(display, frame[0], push=push)["phaseSeq"]

    def tap(self, display, frame, *, phase_seq=None):
        before = frame[0]
        if phase_seq is None:
            phase_seq = before["phaseSeq"] if before["phase"] == "THINK" else self.begin(display, frame)
        result = self.client.act(display, *target_center(decode(frame[1])),
                                 before["observationId"], phase_seq=phase_seq)
        print_json(result)
        require(result["dispatchStatus"] == "INPUT_FINISHED", "Tap rejected")
        after = self.pull(display, after=result["actionId"])
        require(after[0]["afterActionId"] == result["actionId"]
                and after[0]["captureSequence"] > before["captureSequence"]
                and after[0]["generation"] == before["generation"], "Action correlation lost")
        self.ack(display, result, after, "tap_ack")
        return after

    @contextmanager
    def stream(self, display, frame):
        generation = display["generation"]
        stream = self.subscriptions.get(generation)
        if stream is None:
            stream = self.subscriptions[generation] = self.client.subscribe(display, 120)
            ready, image = next(stream)
            require(not image and ready.get("type") == "READY", "Invalid Push handshake")
        seq = self.begin(display, frame, push=True)
        for control, image in stream:
            if control["phaseSeq"] < seq:
                print_json(dict(obsoletePhase=control))
                continue
            require(not image and control["type"] == "THINK_READY" and control["phaseSeq"] == seq
                    and control["baselineRevision"] == frame[0]["interactionRevisionAtSnapshot"],
                    "Invalid THINK baseline")
            print_json(control)
            break
        else:
            raise RuntimeError("THINK_READY missing")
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
        metrics = {}
        for mode in ("control", "suspended"):
            with self.display(control_hz=0 if mode == "control" else None) as display:
                frame = self.launch(display, scene=self.options.scene)
                initial = self.events(display)
                require(any(e["kind"] == "layout" for e in initial), "Missing fixture layout")
                windows = []
                for cycle in range(self.options.cycles):
                    start = frame[0]["encodingEndNs"]
                    time.sleep(self.options.think)
                    status = self.client.status(display)
                    require(status["activeDemands"] == 0 and status["displayState"] == "ON",
                            "Think demand or display power policy changed")
                    frame = self.pull(display)
                    stop = frame[0]["requestReceivedNs"]
                    recent = [e for e in self.events(display) if start <= e["guestNs"] <= stop]
                    beats = [e for e in recent if e["kind"] == "heartbeat"]
                    require(beats, "Missing heartbeat in a Think interval")
                    require(not any(e["kind"] in {"pause", "stop"} for e in recent),
                            "Display interrupted its fixture lifecycle")
                    timestamps = [start] + [e["guestNs"] for e in beats] + [stop]
                    values = [e["value"] for e in beats]
                    windows.append(dict(seconds=(stop - start) / 1e9, beats=len(beats),
                                        maxGapSeconds=max(b - a for a, b in
                                                          zip(timestamps, timestamps[1:])) / 1e9,
                                        missingTicks=values[-1] - values[0] + 1 - len(values)))
                    print_json(dict(mode=mode, cycle=cycle + 1, status=status, think=windows[-1]))
                metrics[mode] = sum(row["beats"] for row in windows) / sum(
                    row["seconds"] for row in windows)
                require(not any(row["missingTicks"] for row in windows), "Missing business ticks")
        print_json(dict(heartbeatPerSecond=metrics))
        require(metrics["suspended"] >= .8 * metrics["control"],
                "Heartbeat rate fell below 80% of the matched control")

    def f03(self):
        with self.display() as display:
            first = self.launch(display, extra=("--ez", "input", "true"))
            tapped = self.tap(display, first)
            md = tapped[0]
            width, height = md["width"], md["height"]
            with self.stream(display, tapped):
                seq = self.client.status(display)["phaseSeq"]
                swipe = self.client.send_input(display, md["observationId"], "swipe",
                                               width / 2, height - 147,
                                               width / 2, height - 294, 520, phase_seq=seq)
                require(swipe["dispatchStatus"] == "INPUT_FINISHED", "Swipe was interrupted")
                after_swipe = self.pull(display, after=swipe["actionId"])
                counters = self.client.status(display)["phaseCounters"]
                require(counters.get("ACT.confirmed", 0) > 0
                        and not any(".pushDemand.ACT" in key or ".pushDemand.OBSERVE" in key
                                    for key in counters), "ACT suppression counters failed")
                print_json(dict(actChangeCount=counters["ACT.confirmed"],
                                postActionRevision=after_swipe[0]["interactionRevisionAtSnapshot"],
                                phaseCounters=counters))
            print_json(swipe)
            require(swipe["dispatchStatus"] == "INPUT_FINISHED"
                    and swipe["inputEventsConfirmed"] >= 4
                    and swipe["inFlightRevisionChanged"], "Swipe did not survive a structure change")
            ack = self.ack(display, swipe, after_swipe, "swipe_ack")
            offsets = [e["value"] for e in self.events(display) if e["kind"] == "scroll_offset"
                       and swipe["dispatchNs"] <= e["guestNs"] <= ack["guestNs"]]
            require(len(set(offsets)) >= 2 and offsets[-1] == ack["value"] > 0,
                    "Swipe did not produce several scroll positions before UP")
            focus = self.client.act(display, width / 2, height - 55, after_swipe[0]["observationId"],
                                    phase_seq=self.begin(display, after_swipe))
            require(focus["dispatchStatus"] == "INPUT_FINISHED", "Editor focus rejected")
            focused = self.pull(display, after=focus["actionId"])
            action = self.client.send_input(display, focused[0]["observationId"], "text", "ad7",
                                            phase_seq=self.begin(display, focused))
            print_json(action)
            require(action["dispatchStatus"] == "INPUT_FINISHED"
                    and action["inputEventsConfirmed"] >= 6, "Text key sequence was incomplete")
            result = self.pull(display, after=action["actionId"])
            require(self.ack(display, action, result, "text_ack")["value"] == 3,
                    "Editor did not receive complete text")

        with self.display() as display:
            first = self.launch(display, extra=("--ez", "input", "true"))
            md = first[0]
            with self.stream(display, first):
                seq = self.client.status(display)["phaseSeq"]
                x, height = md["width"] / 2, md["height"]
                with ThreadPoolExecutor(1) as worker:
                    job = worker.submit(self.client.send_input, display, md["observationId"], "swipe",
                                        x, height - 147, x, height - 294, 1000, phase_seq=seq)
                    wait_until(lambda: not job.done() and any(
                        event["kind"] == "scroll_offset" for event in self.events(display)),
                        description="real scroll before popup")
                    self.stimulate(display, "popup")
                    wait_until(lambda: any(event["kind"] == "change_popup" for event in self.events(display)),
                               description="popup during the gesture")
                    outcome = job.result(timeout=8)
                require(outcome["dispatchStatus"] == "INPUT_FINISHED"
                        and outcome["inputEventsConfirmed"] >= 4,
                        "Popup or scroll interrupted admitted Android input")
                try:
                    observed = self.pull(display, after=outcome["actionId"], strict=False)
                    print_json(dict(popupObserve=observed[0]["freshnessStatus"],
                                    revision=observed[0]["interactionRevisionAtSnapshot"]))
                except RuntimeError as error:
                    require(any(code in str(error) for code in ("STRUCTURE_UPDATE_PENDING",
                            "UNSTABLE", "CAPTURE_FAILED", "DEADLINE_EXCEEDED")), str(error))
                    print_json(dict(popupObserve="FAILED", reason=str(error)))
                counters = self.client.status(display)["phaseCounters"]
                require(counters.get("ACT.confirmed", 0) > 0
                        and not any(".pushDemand.ACT" in key or ".pushDemand.OBSERVE" in key
                                    for key in counters), "Popup path acquired a prohibited demand")

    def f04(self):
        for mode, refresh in (("B0", 0), ("B1", 1), ("B2", 0), ("Agent", None)):
            with self.display(control_hz=refresh) as display:
                first = self.launch(display, component=FIXTURE + "/.LifecycleWorkload")
                initial_status = self.client.status(display)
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
                final_status = self.client.status(display)
                print_json(dict(mode=mode, lifecycle=events, initial=initial_status, final=final_status))
                if mode == "B1":
                    require(float(final_status["renderRefreshHz"]) <= 1.1,
                            "1 Hz control did not report the requested mode")
                require(final_status["windowCoverage"] == "NATIVE_VIEW",
                        "Input window enrollment was incomplete")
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
                duration = 12000 + self.options.cycles * (int(1000 * self.options.think) + 6000)
                trace = subprocess.Popen(["bash", str(ROOT / "tests/trace.sh"),
                                          self.options.serial, str(path), str(duration)], env=env)
                phases = []
                completed = 0
                try:
                    time.sleep(2)
                    frame = self.pull(display)
                    for _ in range(self.options.cycles):
                        seq = self.begin(display, frame)
                        start = frame[0]["encodingEndNs"]
                        time.sleep(self.options.think)
                        action = self.client.act(display, *target_center(decode(frame[1])),
                                                 frame[0]["observationId"], phase_seq=seq)
                        print_json(dict(mode=mode, action=action))
                        require(action["dispatchStatus"] == "INPUT_FINISHED",
                                "F05 task input was not completed")
                        phases.append(("idle", start, action["gateCheckedNs"]))
                        frame = self.pull(display, after=action["actionId"])
                        self.ack(display, action, frame, "tap_ack")
                        phases.append(("observation", frame[0]["requestReceivedNs"],
                                       frame[0]["encodingEndNs"]))
                        completed += 1
                    require(trace.wait(timeout=duration / 1000 + 15) == 0 and path.is_file(),
                            "Trace collection failed")
                finally:
                    if trace.poll() is None:
                        trace.terminate()
                        trace.wait(timeout=5)
                    (self.out / f"{mode}-phases.json").write_text(json.dumps(
                        dict(phases=phases, attempts=self.options.cycles, completed=completed)) + "\n")
                metrics = count_trace(self.options.trace_processor, path, display["displayId"], phases)
                totals = metrics["counts"]
                events = self.events(display)
                beats = sum(any(kind == "idle" and start <= e["guestNs"] < stop
                                for kind, start, stop in phases)
                            for e in events if e["kind"] == "heartbeat")
                seconds = sum(stop - start for kind, start, stop in phases if kind == "idle") / 1e9
                metrics.update(heartbeatCount=beats, idleSeconds=seconds, heartbeatPerSec=beats / seconds,
                               successfulPulls=completed, successfulClicks=completed,
                               taskAttempts=self.options.cycles)
                (self.out / f"{mode}-trace-metrics.json").write_text(json.dumps(metrics, indent=2) + "\n")
                print_json(dict(mode=mode, metrics=metrics))
                require(totals["observation"][CAPTURE] > 0 and totals["observation"][BUFFER] > 0,
                        "Missing actual observation frame and capture evidence")
                samples[mode] = metrics
        control = samples["control"]["counts"]
        always = samples["always"]["counts"]
        suspended = samples["suspended"]["counts"]
        require(control["idle"][REGULAR] > 0 and control["idle"][BUFFER] > 0,
                "Missing regular GPU queue and app buffer positive controls")
        require(always["idle"][BUFFER] > suspended["idle"][BUFFER],
                "T1 always draw had no demonstrated idle buffer advantage over suspension")
        require(sum(always[p][BUFFER] for p in always) > sum(suspended[p][BUFFER] for p in suspended) > 0,
                "No measured reduction across matched phases")
        require(all(sum(totals[p][SKIP] for p in totals) > 0
                    and sum(totals[p][REGULAR] for p in totals) == 0
                    for totals in (always, suspended)), "T1 GPU output suppression was not demonstrated")
        require(samples["always"]["heartbeatPerSec"] > 0
                and samples["suspended"]["heartbeatPerSec"] >= .8 * samples["always"]["heartbeatPerSec"],
                "T1 heartbeat rate fell below the prespecified 80% control threshold")

    def f06(self):
        with self.display() as display:
            frame = self.launch(display, scene=self.options.scene)
            for _ in range(self.options.cycles):
                if self.options.scene == "W3":
                    frame = self.pull(display, after=frame[0].get("afterActionId"))
                frame = self.tap(display, frame)
            require(self.client.status(display)["activeDemands"] == 0, "Capture demand leaked")

    def f07(self):
        kind = self.options.change
        with self.display() as display:
            if kind == "rotation":
                first = self.launch(display)
                with self.stream(display, first) as stream:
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
            reference = decode(first[1])
            with self.stream(display, first) as stream:
                self.stimulate(display, kind)
                pushed = self.next_push(stream, ("WIDGET", "WINDOW"))
                md, image = pushed
                pixels = decode(image)
                if kind in {"popup", "ime"} and md["freshnessStatus"] != "VERIFIED":
                    raise Unsupported(f"{kind} window/producer scope is unverified on this target")
                observed = state_code(pixels)
                matching = [event for event in self.events(display)
                            if event["kind"] == "change_" + kind and event["state"] == observed
                            and event["guestNs"] <= md["captureStartNs"]]
                require(matching, "Push screenshot state does not match the structural fixture event")
                require(md["freshnessStatus"] == "VERIFIED"
                        and md["eventRevision"] > first[0]["interactionRevisionAtSnapshot"],
                        "Push frame evidence or revision missing")
                if kind == "move":
                    original = target_center(reference)
                    moved = target_center(pixels)
                    require(moved[1] > original[1] + 100, "Target did not move in the image")
                    self.stimulate(display, "move")
                    restored = self.next_push(stream, ("WIDGET",))
                    require(restored[0]["eventRevision"] > md["eventRevision"]
                            and restored[0]["freshnessStatus"] == "VERIFIED"
                            and target_center(decode(restored[1])) == original,
                            "Separately committed A→B→A change was lost")
                elif kind in {"disable", "remove"}:
                    try:
                        target_center(pixels)
                    except ValueError:
                        pass
                    else:
                        raise RuntimeError("The enabled fixture target is still visible")
                elif kind == "insert":
                    require(pixels.color(230, 65) == (0, 0, 255)
                            and reference.color(230, 65) != (0, 0, 255), "Inserted row missing")
                elif kind == "popup":
                    require(pixels.color(pixels.width // 2, pixels.height // 2) !=
                            reference.color(reference.width // 2, reference.height // 2),
                            "Popup did not occlude the old target center")
                elif kind == "ime":
                    require(any(e["kind"] == "ime_insets" and e["value"] > 0
                                and e["guestNs"] <= md["captureStartNs"] for e in self.events(display)),
                            "No actual IME inset before the capture")

    def f08(self):
        with self.display() as display, self.display() as neighbor:
            self.launch(neighbor, component=COMPONENTS[1])
            first = self.launch(display, scene="W2", extra=("--ez", "repeat_notice", "true"))
            original = target_center(decode(first[1]))
            with self.stream(display, first):
                self.stimulate(display, "bounce")
                self.stimulate(neighbor, "move")
                bounce = wait_until(lambda: next(
                    (e for e in self.events(display) if e["kind"] == "same_turn_intermediate"), None),
                    description="same-turn target mutation")
                wait_until(lambda: any(e["kind"] == "change_move" for e in self.events(neighbor)),
                           seconds=7, description="independent neighboring-display stimulus")
                wait_until(lambda: sum(e["kind"] == "heartbeat" and e["guestNs"] > bounce["guestNs"]
                                       for e in self.events(display)) >= 5,
                           description="visual-only progress under THINK")
                status = self.client.status(display)
                counts = status["phaseCounters"]
                print_json(dict(phaseCounters=counts))
                require(not counts.get("THINK.confirmed") and not counts.get("THINK.pushDemand.THINK"),
                        "Visual changes or another display caused a target event")
                self.client.observe(display, status["phaseSeq"])
                require(target_center(decode(self.pull(display)[1])) == original,
                        "The same-turn fixture did not restore the original target")

    def f09(self):
        with self.display() as display:
            first = self.launch(display)
            cursor = first[0]["interactionRevisionAtSnapshot"]
            start = first[0]["captureEndNs"]
            delivered = {}
            with self.stream(display, first) as stream:
                status = self.client.status(display)
                reject(lambda: self.client.pull(display, phase_seq=status["phaseSeq"]), "PULL_WRONG_PHASE")
                require(self.client.status(display)["phaseCounters"].get("OBSERVE.pullDemand.OBSERVE")
                        == status["phaseCounters"].get("OBSERVE.pullDemand.OBSERVE"),
                        "Forbidden Pull acquired a demand")
                for step in range(1, 5):
                    self.stimulate(display, "move")
                    expected = cursor + step
                    for frame in stream:
                        self.save(frame)
                        delivered[frame[0]["eventRevision"]] = frame[0]
                        if frame[0]["eventRevision"] == expected:
                            break
                    require(expected in delivered, f"No terminal outcome for revision {expected}")
            require(list(delivered) == list(range(cursor + 1, cursor + 5)),
                    "Confirmed changes were skipped or duplicated on delivery")
            require(sum(e["kind"] == "change_move" and e["guestNs"] >= start
                        for e in self.events(display)) == 4, "Fixture commit denominator differs")
            print_json(dict(confirmed=4, delivered=delivered))

        with self.display() as display:
            first = self.launch(display, extra=("--ez", "input", "true", "--ei", "act_churn", "40"))
            cursor = first[0]["interactionRevisionAtSnapshot"]
            md = first[0]
            x, height = md["width"] / 2, md["height"]
            with self.stream(display, first) as stream:
                seq = self.client.status(display)["phaseSeq"]
                result = self.client.send_input(display, md["observationId"], "swipe",
                                                x, height - 147, x, height - 294, 1000, phase_seq=seq)
                require(result["dispatchStatus"] == "INPUT_FINISHED", "Long ACT swipe failed")
                event_count = sum(e["kind"] == "change_move"
                                  and result["dispatchNs"] <= e["guestNs"] <= result["dispatchEndNs"]
                                  for e in self.events(display))
                counters = self.client.status(display)["phaseCounters"]
                require(event_count > 32 and counters.get("ACT.confirmed", 0) > 32,
                        "ACT did not commit more changes than the journal can hold")
                require(not counters.get("THINK.pushDemand.ACT", 0)
                        and not counters.get("ACT.pushDemand.ACT", 0),
                        "The long ACT acquired a new Push demand")
                reject(lambda: self.client.journal(display, cursor), "EVENT_HISTORY_OVERFLOW")
                fresh = self.pull(display, after=result["actionId"])
                self.ack(display, result, fresh, "swipe_ack")
                next_seq = self.begin(display, fresh, push=True)
                covered = fresh[0]["interactionRevisionAtSnapshot"]
                control, image = next(stream)
                require(not image and control["type"] == "THINK_READY"
                        and control["phaseSeq"] == next_seq
                        and control["baselineRevision"] == covered,
                        "Persistent stream did not advance coverage through the long ACT")
                self.stimulate(display, "move")
                successor = self.next_push(stream, ("WIDGET",))
                require(successor[0]["eventRevision"] == covered + 1,
                        "Covered revisions were replayed or skipped")
                print_json(dict(actFixtureChanges=event_count, phaseCounters=counters,
                                coveredRevision=covered, nextRevision=successor[0]["eventRevision"]))
            require(self.client.status(display)["activeDemands"] == 0, "A demand survived recovery")

        # Keep the stream idle in OBSERVE while the first Pull's unseen successors expire.
        # Opening THINK must reject that gap independently of any transport backpressure.
        with self.display() as display:
            first = self.launch(display)
            baseline = first[0]["interactionRevisionAtSnapshot"]
            with closing(self.client.subscribe(display, 65)) as stream:
                require(next(stream)[0]["type"] == "READY", "Missing subscription READY")
                for step in range(1, 34):
                    self.stimulate(display, "move")
                    wait_until(lambda: self.client.status(display)["interactionRevision"] >= baseline + step,
                               description=f"independent structure commit {step}")
                before = self.client.status(display)
                require(before["journalExpiredThrough"] > baseline
                        and not before["phaseCounters"].get("THINK.pushDemand.THINK"),
                        "Overflow setup did not expire the Pull baseline")
                reject(lambda: self.begin(display, first, push=True), "EVENT_HISTORY_OVERFLOW")
                closed = self.client.status(display)
                print_json(dict(expiredBeforeThink=before, stopped=closed))
                require(closed["stopped"] and closed["stopReason"].startswith("EVENT_HISTORY_OVERFLOW"),
                        "Missing terminal history gap")
    def f10(self):
        for gate in (True, False):
            with self.display(gate=gate) as display:
                first = self.launch(display)
                md, image = first
                old = md["interactionRevisionAtSnapshot"]
                coordinates = target_center(decode(image))
                # Leave the replacement unread when exercising the stale input gate.
                with ExitStack() as resources:
                    stream = resources.enter_context(self.stream(display, first)) if gate else None
                    seq = self.client.status(display)["phaseSeq"] if gate else self.begin(display, first)
                    self.stimulate(display, "swap")
                    wait_until(lambda: self.client.status(display)["interactionRevision"] > old,
                               description="confirmed stale revision")
                    result = self.client.act(display, *coordinates, md["observationId"], phase_seq=seq)
                    print_json(dict(gate=gate, oldCoordinates=coordinates, action=result))
                    if gate:
                        require(result["dispatchStatus"] == "STALE_OBSERVATION"
                                and not result.get("inputEventsAttempted", 0)
                                and not any(e["kind"] == "wrong_target_ack" for e in self.events(display)),
                                "Gate admitted an obsolete coordinate")
                        replacement = self.next_push(stream, ("WIDGET",))
                        require(target_center(decode(replacement[1])) != coordinates,
                                "Replacement target did not move")
                        self.tap(display, replacement)
                    else:
                        require(result["dispatchStatus"] == "INPUT_FINISHED", "Ungated input failed")
                        final = self.pull(display, after=result["actionId"])
                        self.ack(display, result, final, "wrong_target_ack")
        # Repeat with real planner futures and capture actual replacement/ACK evidence.
        with self.display() as display:
            run(self.client, display, "phases", self.out, 8, late_planner=True)

    def f11(self):
        with self.display() as display:
            reject(lambda: self.client.status(dict(display, ownerToken=str(uuid4()))), "INVALID_HANDLE")
            self.launch(display)
            with closing(self.client.subscribe(display, 8)) as stream:
                require(next(stream)[0]["type"] == "READY", "Missing subscription READY")
                with closing(self.client.subscribe(display, 1)) as duplicate:
                    reject(lambda: next(duplicate), "SUBSCRIBER_EXISTS")
            status = wait_until(lambda: (state if (state := self.client.status(display))["stopped"]
                                         and not state["watching"] else None),
                                description="disconnect terminates the session")
            require(status["activeDemands"] == 0, "A demand survived disconnect")
            reject(lambda: self.client.pull(display), "SESSION_STOPPED")
        with self.display() as display:
            self.launch(display)
            self.client.run("shell", "am", "force-stop", FIXTURE)
            wait_until(lambda: self.client.status(display)["windowCoverage"] != "NATIVE_VIEW",
                       description="crashed window removal")
            self.launch_fixture(display, COMPONENT, "--ez", "secure", "true")
            wait_until(lambda: any(e["kind"] == "create" for e in self.events(display)),
                       description="secure fixture launch")
            reject(lambda: self.client.pull(display), "SECURE_OR_CROSS_USER_WINDOW")
        with self.display() as replacement:
            require(replacement["generation"] != display["generation"], "Generation was reused")
            reject(lambda: self.client.status(display), "INVALID_HANDLE")
            self.tap(replacement, self.launch(replacement))

        closing_display = self.client.create()
        released = False
        try:
            frame = self.launch(closing_display, extra=("--ez", "input", "true"))
            source = frame[0]
            x, height = source["width"] / 2, source["height"]
            seq = self.begin(closing_display, frame)
            with ThreadPoolExecutor(1) as worker:
                swipe = worker.submit(self.client.send_input, closing_display, source["observationId"],
                                      "swipe", x, height - 147, x, height - 295, 1000, phase_seq=seq)
                wait_until(lambda: not swipe.done() and any(
                    e["kind"] == "scroll_offset" for e in self.events(closing_display)),
                    seconds=3, description="in-flight Android scroll before release")
                self.client.release(closing_display)
                released = True
                outcome = swipe.result(timeout=9)
            print_json(dict(releaseDuringInput=outcome))
            require(outcome["dispatchStatus"] == "PARTIAL_INPUT"
                    and outcome["inputEventsConfirmed"] > 0
                    and outcome["cleanupEventsAttempted"] > 0,
                    "Release did not produce explicit partial input and a cleanup attempt")
            reject(lambda: self.client.status(closing_display), "INVALID_HANDLE")
        finally:
            if not released:
                self.client.release(closing_display)

    def f12(self):
        if not self.options.trace_processor:
            raise Blocked("Perfetto Trace Processor required for physical and VD frame checks")
        with self.display() as target, self.display(control_hz=30) as control:
            self.fixture_runs[0] = physical_run = uuid4().hex
            self.client.run("shell", "am", "start", "-W", "--display", "0", "-n",
                            COMPONENTS[2], "--es", "scene", "W2", "--es", "fixture_run", physical_run)
            control_frame = self.launch(control, scene="W2", component=COMPONENTS[1], slot=2)
            frame = self.launch(target, slot=1)
            path = self.out / "ordinary-displays.perfetto-trace"
            env = dict(os.environ, ADB=self.options.adb)
            trace = subprocess.Popen(["bash", str(ROOT / "tests/trace.sh"),
                                      self.options.serial, str(path), "15000"], env=env)
            try:
                time.sleep(2)
                first = self.client.status(control)["sinkFrames"]
                self.tap(control, control_frame)
                after = self.tap(target, frame)
                beats = [e for e in self.events({"displayId": 0}) if e["kind"] == "heartbeat"]
                require(beats and self.client.status(control)["sinkFrames"] > first,
                        "Physical fixture or regular VD lost activity")
                display_dump = self.client.run("shell", "wm", "size").decode()
                size = display_dump.splitlines()[-1].rsplit(": ", 1)[-1].split("x")
                self.client.run("shell", "input", "-d", "0", "tap",
                                str(int(size[0]) // 2), str(int(size[1]) // 2))
                physical_ack = wait_until(lambda: next((e for e in self.events({"displayId": 0})
                    if e["kind"] == "tap_ack"), None), description="physical fixture input ACK")
                window = [("observation", after[0]["requestReceivedNs"], physical_ack["guestNs"])]
                require(trace.wait(timeout=24) == 0, "Physical/VD trace collection failed")
            finally:
                if trace.poll() is None:
                    trace.terminate()
                    trace.wait(timeout=5)
            for logical_id in (0, control["displayId"]):
                metrics = count_trace(self.options.trace_processor, path, logical_id, window)
                print_json(dict(display=logical_id, metrics=metrics))
                require(metrics["counts"]["observation"][BUFFER] > 0,
                        f"No actual HWUI buffer record for display {logical_id}")
            app_uid = self.client.run("shell", "run-as", FIXTURE, "id", "-u").decode().strip()
            require(app_uid.isdecimal() and app_uid != "2000", "Ordinary app UID unavailable")
            reject(lambda: self.client.run("shell", "run-as", FIXTURE, "cmd", "display",
                                           "agentdisplay", "help"), "")

    def f13(self):
        with ExitStack() as resources:
            displays = [resources.enter_context(self.display()) for _ in range(self.options.displays)]
            frames = [self.launch(d, component=COMPONENTS[i], slot=i + 1)
                      for i, d in enumerate(displays)]
            require(len({d["displayId"] for d in displays}) == len(displays), "Duplicate display identity")
            phases = []
            for i, (display, frame) in enumerate(zip(displays, frames)):
                require(state_code(decode(frame[1])) >> 11 == i + 1, "Display content was crossed")
                foreign = frames[(i + 1) % len(frames)][0]["observationId"]
                seq = self.begin(display, frame)
                phases.append(seq)
                result = self.client.act(display, 360, 640, foreign, phase_seq=seq)
                require(result["dispatchStatus"] == "UNKNOWN_OBSERVATION",
                        "Cross-display observation was accepted")
            frames = [self.tap(display, frame, phase_seq=seq)
                      for display, frame, seq in zip(displays, frames, phases)]
            ready = Barrier(len(displays), timeout=8)

            def observe(display, frame):
                with self.stream(display, frame) as stream:
                    ready.wait()
                    self.stimulate(display, "move")
                    return self.next_push(stream, ("WIDGET",))

            with ThreadPoolExecutor(len(displays)) as workers:
                futures = [workers.submit(observe, display, frame)
                           for display, frame in zip(displays, frames)]
                for i, (display, job) in enumerate(zip(displays, futures)):
                    pushed = job.result(timeout=15)
                    require(state_code(decode(pushed[1])) >> 11 == i + 1
                            and pushed[0]["displayId"] == display["displayId"],
                            "Concurrent Push crossed display boundaries")

        # Use fresh displays for the mixed-phase control and reverse the roles.
        with self.display() as a, self.display() as b:
            displays = (a, b)
            frames = [self.launch(d, component=COMPONENTS[i], slot=i + 1,
                                  extra=("--ez", "input", "true")) for i, d in enumerate(displays)]
            for acting in (0, 1):
                watching = 1 - acting
                d, neighbor = displays[acting], displays[watching]
                md = frames[acting][0]
                with self.stream(d, frames[acting]), self.stream(neighbor, frames[watching]) as stream:
                    phase = self.client.status(d)["phaseSeq"]
                    x, height = md["width"] / 2, md["height"]
                    before = self.client.status(d)["phaseCounters"].get("THINK.pushDemand.THINK", 0)
                    with ThreadPoolExecutor(1) as worker:
                        action = worker.submit(self.client.send_input, d, md["observationId"], "swipe",
                                               x, height - 147, x, height - 294, 1000, phase_seq=phase)
                        wait_until(lambda: self.client.status(d)["phase"] == "ACT",
                                   description="active swipe on first display")
                        reject(lambda: self.client.send_input(d, md["observationId"], "tap", x, height / 2,
                                                              phase_seq=phase + 1), "ACT_WRONG_PHASE")
                        reject(lambda: self.client.pull(d, phase_seq=phase + 1), "PULL_WRONG_PHASE")
                        self.stimulate(d, "move")
                        self.stimulate(neighbor, "move")
                        received = self.next_push(stream, ("WIDGET",))
                        finished = action.result(timeout=9)
                    require(received[0]["displayId"] == neighbor["displayId"],
                            "Mixed-phase Push crossed a display boundary")
                    require(finished["dispatchStatus"] == "INPUT_FINISHED", "Mixed-phase swipe failed")
                    frames[acting] = self.pull(d, after=finished["actionId"])
                    after = self.client.status(d)["phaseCounters"]
                    require(after.get("THINK.pushDemand.THINK", 0) == before
                            and after.get("ACT.confirmed", 0) > 0,
                            "The ACT display produced a new Push or lacked a committed scroll")
                    self.client.observe(neighbor, received[0]["phaseSeq"])
                    frames[watching] = self.pull(neighbor)

    @contextmanager
    def f14_case(self, name):
        result = {"case": name, "status": "FAIL"}
        try:
            yield result
            result["status"] = "PASS"
        except Exception as error:
            if isinstance(error, Unsupported):
                result["status"] = "UNSUPPORTED"
            result["reason"] = str(error)
            raise
        finally:
            (self.out / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n")
            print_json(result)

    def f14_sample(self, display, result, *, external=False):
        def reported():
            state = self.client.status(display)
            windows = result["enrollment"] = state["enrollment"]
            states = {window["state"] for window in windows}
            return bool(states) and states <= {"READY", "UNSUPPORTED"} and (
                not external or "UNSUPPORTED" in states)

        wait_until(reported, description="F14 window report")
        start = time.monotonic_ns()
        try:
            frame = self.pull(display, strict=False)
        finally:
            result["pullNs"] = time.monotonic_ns() - start
        md, image = frame
        decode(image)
        result.update({key: md[key] for key in ("generation", "observationId", "captureAttempt",
                      "freshnessStatus", "widgetCoverage", "pixelEvidenceLevel", "captureEvidence")})
        result["png"] = md["observationId"] + ".png"
        if md["freshnessStatus"] == "UNVERIFIED":
            result["unverifiedReasons"] = [
                name for name, missing in (("WIDGET_COVERAGE", md["widgetCoverage"] != "NATIVE_VIEW"),
                                           ("FRAME_PROOF", not md["capturedLayerFrameProof"]))
                if missing]
        require(md["freshnessStatus"] in ("VERIFIED", "UNVERIFIED"), "Invalid capture outcome")
        return frame

    def f14(self):
        with self.f14_case("surface") as surface, self.display() as external:
            self.launch_fixture(external, COMPONENT, "--es", "scene", "Surface")
            frame = self.f14_sample(external, surface, external=True)
            require(frame[0]["freshnessStatus"] == "UNVERIFIED", "Independent surface was overclaimed")
            require(any(item["structureDigest"] == "UNSUPPORTED"
                        for item in surface["captureEvidence"]), "Missing external window stamp")

            reject(lambda: self.begin(external, frame), "INVALID_THINK_BASELINE")

            def continuous():
                events = [e for e in self.events(external) if e["kind"] == "external_frame"]
                surface["externalFrames"] = events
                return len({e["value"] for e in events}) >= 3

            wait_until(continuous, description="continuous independent producer")
        with self.f14_case("settings") as settings, self.display() as display:
            self.client.launch(display, "com.android.settings/.Settings")
            first = self.f14_sample(display, settings)
            if first[0]["freshnessStatus"] != "VERIFIED":
                raise Unsupported("Settings has unsupported window/producer coverage on this image")
            with self.stream(display, first):
                before = first[0]
                seq = self.client.status(display)["phaseSeq"]
                action = self.client.send_input(display, before["observationId"], "swipe",
                                                360, 900, 360, 400, 400, phase_seq=seq)
                require(action["dispatchStatus"] == "INPUT_FINISHED", "Settings swipe not dispatched")
                frame = self.pull(display, after=action["actionId"])
                require(frame[0]["interactionRevisionAtSnapshot"] > before["interactionRevisionAtSnapshot"],
                        "Settings scroll lacks a new verified structural revision")
                before_image, after_image = decode(first[1]), decode(frame[1])
                changed_rows = sum(a != b for a, b in zip(
                    before_image.rows[150:900], after_image.rows[150:900]))
                print_json(dict(settingsChangedRows=changed_rows))
                require(changed_rows >= 100, "Settings list pixels did not move substantially")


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
    policy.options(parser)
    args = parser.parse_args()
    if args.repeat < 1 or args.cycles < 1 or args.think <= 0:
        parser.error("Repetitions, cycles, and Think must be positive")

    args.out.mkdir(parents=True, exist_ok=False)
    client = Client(args.adb, args.serial, policy.selected(args))
    print_json(client.policy.describe())
    prerequisite_error = None
    try:
        props = {key: client.run("shell", "getprop", key).decode().strip() for key in
                 ("ro.build.fingerprint", "ro.build.type", "ro.debuggable", "ro.product.cpu.abi")}
        if props["ro.debuggable"] != "1":
            raise Blocked("ADB target is a stock user image. Patched userdebug Cuttlefish required")
        help_text = client.run("shell", "cmd", "display", "agentdisplay", "help")
        if b"protocol=5" not in help_text:
            raise Blocked("AgentDisplay shell/frame protocol 5 is unavailable on this image")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        prerequisite_error = str(error)
    else:
        prerequisite_error = None
    environment = {"config": client.policy.describe(), "serial": args.serial, "scene": args.scene, "thinkSeconds": args.think,
                   "cycles": args.cycles, "change": args.change}
    environment.update(locals().get("props", {}))
    (args.out / "environment.json").write_text(json.dumps(environment, indent=2) + "\n")

    results = []
    for case in args.cases:
        for attempt in range(1, args.repeat + 1):
            out = args.out / f"{case}-{attempt:02d}"
            out.mkdir()
            trial = Trial(client, out, args)
            started = time.time_ns()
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
                status.update(startedUnixNs=started, endedUnixNs=time.time_ns())
                (out / "result.json").write_text(json.dumps(status, indent=2) + "\n")
            row = dict(case=case, attempt=attempt, **status)
            results.append(row)
            print_json(row)
    (args.out / "summary.json").write_text(json.dumps(results, indent=2) + "\n")
    return int(any(row["status"] != "PASS" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
