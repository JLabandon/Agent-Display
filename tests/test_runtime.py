"""Transport regressions that run without an AOSP image."""
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from agentdisplay import Client, InputCommandError, PNG, PROTOCOL, read_frame, write_handle


def png_fixture(width, height):
    import zlib

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    return (PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes((width*3+1)*height))) + chunk(b"IEND", b""))


def wire(metadata, image=b""):
    body = json.dumps({"protocol": PROTOCOL, "encoding": "png", "observationTimeoutMs": 5000,
                       "events": [], "factSequence": 0, **metadata}).encode()
    return struct.pack(">II", len(body), len(image)) + body + image


class Transport(unittest.TestCase):
    def test_separate_ready_delivery_and_failure(self):
        image = png_fixture(720, 1280)
        stream = io.BytesIO(wire({"type": "READY"}) + wire({
            "trigger": "PUSH", "width": 720, "height": 1280, "observationId": "1", "captureStatus": "CAPTURED"
        }, image) + wire({"captureStatus": "FAILED"}))
        self.assertEqual(read_frame(stream)[0]["type"], "READY")
        self.assertEqual(read_frame(stream)[1], image)
        self.assertEqual(read_frame(stream)[0]["captureStatus"], "FAILED")
        self.assertIsNone(read_frame(stream))

    def test_truncated_and_oversized_frame(self):
        with self.assertRaises(EOFError):
            read_frame(io.BytesIO(wire({"type": "READY"})[:-1]))
        with self.assertRaises(ValueError):
            read_frame(io.BytesIO(struct.pack(">II", 2**20, 0)))

    def test_events(self):
        image = png_fixture(32, 32)
        def read(events):
            return read_frame(io.BytesIO(wire(dict(width=32, height=32, events=events,
                                                    captureStatus="CAPTURED"), image)))[0]["events"]
        good = [dict(type=t, text="😀"*48) for t in ("live", "error", "toast")]
        self.assertEqual(read(good), good)
        for bad in (None, {}, [None], good*11, [dict(type="live", text="", extra=1)],
                    [dict(type="live", text="😀"*49)], [dict(type="input", text="x")],
                    [dict(type="live", text="")], [dict(type="error", text=1)]):
            with self.assertRaises(ValueError):
                read(bad)

    def test_reject_earlier_frame_protocols(self):
        for protocol in (1, 2, 3, 4, 5, 6, 7):
            with self.subTest(protocol=protocol):
                with self.assertRaisesRegex(ValueError, "Unsupported AgentDisplay protocol"):
                    read_frame(io.BytesIO(wire({"protocol": protocol, "type": "READY"})))

    def test_reject_wrong_dimensions(self):
        image = png_fixture(1, 1)
        with self.assertRaises(ValueError):
            read_frame(io.BytesIO(wire({"width": 720, "height": 1280, "captureStatus": "CAPTURED"}, image)))

    def test_unknown_input_transport_error_keeps_request_id(self):
        class Broken(Client):
            def command(self, operation, handle, phase_seq, action_id, *arguments):
                self.submitted = action_id
                raise OSError("transport reset")

        client = Broken("adb", "device")
        with self.assertRaisesRegex(InputCommandError, "transport reset") as caught:
            client.act({}, 1, 2, phase_seq=2)
        self.assertEqual(caught.exception.action_id, client.submitted)

    def test_reject_wrong_display_generation_and_serial(self):
        handle = {"displayId": 1, "generation": "A", "adbSerial": "first"}
        for bad in ({"displayId": 2, "generation": "A"}, {"displayId": 1, "generation": "B"}):
            with self.assertRaises(ValueError):
                Client.check_target(bad, handle)
        with self.assertRaises(ValueError):
            Client("adb", "second").arguments("pull", handle)

    def test_owner_token_is_sent_outside_argv(self):
        handle = {"displayId": 1, "generation": "32198eae-1e9d-4d10-8b69-ac6f8ebc18ca",
                  "ownerToken": "6fb26978-8a65-44ef-a393-b75a78976993", "adbSerial": "device"}
        client = Client("adb", "device")
        self.assertNotIn(handle["ownerToken"], client.arguments("status", handle))
        self.assertEqual(client.auth(handle), (handle["ownerToken"] + "\n").encode())

    def test_handle_mode_and_exclusive_create(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "session.json"
            write_handle(target, {"ownerToken": "a"})
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                write_handle(target, {"ownerToken": "b"})
            self.assertEqual(json.loads(target.read_text()), {"ownerToken": "a"})


if __name__ == "__main__":
    unittest.main()

class ProtocolSix(unittest.TestCase):
    def test_session_policy_once_and_direct_pull(self):
        class ClientLog(Client):
            calls = []
            def run(self, *argv, **kwargs):
                self.calls.append(argv)
                op = argv[4]
                if op == "help":
                    return b"protocol=8"
                scope = dict(protocol=8, encoding="png", observationTimeoutMs=5000, generation="00000000-0000-4000-8000-000000000001", displayId=3)
                if op == "create":
                    return json.dumps(dict(scope, ownerToken=scope["generation"], rules=argv[-2],
                                           capacity=int(argv[-1]), phaseSeq=1)).encode()
                if op == "act":
                    return json.dumps(dict(scope, actionId=argv[7], phaseSeq=4,
                                           dispatchStatus="INPUT_FINISHED")).encode()
                if op == "pull":
                    image = png_fixture(720, 1280)
                    return wire(dict(scope, requestId=argv[6], trigger="PULL", phaseSeq=4,
                                     phase="OBSERVE", captureStatus="CAPTURED", observationId="2",
                                     afterActionId=argv[-1], width=720, height=1280), image)
                raise AssertionError(op)

        client = ClientLog("adb", "serial")
        h = client.create()
        action = client.act(h, 1, 2, phase_seq=2)
        client.pull(h, after=action["actionId"])
        self.assertEqual([row[4] for row in client.calls], ["help", "create", "act", "pull"])
        self.assertEqual(sum(client.policy.wire in row for row in client.calls), 1)
        self.assertEqual(client.calls[-2][8:], ("tap", "1", "2"))
        self.assertEqual(client.calls[-1][7:], ("4", action["actionId"]))

    def test_foreign_think_blocked_before_adb(self):
        with self.assertRaisesRegex(ValueError, "Cross-display"):
            Client("adb", "serial").think(dict(generation="a", displayId=1),
                                         dict(generation="b", displayId=1), push=False)
