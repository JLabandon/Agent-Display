#!/usr/bin/env python3
"""R1–R8 on a protocol 5 guest. The oracle is never a planner input."""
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
from agentdisplay import save_frame
from fixture_pixels import matches

CASES = tuple(f"R{i}" for i in range(1, 9))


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
                require(state_code(decode(first[1])) >> 11 == 1, "Wrong fixture")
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

    def flash(self, handle, retain=True):
        old = self.client.status(handle)
        self.stimulate(handle, "notice")
        field = "messageWatermark" if retain else "factSequence"
        wait_until(lambda: self.client.status(handle)[field] > old[field],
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
        immediate = stimulus in ("move", "disable", "remove", "modal", "temporary")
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
            print_json(dict(plannerInput=md["messages"], observation=md["observationId"],
                            missed=md["missedHistory"]))
            n = len(entries)
            if n == 1:
                if act:
                    return "swipe", 120, 950, 120, 450, 900
                if stimulus in ("THINK", "temporary", "compare", "burst"):
                    for _ in range(6 if stimulus == "burst" else 1):
                        await asyncio.to_thread(self.flash, h, policy.name == "selective")
                if stimulus not in ("THINK", "OBSERVE", "burst", "quiet"):
                    change = "insert" if stimulus == "compare" else stimulus
                    await asyncio.to_thread(self.stimulate, h, change)
                    if immediate or (change == "insert" and policy.name != "pull-only"
                                     and (policy.name == "legacy" or policy.table["ADDED"] == "immediate")):
                        await asyncio.wait_for(gate.wait(), 12)
                if stimulus in ("paint", "pass", "insert"):
                    await asyncio.sleep(.35)
            elif not gate.is_set() and md["trigger"] == "PUSH":
                gate.set()
                await asyncio.wait_for(discarded.wait(), 5)
                if immediate:
                    old = first[0]["observationId"]
                    seq = md["phaseSeq"]
                    result = await asyncio.to_thread(self.client.act, h, *target_center(decode(first[1])),
                                                     old, phase_seq=seq)
                    print_json(dict(lateGate=result))
                    require(result["dispatchStatus"] == "STALE_OBSERVATION", "Old plan was admissible")
                if stimulus == "temporary":
                    await asyncio.sleep(4)
            return await asyncio.to_thread(lambda: target_center(decode(image)))

        runtime = Runtime(Transport(self.client, h, self.out), planner, record, cancel_planner=False)
        result = asyncio.run(runtime.run(first, subscribe=policy.name != "pull-only",
                                         rounds=rounds, timeout=36))
        outcomes = result if rounds > 1 else [result]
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
            kind = "popup_ack" if stimulus == "modal" else "tap_ack"
            require(any(e["kind"] == kind and action["dispatchNs"] <= e["guestNs"]
                        <= updated[0]["captureStartNs"] for e in events), "Missing action ACK")
        messages = [m for md in entries for m in md["messages"] if m["kind"] == "MESSAGE"]
        print_json(dict(stimulus=stimulus, planners=len(entries), extraPlans=len(entries)-rounds,
                        rounds=rounds, pushes=len(pushes), demands=demand, delivered=len(messages),
                        stale=sum(x["action"]["knownStale"] for x in actions)))
        if stimulus == "insert" and policy.table["ADDED"] == "defer":
            require(any(m["kind"] == "ADDED" and m["phase"] == "THINK"
                        for m in outcomes[0][1][0]["history"]), "Missing deferred entry")
        if stimulus in ("THINK", "ACT", "OBSERVE", "burst"):
            require(entries[1]["captureSequence"] == first[0]["captureSequence"] + 1,
                    "Extra screenshot before the next round")
        if immediate or policy.table["ADDED"] == "immediate":
            require(pushes and demand and discarded.is_set(), "No replacement plan")
            require(len(entries) == (3 if stimulus == "temporary" else 2), "Repeated replacement")
            expected_kind = {"move": "MOVED", "disable": "LOST", "remove": "LOST",
                             "modal": "BLOCKED", "temporary": "BLOCKED", "insert": "ADDED"}[stimulus]
            require(any(expected_kind in value for value in entries[1]["changedKinds"]),
                    "Unexpected trigger type")
            require(outcomes[0][0]["sourceObservationId"] == entries[-1]["observationId"],
                    "Did not execute latest observation")
        elif stimulus == "compare" and policy.name != "selective":
            require(not messages and len(entries) == 3, "Baseline comparison failed")
            require(bool(pushes) == (policy.name == "legacy"), "Baseline Push mismatch")
            if policy.name == "pull-only":
                require(any(x["action"]["knownStale"] for x in actions), "Gate missed stale input")
        else:
            require(not pushes and demand == 0 and len(entries) == rounds and len(actions) == rounds,
                    "Unexpected observation or inference")
            require(outcomes[0][0]["sourceObservationId"] == first[0]["observationId"], "Old tap lost")
        if stimulus in ("THINK", "ACT", "OBSERVE", "temporary", "compare", "burst") and policy.name == "selective":
            expected = 2 if stimulus == "burst" else 1
            require(len(messages) == expected and all(m["text"] == f"notice-{slot}" and
                    m["phase"] == (stimulus if stimulus in ("ACT", "OBSERVE") else "THINK")
                    for m in messages), "Missing, repeated, misphased or foreign history")
            require(all(m in entries[1]["messages"] for m in messages), "Wrong delivery round")
            if stimulus == "burst":
                require(entries[1]["missedHistory"] == 4, "Incorrect overflow count")
            show = [e["guestNs"] for e in events if e["kind"] == "message_show"]
            hide = [e["guestNs"] for e in events if e["kind"] == "message_hide"]
            require(show and len(show) == len(hide) and show[-1] < hide[-1] < entries[1]["captureStartNs"],
                    "Message visibility interval invalid")
            if act:
                swipe = outcomes[0][0]
                require(swipe["dispatchNs"] <= show[0] < hide[0] <= swipe["dispatchEndNs"],
                        "Message outside swipe")
            pixels = decode((self.out / (entries[1]["observationId"] + ".png")).read_bytes())
            require(not any(matches(pixels.color(x, y), (249, 115, 22))
                            for y in range(0, pixels.height, 8) for x in range(0, pixels.width, 8)),
                    "Live feedback still visible")
        if stimulus == "temporary":
            opened, closed = [e["guestNs"] for e in events if e["kind"] in ("modal_open", "modal_closed")]
            require(entries[1]["renderRequestedNs"] < closed and len(entries) == 3,
                    "Missing immediate demand or close update")
            print_json(dict(imageNs=entries[1]["encodingEndNs"]-opened,
                            executionNs=outcomes[0][0]["dispatchNs"]-opened,
                            beforeDismissal=outcomes[0][0]["dispatchNs"] < closed))
        if stimulus == "quiet":
            require(not messages, "Foreign display history")


def scenarios(case):
    selective = Policy("selective")
    if case == "R7":
        return [(selective, "insert"), (Policy("selective", ("ADDED=immediate",)), "insert")]
    if case == "R8":
        return [(Policy(name), "compare") for name in ("legacy", "selective", "pull-only")]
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
    args = parser.parse_args()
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
                    elif case == "R6":
                        with checks.display() as h, checks.display() as other:
                            neighbor = checks.launch(other, component=COMPONENTS[1], slot=1,
                                                     extra=("--ez", "facts", "true"))
                            base = neighbor[0]["messageWatermark"]
                            checks.exercise(h, stimulus)
                            fresh = checks.pull(other)
                            require(fresh[0]["messageWatermark"] == base, "Cross-display traffic")
                            checks.exercise(other, "quiet", slot=1, initial=fresh)
                    else:
                        with checks.display() as h:
                            checks.exercise(h, stimulus)
                        checks.release_check(h)
                    row["status"] = "PASS"
                except Exception as exc:
                    row.update(status="FAIL", error=f"{type(exc).__name__}: {exc}")
            results.append(row)
            print_json(row)
            (args.out / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    return int(any(row["status"] != "PASS" for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
