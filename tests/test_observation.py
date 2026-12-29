"""Protocol 7 tests. Pillow generates host examples only."""
import argparse
import asyncio
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from test_runtime import Client, png_fixture, read_frame, wire
from agentdisplay import read_async_frame, save_frame
from fixture_pixels import decode, state_code, target_center, TARGET, ORACLE
import observation

try:
    from PIL import Image, features
except ImportError:
    Image = None


def header(**values):
    return dict({"protocol": 7, "displayId": 3, "generation": "a", "observationId": "1",
                 "width": 1, "height": 1, "trigger": "PUSH", "captureStatus": "CAPTURED",
                 "encoding": "rgba8888", "observationTimeoutMs": 10000}, **values)


async def receive(packet):
    stream = asyncio.StreamReader()
    stream.feed_data(packet)
    stream.feed_eof()
    return await read_async_frame(stream)


class Configuration(unittest.TestCase):
    def test_invalid_before_adb(self):
        c = Client("adb", "serial")
        with patch.object(c, "run") as run:
            for v in (True, False, None, -1, 0, 1.0, "10000", 2147483648):
                with self.assertRaises(ValueError):
                    c.create(observation_timeout_ms=v)
            for v in (None, "webp", "PNG", [], 1):
                with self.assertRaises(ValueError):
                    c.create(encoding=v)
            with self.assertRaises(ValueError):
                c.create(mode="committed", control_hz=0)
            with self.assertRaises(TypeError):
                c.pull({}, 5000)
            with self.assertRaises(TypeError):
                c.pull({}, timeout_ms=5000)
            run.assert_not_called()

    def test_cli_and_wire(self):
        parser = argparse.ArgumentParser()
        observation.options(parser)
        c = Client("adb", "serial")
        for hz in (None, 0):
            for opts in ([], ["--encoding", "rgba8888"], ["--observation-timeout-ms", "10000"],
                         ["--observation-timeout-ms", "10000", "--encoding", "webp_lossless"]):
                args = parser.parse_args(opts)
                reply = dict(protocol=7, encoding=args.encoding, rules=c.policy.wire,
                             capacity=c.policy.capacity, observationTimeoutMs=args.observation_timeout_ms)
                mode = "committed" if hz is None else None
                with patch.object(c, "run", side_effect=[b"protocol=7", json.dumps(reply)]) as run:
                    c.create(control_hz=hz, suspend=hz is None, mode=mode, **observation.selected(args))
                    argv = list(run.call_args.args)
                    self.assertEqual(argv[4], "create" if hz is None else "control")
                    self.assertEqual(argv[argv.index(c.policy.wire)+2:], ([mode] if mode else []) + opts)

    def test_host_deadline_and_stdin(self):
        c = Client("adb", "serial")
        for ms, seconds in ((5000, 15), (10000, 20), (30000, 40)):
            h = header(adbSerial="serial", generation="0"*32, ownerToken="1"*32,
                       observationTimeoutMs=ms, phaseSeq=1)
            with patch.object(c, "run", return_value=b"") as run:
                with self.assertRaises(ValueError):
                    c.pull(h)
                self.assertEqual(run.call_args.kwargs["timeout"], seconds)
                self.assertEqual(run.call_args.kwargs["stdin"], c.auth(h))
                self.assertEqual(run.call_args.args[7:], ("1",))
                c.command("status", h)
                self.assertEqual(run.call_args.kwargs["timeout"], 15)

    def test_status_mismatch(self):
        c = Client("adb", "serial")
        with patch.object(c, "command", return_value=json.dumps(header(encoding="png"))):
            with self.assertRaises(ValueError):
                c.status(header())

    def test_device_matrix_argv(self):
        from contextlib import redirect_stderr
        from draw_sync import parse_args
        from observation_matrix import commands
        matrix = list(commands(argparse.Namespace(adb="adb", serial="test", out=Path("out"))))
        parsed = [parse_args(command[2:]) for command in matrix]
        self.assertEqual({(o.case, o.encoding) for o in parsed if o.display == "AD"},
                         {(case, enc) for case in ("tap", "move") for enc in observation.EXT})
        self.assertEqual(parsed[-1].display, "VD")
        for suffix in (["--encoding", "png"], ["--observation-timeout-ms", "1"],
                       ["--unknown"], ["--encoding"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(matrix[0][2:] + suffix)

    def test_guest_contract(self):
        source = (Path(__file__).parents[1]/"patches/frameworks-base.patch").read_text()
        for token in ("PROTOCOL = 7", "pull GEN REQ PHASE [AFTER]", "postAtTime(timeout, reply.deadlineUptimeMs)",
                      "WRITE_TIMEOUT_MS = 5000", 'deadline.left("deliver")', 'deadline.left("sfWait")',
                      'deadline.left("queue")', 'deadline.left("window")', 'deadline.left("encoded")',
                      "Bitmap.CompressFormat.WEBP_LOSSLESS", "webp ? 50 : 100"):
            self.assertIn(token, source)
        self.assertNotIn("postDelayed(timeout, 1100)", source)


class Images(unittest.IsolatedAsyncioTestCase):
    async def test_sessions(self):
        a = header()
        b = header(generation="b", displayId=4, observationTimeoutMs=5000, encoding="png")
        for h in (a, b, a):
            data = b"RGBA" if h is a else png_fixture(1, 1)
            md, _ = await receive(wire(h, data))
            Client.check_target(md, h)
            with self.assertRaises(ValueError):
                Client.check_target(md, b if h is a else a)
            with self.assertRaises(ValueError):
                Client.check_target(md, dict(h, observationTimeoutMs=1))

    async def test_controls_and_errors(self):
        for kind in ("READY", "THINK_READY"):
            self.assertEqual((await receive(wire(dict(type=kind))))[1], b"")
        for packet in (wire(header()), wire(header(), b"abc"),
                       wire(header(encoding="png"), png_fixture(1, 1)[:-1]), wire(header(), b"abcde"),
                       wire(header(width=4194305), b"abcd"), wire(header(encoding="other"), b"abcd"),
                       wire(header(encoding="webp_lossless"), b"RIFF"), wire(header(encoding="png"), b"abcd"),
                       wire(header(captureStatus="FAILED"), b"abcd"), wire(header(), b"abcd")[:-1],
                       struct.pack(">II", 12, observation.MAX_IMAGE+1)):
            with self.assertRaises((ValueError, EOFError)):
                read_frame(io.BytesIO(packet))
            with self.assertRaises((ValueError, EOFError)):
                await receive(packet)

    async def test_raw(self):
        raw = bytes((255, 0, 1, 0, 8, 2, 190, 128))
        px = decode(await receive(wire(header(height=2), raw)))
        self.assertEqual(px.rows, (raw[:4], raw[4:]))
        self.assertNotEqual(px.color(0, 0), (1, 0, 255))

    @unittest.skipUnless(Image and features.check("webp"), "Requires Pillow with WebP")
    async def test_all_encodings(self):
        for w, h in ((205, 65), (720, 1280)):
            im = Image.new("RGBA", (w, h), (0, 0, 0, 255))
            im.putpixel((0, 0), (190, 4, 9, 128))
            im.putpixel((1, 0), (0, 0, 0, 0))
            im.paste(ORACLE+(255,), (2, 4, 14, 8))
            im.putpixel((19, 4), (255,)*4)
            im.putpixel((32, 32), TARGET+(255,))
            raw = im.tobytes()
            if w == 720:
                self.assertEqual(len(raw), 3686400)
            for encoding, suffix in observation.EXT.items():
                data = raw
                if encoding != "rgba8888":
                    out = io.BytesIO()
                    im.save(out, "PNG" if encoding == "png" else "WEBP", lossless=True, exact=True)
                    data = out.getvalue()
                md = header(width=w, height=h, encoding=encoding)
                packet = wire(md, data)
                for frame in (read_frame(io.BytesIO(packet)), await receive(packet)):
                    self.assertLessEqual(frame[0]["hostReceivedNs"], frame[0]["hostParsedNs"])
                    px = decode(frame)
                    self.assertEqual(state_code(px), 1)
                    self.assertEqual(target_center(px), (32, 32))
                    self.assertEqual(b"".join(px.rows), raw)
                    with tempfile.TemporaryDirectory() as d:
                        saved = Path(save_frame(frame, Path(d))["imagePath"])
                        self.assertEqual(saved.suffix, suffix)
                        self.assertEqual(saved.read_bytes(), data)
                if encoding == "webp_lossless":
                    ext = b"VP8X" + struct.pack("<II", 10, 16) + (w-1).to_bytes(3, "little") + (h-1).to_bytes(3, "little")
                    extended = b"RIFF" + struct.pack("<I", len(data)+10) + b"WEBP" + ext + data[12:]
                    self.assertEqual(observation.webp_size(extended), (w, h))
                    for bad in (data[:-1], data.replace(b"VP8L", b"VP8 ", 1),
                                extended[:24]+b"\0\0\0"+extended[27:]):
                        with self.assertRaises(ValueError):
                            observation.webp_size(bad)
                    with self.assertRaises(ValueError):
                        observation.check_image(dict(md, width=w+1), data)
