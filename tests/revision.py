#!/usr/bin/env python3
"""R1–R9 on a protocol 8 guest. The oracle is never a planner input."""
import argparse
import asyncio
from contextlib import redirect_stdout
import json
import os
from pathlib import Path

from acceptance import (Trial, Client, COMPONENTS, FIXTURE, require, wait_until, reject,
                        print_json, decode, target_center, state_code)
from demo import DeviceTransport
from event_loop import Runtime
from policy import Policy
import observation
from agentdisplay import save_frame
from fixture_pixels import matches

CASES = tuple(f"R{i}" for i in range(1, 10))


class Checks(Trial):
    def ready(self, handle):
        state = self.client.status(handle)
        print_json(dict(status=state))
        return state

    def release_check(self, handle):
        reject(lambda: self.client.status(handle), "INVALID_HANDLE")
        wait_until(lambda: handle["captureLocator"] not in
                   self.client.run("shell", "dumpsys", "display").decode(),
                   description="released display")

    def enroll(self):
        pid = None
        for mode, delay in (("cold", 0), ("warm", 0), ("delayed", 650)):
            with self.display() as h:
                first = self.launch(h, slot=1, extra=("--ei", "watch_delay", str(delay)))
                current = self.client.run("shell", "pidof", FIXTURE).strip()
                print_json(dict(mode=mode, pid=current.decode()))
                if mode == "warm":
                    require(current and current == pid, "Fixture process was not warm")
                pid = current
                require(state_code(decode(first)) >> 11 == 1, "Wrong fixture")
                status = self.ready(h)
                if delay:
                    ev = self.events(h)
                    start, end = [e["guestNs"] for e in ev if e["kind"] in ("delay_begin", "delay_end")]
                    print_json(dict(start=start, end=end))
                    require(end - start >= delay * 1000000 and any(
                        x["pipe"] == "TIMEOUT" and x["state"] == "READY"
                        for x in status["enrollment"]), "Late callback evidence missing")
                self.tap(h, first)
            self.release_check(h)

    def source(self, h, kind):
        first = self.launch(h, extra=("--ez", "facts", "true", "--ez", "container",
                                      str(kind == "container").lower()))
        require(not first[0]["events"], "Unexpected initial events")
        if kind == "container":
            self.flash(h)
        else:
            before = self.client.status(h)["factSequence"]
            self.stimulate(h, kind)
            if kind == "toast":
                wait_until(lambda: any(e["kind"] == "toast_requested" for e in self.events(h)),
                           description="fixture Toast request")
                import time
                time.sleep(3)  # Device test only, allow the transient system UI to dismiss.
            else:
                wait_until(lambda: self.client.status(h)["factSequence"] > before,
                           description="error snapshot")
        expected = dict(type="live" if kind == "container" else kind,
                        text="AD533-" + self.fixture_runs[h["displayId"]])
        received = self.pull(h)[0]["events"]
        print_json(dict(source=kind, received=received, oracle=self.events(h)))
        require(received == [expected] and not self.pull(h)[0]["events"], "Source missing or replayed")

    def flash(self, handle):
        old = self.client.status(handle)
        self.stimulate(handle, "notice")
        wait_until(lambda: self.client.status(handle)["factSequence"] > old["factSequence"],
                   description="live message")
        shown = self.client.status(handle)
        self.stimulate(handle, "hide")
        wait_until(lambda: self.client.status(handle)["factSequence"] > shown["factSequence"],
                   description="live message cleared")

    def exercise(self, h, stimulus, slot=0, initial=None):
        act = stimulus == "ACT"
        extra = ("--ez", "facts", "true", "--ez", "act_message", str(act).lower())
        first = initial or self.launch(h, slot=slot, component=COMPONENTS[slot], extra=extra)
        self.ready(h)
        trace, entries = [], []
        test = self
        policy = self.client.policy
        rounds = 2 if stimulus in ("THINK", "OBSERVE", "ACT", "burst", "compare") else 1
        immediate = stimulus in ("move", "disable", "remove", "modal", "temporary", "notice_move")
        gate = asyncio.Event()
        discarded = asyncio.Event()

        class Transport(DeviceTransport):
            def pull_after(self, action_id, phase_seq):
                if stimulus == "OBSERVE" and len(entries) == 1:
                    test.flash(h)
                frame = super().pull_after(action_id, phase_seq)
                print_json(save_frame(frame, self.output))
                return frame

        def record(row):
            trace.append(row)
            print_json(row)
            if row["event"] == "planner_result_discarded":
                discarded.set()

        async def planner(epoch, frame):
            md, image = frame
            entries.append(md)
            print_json(dict(plannerInput=md["events"], observation=md["observationId"]))
            n = len(entries)
            if n == 1:
                if act:
                    return "swipe", 120, 950, 120, 450, 900
                if stimulus in ("THINK", "temporary", "compare", "burst", "notice_move"):
                    for _ in range(6 if stimulus == "burst" else 1):
                        await asyncio.to_thread(self.flash, h)
                if stimulus not in ("THINK", "OBSERVE", "burst", "quiet"):
                    change = {"compare": "insert", "notice_move": "move"}.get(stimulus, stimulus)
                    if stimulus == "notice_move":
                        status = await asyncio.to_thread(self.client.status, h)
                        require(not status["phaseCounters"].get("THINK.pushDemand.THINK", 0),
                                "Message alone triggered Push")
                    await asyncio.to_thread(self.stimulate, h, change)
                    if immediate or (change == "insert" and policy.name != "pull-only"
                                     and policy.table["ADDED"] == "immediate"):
                        await asyncio.wait_for(gate.wait(), max(12, h["observationTimeoutMs"]/1000 + 10))
                if stimulus in ("paint", "pass", "insert"):
                    await asyncio.sleep(.35)
            elif not gate.is_set() and md["trigger"] == "PUSH":
                gate.set()
                await asyncio.wait_for(discarded.wait(), max(5, h["observationTimeoutMs"]/1000 + 10))
                require(not any(x["event"] == "action_started" for x in trace),
                        "Late planner dispatched input")
                if stimulus == "temporary":
                    await asyncio.sleep(4)
            return await asyncio.to_thread(lambda: target_center(decode((md, image))))

        runtime = Runtime(Transport(self.client, h, self.out), planner, record, cancel_planner=False)
        result = asyncio.run(runtime.run(first, subscribe=policy.name != "pull-only",
                                         rounds=rounds, timeout=36))
        outcomes = [(row["action"], row) for row in trace if row["event"] == "round_complete"]
        events = self.events(h)
        status = self.ready(h)
        print_json(dict(oracle=events))
        pushes = [x for x in trace if x["event"] == "push_received"]
        actions = [x for x in trace if x["event"] == "action_result"]
        counters = status["phaseCounters"]
        demand = counters.get("THINK.pushDemand.THINK", 0)
        require(not any(".pushDemand.ACT" in k or ".pushDemand.OBSERVE" in k for k in counters),
                "Push outside THINK")
        require(not any(e["kind"] == "wrong_target_ack" for e in events), "Wrong receiver")
        for i, (action, updated) in enumerate(outcomes):
            if act and i == 0:
                require(action["inputEventsConfirmed"] > 2, "Missing swipe")
                continue
            kind = "popup_ack" if stimulus == "modal" else ("alternative_ack" if stimulus in ("disable", "remove") else "tap_ack")
            require(any(e["kind"] == kind and action["dispatchNs"] <= e["guestNs"]
                        <= updated["captureStartNs"] for e in events), "Missing action ACK")
        starts = [x for x in trace if x["event"] == "action_started"]
        by_id = {md["observationId"]: md for md in entries}
        winners = [by_id[x["observationId"]] for x in starts]
        require(len(winners) == rounds, "Wrong submission count")
        messages = [m for md in entries for m in md["events"]]
        print_json(dict(stimulus=stimulus, planners=len(entries), extraPlans=len(entries)-rounds,
                        rounds=rounds, pushes=len(pushes), demands=demand, delivered=len(messages)))
        if stimulus == "insert":
            image = decode(result[1])
            require(any(matches(image.color(x, y), (0, 0, 255))
                        for y in range(0, 240, 8) for x in range(0, 260, 8)),
                    "Added row absent from the next Pull")
        if stimulus in ("THINK", "ACT", "OBSERVE", "burst"):
            require(int(entries[1]["observationId"]) == int(first[0]["observationId"]) + 1,
                    "Extra screenshot before the next round")
        if immediate or policy.table["ADDED"] == "immediate":
            require(pushes and demand and discarded.is_set(), "No replacement plan")
            require(len(entries) == (3 if stimulus == "temporary" else 2), "Repeated replacement")
            require(len(starts) == 1 and starts[0]["observationId"] == entries[-1]["observationId"],
                    "Did not execute latest observation")
        else:
            require(not pushes and demand == 0 and len(entries) == rounds and len(actions) == rounds,
                    "Unexpected observation or inference")
        if stimulus in ("modal", "temporary"):
            path = observation.path(self.out, entries[1])
            require(decode((entries[1], path.read_bytes())).rows != decode(first).rows,
                    "Modal Push repeated the old pixels")
        if stimulus in ("THINK", "ACT", "OBSERVE", "temporary", "compare", "burst", "notice_move"):
            expected = [dict(type="live", text="AD533-" + self.fixture_runs[h["displayId"]])] * (
                2 if stimulus == "burst" else 1)
            show = [e["guestNs"] for e in events if e["kind"] == "message_show"]
            hide = [e["guestNs"] for e in events if e["kind"] == "message_hide"]
            require(show and len(show) == len(hide) and first[0]["encodingEndNs"] < show[0]
                    and show[-1] < hide[-1] < entries[1]["captureStartNs"], "INTERVAL_MISS")
            require(messages == expected and entries[1]["events"] == expected
                    and not result[1][0]["events"], "Missing, replayed or foreign events")
            if stimulus == "notice_move":
                moved = next(e["guestNs"] for e in events if e["kind"] == "change_move")
                require(hide[-1] < moved < entries[1]["captureStartNs"] and demand == 1
                        and len(pushes) == 1 and entries[1]["trigger"] == "PUSH",
                        "Push did not follow movement")
            if act:
                swipe = outcomes[0][0]
                require(swipe["dispatchNs"] <= show[0] < hide[0] <= swipe["dispatchEndNs"],
                        "INTERVAL_MISS")
            # Same-trace screenshot control sees only the two decoded images.
            for pixels in (decode(first), decode((entries[1], observation.path(self.out, entries[1]).read_bytes()))):
                require(not any(matches(pixels.color(x, y), (249, 115, 22))
                                for y in range(0, pixels.height, 8) for x in range(0, pixels.width, 8)),
                        "Live feedback still visible")
            if act or stimulus == "notice_move":
                require(entries[1]["trigger"] == ("PULL" if act else "PUSH"), "Wrong delivery")
                print_json(dict(control="same-trace screenshots", samples=2, feedbackVisible=False,
                                extraPull=1, extraPullNs=result[1][0]["encodingEndNs"]
                                - result[1][0]["captureStartNs"]))
        if stimulus == "temporary":
            opened, closed = [e["guestNs"] for e in events if e["kind"] in ("modal_open", "modal_closed")]
            require(entries[1]["renderRequestedNs"] < closed and len(entries) == 3,
                    "Missing immediate demand or close update")
            print_json(dict(imageNs=entries[1]["encodingEndNs"]-opened,
                            executionNs=outcomes[0][0]["dispatchNs"]-opened,
                            beforeDismissal=outcomes[0][0]["dispatchNs"] < closed))
        if stimulus == "quiet":
            require(not messages, "Foreign display events")


def scenarios(case):
    selective = Policy("selective")
    if case == "R9":
        return [(selective, s) for s in ("ACT", "notice_move", "container", "error", "toast")]
    if case == "R7":
        return [(selective, "insert"), (Policy("selective", ("ADDED=immediate",)), "insert")]
    if case == "R8":
        return [(Policy(name), "compare") for name in ("selective", "pull-only")]
    if case == "R6":
        return [(Policy("selective", capacity=2), "burst")]
    return [(selective, s) for s in {
        "R1": ["enroll"], "R2": ["move", "disable", "remove", "modal"],
        "R3": ["insert", "pass", "paint"], "R4": ["THINK", "ACT", "OBSERVE"],
        "R5": ["temporary"]}[case]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=os.getenv("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    parser.add_argument("--dry-run", action="store_true")
    observation.options(parser)
    args = parser.parse_args()
    if args.dry_run:
        for case in args.cases:
            for config, stimulus in scenarios(case):
                print_json(dict(case=case, stimulus=stimulus, rules=config.wire,
                                options=observation.selected(args)))
        return
    args.out.mkdir(parents=True, exist_ok=False)
    results = []
    identity = None
    for case in args.cases:
        for index, (config, stimulus) in enumerate(scenarios(case)):
            out = args.out / f"{case}-{index+1}-{stimulus}"
            out.mkdir()
            client = Client(args.adb, args.serial, config)
            row = dict(case=case, stimulus=stimulus, config=config.describe(), serial=args.serial)
            with (out / "events.jsonl").open("x") as log, redirect_stdout(log):
                try:
                    image = client.run("shell", "sha256sum", "/system/framework/services.jar",
                                       "/system/framework/framework.jar").decode().strip()
                    require(len(image.splitlines()) == 2, "Missing system identity")
                    identity = identity or image
                    row["image"] = image
                    require(identity == image, "Guest changed")
                    print_json(row)
                    client.run("shell", "am", "force-stop", FIXTURE)
                    checks = Checks(client, out, args)
                    if case == "R1":
                        checks.enroll()
                    elif stimulus in ("container", "error", "toast"):
                        with checks.display() as h:
                            checks.source(h, stimulus)
                    elif case == "R6":
                        with checks.display() as h, checks.display() as other:
                            neighbor = checks.launch(other, component=COMPONENTS[1], slot=1,
                                                     extra=("--ez", "facts", "true"))
                            require(not neighbor[0]["events"], "Unexpected neighbor events")
                            checks.exercise(h, stimulus)
                            fresh = checks.pull(other)
                            require(not fresh[0]["events"], "Cross-display traffic")
                            checks.exercise(other, "quiet", slot=1, initial=fresh)
                    else:
                        with checks.display() as h:
                            checks.exercise(h, stimulus)
                        checks.release_check(h)
                    row["status"] = "PASS"
                except Exception as exc:
                    row.update(status="MISS" if str(exc) == "INTERVAL_MISS" else "FAIL", error=f"{type(exc).__name__}: {exc}")
            results.append(row)
            print_json(row)
            (args.out / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    return int(any(row["status"] != "PASS" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
