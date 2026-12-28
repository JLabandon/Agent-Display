import json
import unittest
from pathlib import Path
from unittest.mock import patch

from draw_sync import Client, DrawClient, policy

PATCHES = Path(__file__).resolve().parents[1] / "patches"


class DrawSyncTests(unittest.TestCase):
    def test_mode_is_optional_and_scoped(self):
        for mode in (None, "produced", "committed"):
            c = DrawClient("adb", "serial", policy.Policy(), mode)
            for suspend, hz in ((True, None), (False, None), (False, 0), (False, 1)):
                response = dict(protocol=6, rules=c.policy.wire, capacity=c.policy.capacity)
                with patch.object(Client, "run", side_effect=[b"protocol=6", json.dumps(response)]) as run:
                    c.create(suspend=suspend, control_hz=hz)
                    argv = run.call_args.args
                    self.assertEqual(argv[4], "create" if hz is None else "control")
                    self.assertEqual(argv[-1], mode if suspend and mode else str(c.policy.capacity))

    def test_frame_route(self):
        source = (PATCHES / "frameworks-base.patch").read_text()
        self.assertIn('controlRate < 0 && suspend, controlRate, !"produced".equals(mode)', source)
        self.assertIn('session.committedMode ? ":frame:" : ":frameProduced:"', source)
        self.assertIn('reply.committedMode = "frame".equals(command[1])', source)
        callback = source.split("private void registerAgentDrawCallback()", 1)[1].split(
            "private boolean performDraw", 1)[0]
        self.assertIn("if (!requested && !trace) return", callback)
        self.assertIn("needsMarker(requested,", callback)
        self.assertLess(callback.index("if (bind)"), callback.index("new Transaction()"))
        self.assertLess(callback.index("getLastAcquiredFrameNum()"),
                        callback.index("queue.mergeWithNextTransaction(marker, frame)"))
        self.assertLess(callback.index("queue.mergeWithNextTransaction(marker, frame)"),
                        callback.index("return produced ->"))
        self.assertNotIn("marker.apply(", callback)
