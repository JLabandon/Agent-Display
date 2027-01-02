#!/usr/bin/env python3
"""Local ADB client for the AgentDisplay V1 research image."""
import argparse
import asyncio
import contextlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
import uuid

import policy

import observation
from observation import PNG, MAX_IMAGE

PROTOCOL = 8
MAX_META = 64 * 1024
COMPONENT = re.compile(r"[A-Za-z0-9_.]+/[A-Za-z0-9_.$]+\Z")
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


def read_exact(stream, size):
    result = bytearray()
    while len(result) < size:
        chunk = stream.read(size - len(result))
        if not chunk:
            raise EOFError("Incomplete AgentDisplay response")
        result.extend(chunk)
    return bytes(result)


def read_frame(stream):
    first = stream.read(1)
    if not first:
        return None
    metadata_size, image_size = struct.unpack(">II", first + read_exact(stream, 7))
    if not 0 < metadata_size <= MAX_META or image_size > MAX_IMAGE:
        raise ValueError("Invalid AgentDisplay frame size")
    return decode_frame(read_exact(stream, metadata_size), read_exact(stream, image_size))


def decode_frame(metadata_bytes, image):
    received = time.monotonic_ns()
    metadata = json.loads(metadata_bytes)
    if not isinstance(metadata, dict) or metadata.get("protocol") != PROTOCOL:
        raise ValueError("Unsupported AgentDisplay protocol")
    if image:
        if metadata.get("type") in ("READY", "THINK_READY"):
            raise ValueError("Unexpected image on control packet")
        if metadata.get("captureStatus") != "CAPTURED":
            raise ValueError("Missing successful capture status")
        events = metadata.get("events")
        if "factSequence" not in metadata or not isinstance(events, list) or len(events) > 32:
            raise ValueError("Invalid protocol 8 events")
        for item in events:
            if (not isinstance(item, dict) or item.keys() != {"type", "text"}
                    or item["type"] not in ("live", "error", "toast")
                    or not isinstance(item["text"], str)
                    or not 0 < len(item["text"].encode("utf-16-le")) <= 192):
                raise ValueError("Invalid protocol 8 event")
        observation.check_image(metadata, image)
    elif metadata.get("captureStatus") == "CAPTURED" or (
            metadata.get("trigger") in ("PULL", "PUSH") and not metadata.get("captureStatus")):
        raise ValueError("Missing observation payload")
    metadata["hostReceivedNs"] = received
    metadata["hostParsedNs"] = time.monotonic_ns()
    return metadata, image


async def read_async_frame(stream):
    first = await stream.read(1)
    if not first:
        return None
    metadata_size, image_size = struct.unpack(">II", first + await stream.readexactly(7))
    if not 0 < metadata_size <= MAX_META or image_size > MAX_IMAGE:
        raise ValueError("Invalid AgentDisplay frame size")
    return decode_frame(await stream.readexactly(metadata_size), await stream.readexactly(image_size))


class InputCommandError(RuntimeError):
    def __init__(self, action_id, detail):
        super().__init__(detail)
        self.action_id = action_id


class Client:
    def __init__(self, adb, serial, config=None):
        self.policy = config or policy.Policy()
        self.adb = [adb, "-s", serial]
        self.serial = serial

    def run(self, *args, timeout=15, stdin=None):
        import shlex
        # ADB joins remote argv via a shell. Quote each remote argument, including app names.
        if args[0] == "shell":
            args = ("shell", "-T", shlex.join(args[1:]))
        result = subprocess.run(self.adb + list(args), capture_output=True, input=stdin,
                                timeout=timeout, check=False)
        if result.returncode:
            message = result.stderr.decode(errors="replace").strip()
            raise RuntimeError(message or "ADB command failed")
        return result.stdout

    def create(self, width=720, height=1280, density=320, suspend=True, control_hz=None,
               *, observation_timeout_ms=5000, encoding="png", mode=None):
        observation.validate(observation_timeout_ms, encoding)
        if mode is not None and (not suspend or control_hz is not None
                                 or mode not in ("committed", "produced")):
            raise ValueError("Draw mode requires suspended AD")
        arguments = ["cmd", "display", "agentdisplay",
                     "create" if control_hz is None else "control",
                     str(width), str(height), str(density), str(int(suspend))]
        if control_hz is not None:
            arguments.append(str(control_hz))
        help_text = self.run("shell", "cmd", "display", "agentdisplay", "help")
        if f"protocol={PROTOCOL}".encode() not in help_text.split():
            raise RuntimeError("AgentDisplay protocol 8 required, check the guest image")
        arguments.extend((self.policy.wire, str(self.policy.capacity)))
        if mode:
            arguments.append(mode)
        if observation_timeout_ms != 5000:
            arguments.extend(("--observation-timeout-ms", str(observation_timeout_ms)))
        if encoding != "png":
            arguments.extend(("--encoding", encoding))
        handle = json.loads(self.run("shell", *arguments))
        if (handle.get("protocol") != PROTOCOL or handle.get("rules") != self.policy.wire
                or handle.get("encoding") != encoding
                or type(handle.get("observationTimeoutMs")) is not int
                or handle.get("observationTimeoutMs") != observation_timeout_ms
                or handle.get("capacity") != self.policy.capacity):
            # Release the newly allocated display even if the patched guest uses an older protocol.
            handle["adbSerial"] = self.serial
            self.release(handle)
            raise RuntimeError("AgentDisplay protocol 8 policy mismatch")
        handle["adbSerial"] = self.serial
        handle["config"] = self.policy.describe()
        return handle

    def arguments(self, operation, handle, *args):
        if handle["adbSerial"] != self.serial:
            raise ValueError("Handle belongs to a different ADB serial")
        generation = str(uuid.UUID(handle["generation"]))
        return ["cmd", "display", "agentdisplay", operation, generation, *map(str, args)]

    @staticmethod
    def auth(handle):
        return (str(uuid.UUID(handle["ownerToken"])) + "\n").encode("ascii")

    def command(self, operation, handle, *args):
        timeout = 15
        if operation == "pull":
            if handle.get("protocol") != PROTOCOL:
                raise ValueError("AgentDisplay protocol 8 handle required")
            timeout = max(timeout, handle["observationTimeoutMs"] / 1000 + 10)
        return self.run("shell", *self.arguments(operation, handle, *args),
                        stdin=self.auth(handle), timeout=timeout)

    def control_surface(self, handle, attached):
        return json.loads(self.command("control-surface", handle, int(attached)))

    def status(self, handle):
        data = json.loads(self.command("status", handle))
        self.check_target(data, handle, settings=True)
        return data

    def release(self, handle):
        return json.loads(self.command("release", handle))

    def launch(self, handle, component, extras=()):
        if not COMPONENT.fullmatch(component):
            raise ValueError("Expected package/.Activity")
        state = self.status(handle)
        result = self.run("shell", "am", "start", "-W", "--user", str(state["userId"]),
                          "--display", str(state["displayId"]), "-n", component, *extras,
                          timeout=25).decode(errors="replace")
        if "Status: ok" not in result or "Error:" in result:
            raise RuntimeError(result.strip() or "Activity did not start")
        return {"displayId": state["displayId"], "component": component, "activityManager": result}

    @staticmethod
    def check_target(metadata, handle, *, settings=False):
        if metadata.get("generation") != handle["generation"] or (
                "displayId" in metadata and metadata["displayId"] != handle["displayId"]):
            raise ValueError("Cross-display or obsolete response")

        if settings or metadata.get("captureStatus") == "CAPTURED" or metadata.get("type") in ("READY", "THINK_READY"):
            observation.validate(metadata.get("observationTimeoutMs"), metadata.get("encoding"))
            if (metadata.get("protocol") != PROTOCOL or handle.get("protocol") != PROTOCOL
                    or metadata.get("displayId") != handle["displayId"]
                    or any(metadata[k] != handle[k] for k in ("observationTimeoutMs", "encoding"))):
                raise ValueError("Protocol 8 session settings mismatch")

    def phase_command(self, handle, name, *arguments):
        metadata = json.loads(self.command(name, handle, *arguments))
        self.check_target(metadata, handle)
        handle["phaseSeq"] = metadata["phaseSeq"]
        return metadata

    def think(self, handle, observation, *, push):
        self.check_target(observation, handle)
        if push and not handle.get("config", {}).get("pushAllowed", True):
            raise ValueError("Pull-only session cannot subscribe to Push")
        return self.phase_command(handle, "think", observation["phaseSeq"], observation["observationId"],
                                  int(push))

    def observe(self, handle, phase_seq):
        return self.phase_command(handle, "observe", phase_seq)

    def stop(self, handle):
        return self.phase_command(handle, "stop")

    def pull(self, handle, *, after=None, phase_seq=None):
        import io
        if phase_seq is None:
            phase_seq = handle["phaseSeq"]
        args = [uuid.uuid4().hex, phase_seq]
        if after:
            args.append(after)
        sent = time.monotonic_ns()
        try:
            stream = io.BytesIO(self.command("pull", handle, *args))
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("Pull stage=adb limit=host") from exc
        frame = read_frame(stream)
        if frame is None or not frame[1] or stream.read(1):
            raise ValueError("Expected one Pull observation")
        self.check_target(frame[0], handle)
        frame[0]["hostCommandNs"] = sent
        if (frame[0].get("afterActionId") != after or frame[0].get("requestId") != args[0] or frame[0].get("trigger") != "PULL"
                or frame[0].get("phaseSeq") != phase_seq or frame[0].get("phase") != "OBSERVE"):
            raise ValueError("Pull request correlation failed")
        return frame

    def act(self, handle, x, y, *, phase_seq):
        return self.send_input(handle, "tap", x, y, phase_seq=phase_seq)

    def send_input(self, handle, kind, *payload, phase_seq):
        action = uuid.uuid4().hex
        try:
            result = json.loads(self.command("act", handle, phase_seq, action, kind, *payload))
            self.check_target(result, handle)
            if result["actionId"] != action:
                raise ValueError("Action correlation failed")
            handle["phaseSeq"] = result["phaseSeq"]
            return result
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
            raise InputCommandError(action, str(error)) from error

    def subscribe(self, handle, seconds):
        import shlex
        remote = shlex.join(self.arguments("subscribe", handle, seconds))
        sent = time.monotonic_ns()
        with tempfile.TemporaryFile() as stderr, subprocess.Popen(
                self.adb + ["shell", "-T", remote], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=stderr) as proc:
            try:
                proc.stdin.write(self.auth(handle))
                proc.stdin.close()
                while (frame := read_frame(proc.stdout)) is not None:
                    self.check_target(frame[0], handle)
                    frame[0]["hostSubscribeNs"] = sent
                    yield frame
                if proc.wait(timeout=5):
                    stderr.seek(0)
                    detail = stderr.read(MAX_META).decode(errors="replace").strip()
                    raise RuntimeError(f"AgentDisplay subscription ended with an error: {detail}")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()

    async def watch(self, handle, seconds):
        import shlex
        remote = shlex.join(self.arguments("subscribe", handle, seconds))
        sent = time.monotonic_ns()
        with tempfile.TemporaryFile() as stderr:
            proc = await asyncio.create_subprocess_exec(
                *self.adb, "shell", "-T", remote, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=stderr)
            async with self._subscription_process(proc):
                proc.stdin.write(self.auth(handle))
                await proc.stdin.drain()
                proc.stdin.close()
                while (frame := await read_async_frame(proc.stdout)) is not None:
                    self.check_target(frame[0], handle)
                    frame[0]["hostSubscribeNs"] = sent
                    yield frame
                if await asyncio.wait_for(proc.wait(), 5):
                    stderr.seek(0)
                    detail = stderr.read(MAX_META).decode(errors="replace").strip()
                    raise RuntimeError(f"AgentDisplay subscription ended with an error: {detail}")

    @staticmethod
    @contextlib.asynccontextmanager
    async def _subscription_process(proc):
        try:
            yield
        finally:
            if proc.returncode is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), 3)
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()


def print_json(data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def save_frame(frame, directory):
    metadata, payload = frame
    if payload:
        directory.mkdir(parents=True, exist_ok=True)
        identifier = metadata["observationId"]
        if not IDENTIFIER.fullmatch(identifier) or not IDENTIFIER.fullmatch(metadata["generation"]):
            raise ValueError("Invalid observation ID")
        started = time.monotonic_ns()
        path = observation.path(directory, metadata)
        with path.open("xb") as file:
            file.write(payload)
        metadata = {**metadata, "imagePath": str(path), "hostSaveStartNs": started,
                    "hostSaveEndNs": time.monotonic_ns()}
    if "events" in metadata:
        metadata = {**metadata, "events": [
            {**{k: v for k, v in item.items() if k != "text"}, "length": len(item["text"])}
            for item in metadata["events"]]}
    return metadata


def write_handle(path, handle):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(handle, file)
        file.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=os.environ.get("ADB", "adb"))
    parser.add_argument("--serial", required=True)
    parser.add_argument("--handle", type=Path, required=True)
    policy.options(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--width", type=int, default=720)
    create.add_argument("--height", type=int, default=1280)
    create.add_argument("--density", type=int, default=320)
    create.add_argument("--always-draw", action="store_true")
    create.add_argument("--control-hz", type=int, help="Create a regular VD with the same observer")
    commands.add_parser("status")
    commands.add_parser("release")
    commands.add_parser("stop")
    observe = commands.add_parser("observe")
    observe.add_argument("--phase-seq", required=True, type=int)
    think = commands.add_parser("think")
    think.add_argument("--observation", required=True, type=Path,
                       help="Observation JSON with observationId, phaseSeq")
    think.add_argument("--push", action="store_true")
    launch = commands.add_parser("launch")
    launch.add_argument("component")
    pull = commands.add_parser("pull")
    pull.add_argument("--phase-seq", required=True, type=int)
    pull.add_argument("--output", type=Path, required=True)
    pull.add_argument("--after")
    observation.options(create)
    act = commands.add_parser("act")
    act.add_argument("x", type=float)
    act.add_argument("y", type=float)
    act.add_argument("--phase-seq", required=True, type=int)
    swipe = commands.add_parser("swipe")
    for coordinate in ("x", "y", "end_x", "end_y"):
        swipe.add_argument(coordinate, type=float)
    swipe.add_argument("--duration-ms", type=int, default=300)
    swipe.add_argument("--phase-seq", required=True, type=int)
    entry = commands.add_parser("text")
    entry.add_argument("value")
    entry.add_argument("--phase-seq", required=True, type=int)
    subscribe = commands.add_parser("subscribe")
    subscribe.add_argument("--seconds", type=int, default=30)
    subscribe.add_argument("--output", type=Path, required=True)
    opts = parser.parse_args()

    client = Client(opts.adb, opts.serial, policy.selected(opts))
    if opts.command == "create":
        handle = client.create(opts.width, opts.height, opts.density,
                               suspend=not opts.always_draw,
                               control_hz=opts.control_hz, **observation.selected(opts))
        try:
            write_handle(opts.handle, handle)
        except Exception:
            client.release(handle)
            raise
        print_json({key: value for key, value in handle.items() if key != "ownerToken"})
        return

    handle = json.loads(opts.handle.read_text())
    match opts.command:
        case "status":
            print_json(client.status(handle))
        case "release":
            print_json(client.release(handle))
            opts.handle.unlink()
        case "launch":
            print_json(client.launch(handle, opts.component))
        case "pull":
            print_json(save_frame(client.pull(handle, after=opts.after, phase_seq=opts.phase_seq), opts.output))
        case "think":
            print_json(client.think(handle, json.loads(opts.observation.read_text()), push=opts.push))
        case "observe":
            print_json(client.observe(handle, opts.phase_seq))
        case "stop":
            print_json(client.stop(handle))
        case "act" | "swipe" | "text":
            if opts.command == "act":
                result = client.act(handle, opts.x, opts.y, phase_seq=opts.phase_seq)
            elif opts.command == "swipe":
                result = client.send_input(handle, "swipe",
                                           opts.x, opts.y, opts.end_x, opts.end_y, opts.duration_ms,
                                           phase_seq=opts.phase_seq)
            else:
                result = client.send_input(handle, "text", opts.value, phase_seq=opts.phase_seq)
            print_json(result)
            if result["dispatchStatus"] != "INPUT_FINISHED":
                raise SystemExit(2)
        case "subscribe":
            for frame in client.subscribe(handle, opts.seconds):
                print_json(save_frame(frame, opts.output))


if __name__ == "__main__":
    try:
        main()
    except (EOFError, OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
