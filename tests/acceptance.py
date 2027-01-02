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
import observation
from agentdisplay import Client, print_json, save_frame
from demo import COMPONENT, FIXTURE, fixture_events, run
from fixture_pixels import decode, state_code, target_center
from f05_trace import BUFFER, CAPTURE, REGULAR, SKIP, count_trace, fixture_layer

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
        if self.options is not None:
            config = {**observation.selected(self.options), **config}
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
        return self.pull(display, strict=strict)

    def launch_fixture(self, display, component, *extra):
        self.fixture_runs[display["displayId"]] = run_id = uuid4().hex
        return self.client.launch(display, component, ("--es", "fixture_run", run_id, *extra))

    def pull(self, display, *, after=None, strict=True):
        frame = self.client.pull(display, after=after)
        self.save(frame)
        if strict:
            require(frame[0]["captureStatus"] == "CAPTURED", "Capture failed")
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
        md, payload = frame
        events = [e for e in self.events(display) if e["kind"] == kind
                  and action["dispatchNs"] <= e["guestNs"] <= md["captureStartNs"]]
        observed = state_code(decode(frame))
        print_json(dict(ack=kind, imageState=observed, events=events,
                        drawn=md["drawnWindows"]))
        require(events and events[-1]["state"] == observed,
                f"Fixture {kind} and image state differ")
        return events[-1]

    def begin(self, display, frame, *, push=False):
        return self.client.think(display, frame[0], push=push)["phaseSeq"]

    def tap(self, display, frame, *, phase_seq=None):
        before = frame[0]
        if phase_seq is None:
            phase_seq = before["phaseSeq"] if before["phase"] == "THINK" else self.begin(display, frame)
        result = self.client.act(display, *target_center(decode(frame)),
                                 phase_seq=phase_seq)
        print_json(result)
        require(result["dispatchStatus"] == "INPUT_FINISHED", "Tap rejected")
        after = self.pull(display, after=result["actionId"])
        require(after[0]["afterActionId"] == result["actionId"]
                and int(after[0]["observationId"]) > int(before["observationId"])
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
                    and "pending" in control,
                    "Invalid THINK baseline")
            print_json(control)
            break
        else:
            raise RuntimeError("THINK_READY missing")
        yield stream

    def next_push(self, stream, kinds):
        for frame in stream:
            self.save(frame)
            md, payload = frame
            if md.get("trigger") == "PUSH" and payload:
                return frame
        raise RuntimeError(f"No combined event/screenshot for {kinds}")

    def f01(self):
        with self.display() as display:
            frame = self.launch(display, slot=1)
            raw = self.client.run("shell", "dumpsys", "display").decode()
            (self.out / "display.txt").write_text(raw)
            require("AgentDisplayAdapter" in raw and display["captureLocator"] in raw,
                    "Adapter or display binding missing")
            require(state_code(decode(frame)) >> 11 == 1, "Wrong fixture on display")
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
                swipe = self.client.send_input(display, "swipe",
                                               width / 2, height - 147,
                                               width / 2, height - 294, 520, phase_seq=seq)
                require(swipe["dispatchStatus"] == "INPUT_FINISHED", "Swipe was interrupted")
                after_swipe = self.pull(display, after=swipe["actionId"])
                counters = self.client.status(display)["phaseCounters"]
                # Focusable ancestors overlap the clickable rows. Scrolling alone
                # need not produce a unique changed receiver under the hit policy.
                require(not any(".pushDemand.ACT" in key or ".pushDemand.OBSERVE" in key
                                for key in counters), "Swipe acquired a prohibited demand")
                print_json(dict(actChangeCount=counters.get("ACT.confirmed", 0),
                                postActionId=after_swipe[0]["observationId"],
                                phaseCounters=counters))
            print_json(swipe)
            require(swipe["dispatchStatus"] == "INPUT_FINISHED"
                    and swipe["inputEventsConfirmed"] >= 4, "Swipe did not finish")
            ack = self.ack(display, swipe, after_swipe, "swipe_ack")
            offsets = [e["value"] for e in self.events(display) if e["kind"] == "scroll_offset"
                       and swipe["dispatchNs"] <= e["guestNs"] <= ack["guestNs"]]
            require(len(set(offsets)) >= 2 and offsets[-1] == ack["value"] > 0,
                    "Swipe did not produce several scroll positions before UP")

        # Use the plain fixture for the positive control: its button has no
        # overlapping focusable input container. Check the current ACT only.
        with self.display() as display:
            first = self.launch(display)
            x, y = target_center(decode(first))
            height = first[0]["height"]
            with self.stream(display, first):
                before = self.client.status(display)
                with ThreadPoolExecutor(1) as worker:
                    job = worker.submit(self.client.send_input, display, "swipe",
                                        x, height - 147, x, height - 294, 1000,
                                        phase_seq=before["phaseSeq"])
                    wait_until(lambda: not job.done() and self.client.status(display)["phase"] == "ACT",
                               description="active gesture before target movement")
                    self.stimulate(display, "move")
                    action = job.result(timeout=9)
                moved = self.pull(display, after=action["actionId"])
                counters = self.client.status(display)["phaseCounters"]
                print_json(dict(movement=action, phaseCounters=counters))
                require(action["dispatchStatus"] == "INPUT_FINISHED"
                        and target_center(decode(moved)) == (x, y + 180),
                        "Positive control did not move the target")
                require(any(e["kind"] == "change_move"
                            and action["dispatchNs"] <= e["guestNs"] <= action["dispatchEndNs"]
                            for e in self.events(display)), "Movement missed the gesture")
                require(counters.get("ACT.confirmed", 0) > before["phaseCounters"].get("ACT.confirmed", 0),
                        "Target movement was not confirmed in ACT")
                require(not any(".pushDemand.ACT" in k or ".pushDemand.OBSERVE" in k for k in counters),
                        "Target movement acquired a prohibited demand")

        with self.display() as display:
            editor = self.launch(display, extra=("--ez", "input", "true"))
            focus = self.client.act(display, editor[0]["width"] / 2, editor[0]["height"] - 55,
                                    phase_seq=self.begin(display, editor))
            require(focus["dispatchStatus"] == "INPUT_FINISHED", "Editor focus rejected")
            focused = self.pull(display, after=focus["actionId"])
            action = self.client.send_input(display, "text", "ad7",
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
                    job = worker.submit(self.client.send_input, display, "swipe",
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
                observed = self.pull(display, after=outcome["actionId"], strict=False)
                print_json(dict(popupObserve=observed[0]["captureStatus"]))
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

    def fixture_layer(self, component):
        return fixture_layer(self.client.run("shell", "dumpsys", "SurfaceFlinger").decode(),
                             component)

    def f05(self):
        if not self.options.trace_processor:
            raise Blocked("Perfetto Trace Processor path required for actual buffer counts")
        samples = {}
        for mode, suspend, control in (("control", False, 0), ("always", False, None),
                                       ("suspended", True, None)):
            with self.display(suspend=suspend, control_hz=control) as display:
                self.launch(display, scene="W2")
                layer = self.fixture_layer(COMPONENT)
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
                        action = self.client.act(display, *target_center(decode(frame)),
                                                 phase_seq=seq)
                        print_json(dict(mode=mode, action=action))
                        require(action["dispatchStatus"] == "INPUT_FINISHED",
                                "F05 task input was not completed")
                        phases.append(("idle", start, action["actionStartNs"]))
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
                require(layer == self.fixture_layer(COMPONENT), "Fixture layer changed")
                metrics = count_trace(self.options.trace_processor, path, display["displayId"],
                                      phases, layer)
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
                require(pushed[0]["captureStatus"] == "CAPTURED", "Rotation capture failed")
                return
            extras = ()
            if kind == "ime":
                extras += ("--ez", "input", "true")
            first = self.launch(display, extra=extras)
            reference = decode(first)
            with self.stream(display, first) as stream:
                self.stimulate(display, kind)
                pushed = self.next_push(stream, ("WIDGET", "WINDOW"))
                md, image = pushed
                pixels = decode((md, image))
                observed = state_code(pixels)
                matching = [event for event in self.events(display)
                            if event["kind"] == "change_" + kind and event["state"] == observed
                            and event["guestNs"] <= md["captureStartNs"]]
                require(matching, "Push screenshot state does not match the structural fixture event")
                require(md["captureStatus"] == "CAPTURED"
                        and int(md["observationId"]) > int(first[0]["observationId"]),
                        "Push image did not advance")
                if kind == "move":
                    original = target_center(reference)
                    moved = target_center(pixels)
                    require(moved[1] > original[1] + 100, "Target did not move in the image")
                    self.stimulate(display, "move")
                    restored = self.next_push(stream, ("WIDGET",))
                    require(int(restored[0]["observationId"]) > int(md["observationId"])
                            and restored[0]["captureStatus"] == "CAPTURED"
                            and target_center(decode(restored)) == original,
                            "Separately committed A→B→A change was lost")
                elif kind in {"disable", "remove"}:
                    try:
                        target_center(pixels)
                    except ValueError:
                        pass
                    else:
                        raise RuntimeError("The enabled fixture target is still visible")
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
            original = target_center(decode(first))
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
                require(target_center(decode(self.pull(display))) == original,
                        "The same-turn fixture did not restore the original target")

    def f09(self):
        with self.display() as display:
            frame = self.launch(display)
            with self.stream(display, frame) as stream:
                for _ in range(41):
                    self.stimulate(display, "move")
                    frame = self.next_push(stream, ("MOVED",))
                self.tap(display, frame)

    def f10(self):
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

        closing_display = self.client.create(**observation.selected(self.options))
        released = False
        try:
            frame = self.launch(closing_display, extra=("--ez", "input", "true"))
            source = frame[0]
            x, height = source["width"] / 2, source["height"]
            seq = self.begin(closing_display, frame)
            with ThreadPoolExecutor(1) as worker:
                swipe = worker.submit(self.client.send_input, closing_display,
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
            layers = {0: self.fixture_layer(COMPONENTS[2]),
                      control["displayId"]: self.fixture_layer(COMPONENTS[1])}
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
                layer = self.fixture_layer(COMPONENTS[2 if logical_id == 0 else 1])
                require(layer == layers[logical_id], "Fixture layer changed")
                metrics = count_trace(self.options.trace_processor, path, logical_id, window, layer)
                print_json(dict(display=logical_id, metrics=metrics))
                require(metrics["counts"]["observation"][BUFFER] > 0,
                        f"No SF buffer transaction for display {logical_id}")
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
                require(state_code(decode(frame)) >> 11 == i + 1, "Display content was crossed")
                seq = self.begin(display, frame)
                phases.append(seq)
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
                    require(state_code(decode(pushed)) >> 11 == i + 1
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
                        action = worker.submit(self.client.send_input, d, "swipe",
                                               x, height - 147, x, height - 294, 1000, phase_seq=phase)
                        wait_until(lambda: self.client.status(d)["phase"] == "ACT",
                                   description="active swipe on first display")
                        reject(lambda: self.client.send_input(d, "tap", x, height / 2,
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
        decode((md, image))
        result.update({key: md[key] for key in ("generation", "observationId",
                      "captureStatus", "widgetCoverage", "drawnWindows")})
        result["image"] = observation.path(Path(), md).name
        require(md["captureStatus"] == "CAPTURED", "Capture failed")
        return frame

    def f14(self):
        with self.f14_case("surface") as surface, self.display() as external:
            self.launch_fixture(external, COMPONENT, "--es", "scene", "Surface")
            frame = self.f14_sample(external, surface, external=True)
            require(frame[0]["widgetCoverage"] != "NATIVE_VIEW", "Surface coverage overclaimed")

            def continuous():
                events = [e for e in self.events(external) if e["kind"] == "external_frame"]
                surface["externalFrames"] = events
                return len({e["value"] for e in events}) >= 3

            wait_until(continuous, description="continuous independent producer")
        with self.f14_case("settings") as settings, self.display() as display:
            self.client.launch(display, "com.android.settings/.Settings")
            first = self.f14_sample(display, settings)
            if first[0]["widgetCoverage"] != "NATIVE_VIEW":
                raise Unsupported("Settings has unsupported window/producer coverage on this image")
            with self.stream(display, first):
                before = first[0]
                seq = self.client.status(display)["phaseSeq"]
                action = self.client.send_input(display, "swipe",
                                                360, 900, 360, 400, 400, phase_seq=seq)
                require(action["dispatchStatus"] == "INPUT_FINISHED", "Settings swipe not dispatched")
                frame = self.pull(display, after=action["actionId"])
                before_image, after_image = decode(first), decode(frame)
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
    parser.add_argument("--change", choices=("move", "disable", "remove", "popup", "ime", "rotation"),
                        default="move")
    parser.add_argument("--displays", type=int, choices=(2, 4), default=2)
    parser.add_argument("--trace-processor")
    policy.options(parser)
    observation.options(parser)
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
        if b"protocol=7" not in help_text:
            raise Blocked("AgentDisplay shell/frame protocol 7 is unavailable on this image")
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
