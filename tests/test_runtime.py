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


def wire(metadata, image=b""):
    body = json.dumps({"protocol": PROTOCOL, "messageWatermark": 0, "historyEvicted": 0,
                       "history": [], "factSequence": 0, **metadata}).encode()
    return struct.pack(">II", len(body), len(image)) + body + image


class Transport(unittest.TestCase):
    def test_separate_ready_delivery_and_failure(self):
        image = PNG + b"\0\0\0\rIHDR" + struct.pack(">II", 720, 1280)
        stream = io.BytesIO(wire({"type": "READY"}) + wire({
            "trigger": "PUSH", "width": 720, "height": 1280, "eventRevision": 1
        }, image) + wire({"freshnessStatus": "FAILED"}))
        self.assertEqual(read_frame(stream)[0]["type"], "READY")
        self.assertEqual(read_frame(stream)[1], image)
        self.assertEqual(read_frame(stream)[0]["freshnessStatus"], "FAILED")
        self.assertIsNone(read_frame(stream))

    def test_truncated_and_oversized_frame(self):
        with self.assertRaises(EOFError):
            read_frame(io.BytesIO(wire({"type": "READY"})[:-1]))
        with self.assertRaises(ValueError):
            read_frame(io.BytesIO(struct.pack(">II", 2**20, 0)))

    def test_reject_earlier_frame_protocols(self):
        for protocol in (1, 2, 3, 4):
            with self.subTest(protocol=protocol):
                with self.assertRaisesRegex(ValueError, "Unsupported AgentDisplay protocol"):
                    read_frame(io.BytesIO(wire({"protocol": protocol, "type": "READY"})))

    def test_reject_wrong_dimensions(self):
        image = PNG + b"\0\0\0\rIHDR" + struct.pack(">II", 1, 1)
        with self.assertRaises(ValueError):
            read_frame(io.BytesIO(wire({"width": 720, "height": 1280}, image)))

    def test_unknown_input_transport_error_keeps_request_id(self):
        class Broken(Client):
            def command(self, operation, handle, phase_seq, action_id, *arguments):
                self.submitted = action_id
                raise OSError("transport reset")

        client = Broken("adb", "device")
        with self.assertRaisesRegex(InputCommandError, "transport reset") as caught:
            client.act({}, 1, 2, "source", phase_seq=2)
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
