import json
import unittest
from pathlib import Path
from unittest.mock import patch

from draw_sync import Client, policy

PATCHES = Path(__file__).resolve().parents[1] / "patches"


class DrawSyncTests(unittest.TestCase):
    def test_mode_is_optional_and_scoped(self):
        for mode in (None, "produced", "committed"):
            c = Client("adb", "serial", policy.Policy())
            for suspend, hz in ((True, None), (False, None), (False, 0), (False, 1)):
                response = dict(protocol=7, encoding="png", observationTimeoutMs=5000, rules=c.policy.wire, capacity=c.policy.capacity)
                with patch.object(Client, "run", side_effect=[b"protocol=7", json.dumps(response)]) as run:
                    c.create(suspend=suspend, control_hz=hz, mode=mode if suspend else None)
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

    def test_rejected_frame_never_registers_a_listener(self):
        source = (PATCHES / "frameworks-base.patch").read_text()
        callback = source.split("private void registerAgentDrawCallback()", 1)[1].split(
            "return produced ->", 1)[0]
        locked = callback.split("synchronized (queue) {", 1)[1].split(
            "\n+                        }", 1)[0]
        checks, accepted = locked.split("if (!late) {", 1)
        for guard in ("reply.isDone()", "frame <= 0", "queue.mNativeObject == 0",
                      "producer != mAgentProducerSerial", "queue.getLastAcquiredFrameNum() >= frame"):
            self.assertIn(guard, checks)
        listener = "marker.addTransactionCommittedListener("
        self.assertEqual(callback.count(listener), 1)
        self.assertLess(accepted.index("new Transaction()"), accepted.index(listener))
        self.assertLess(accepted.index(listener), accepted.index("queue.mergeWithNextTransaction("))

    def test_snapshot_filter_precedes_iteration(self):
        source = (PATCHES / "frameworks-native.patch").read_text()
        block = source.split("args.layers = std::move(layersResult.value());", 1)[1]
        loop = block.index("for (const auto& entry : args.layers)")
        for guard in ("SFTRACE_ENABLED()", "ro.debuggable", "debug.sf.ad_stack",
                      "debug.sf.ad_layer", "stack > 0 && target > 0", "layerStack->id"):
            self.assertIn(guard, block[:loop])
        selected = block[loop:block.index("AgentDisplay#captureInput")]
        for field in ("entry.second->mSnapshot", "snap.sequence", "snap.isVisible",
                      "snap.isSecure", "snap.hasProtectedContent", "snap.externalTexture"):
            self.assertIn(field, selected)
        self.assertNotIn("entry.first", selected)
