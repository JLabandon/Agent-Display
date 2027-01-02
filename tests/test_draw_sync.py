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
        callback = source.split("private void registerAgentDrawCallback(AgentDisplayViewState.Reply reply)", 1)[1].split(
            "private boolean performDraw", 1)[0]
        self.assertNotIn("mAgentPendingFrame", callback)
        self.assertIn("final boolean bind = reply.committedMode;", callback)
        self.assertLess(callback.index("if (bind)"), callback.index("new Transaction()"))
        self.assertLess(callback.index("getLastAcquiredFrameNum()"),
                        callback.index("queue.mergeWithNextTransaction(marker, frame)"))
        self.assertLess(callback.index("queue.mergeWithNextTransaction(marker, frame)"),
                        callback.index("return produced ->"))
        self.assertNotIn("marker.apply(", callback)

    def test_rejected_frame_never_registers_a_listener(self):
        source = (PATCHES / "frameworks-base.patch").read_text()
        callback = source.split("private void registerAgentDrawCallback(AgentDisplayViewState.Reply reply)", 1)[1].split(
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

    def test_stable_policy_and_shared_producer(self):
        source = (PATCHES / "frameworks-base.patch").read_text()
        for removed in ("setAgentDisplaySuspended", "setSuspendedLocked", "mAgentFrameRequests",
                        "mAgentWasSuspended", "wakeRequested", "widgetSnapshotCpu"):
            self.assertNotIn(removed, source)
        self.assertIn("private final boolean mSuspended;", source)
        self.assertEqual(source.count("produce(session, ticket, request, deadline,"), 2)
        body = source.split("private Delivery produce(", 1)[1].split("private Capture capture(", 1)[0]
        sequence = ["producer.tryLock(", "demand.admit(", "checkDemand(session, lease)",
                    "final long renderRequestedNs", "session.suspend ? draw(",
                    "capture(session, lease", "checkDemand(session, lease)",
                    "session.demand.finish(session, lease);", "session.producer.unlock();"]
        for marker in sequence:
            self.assertIn(marker, body)
            body = body.split(marker, 1)[1]
        self.assertIn('.put("renderRequestedNs", renderRequestedNs)', source)

    def test_enrollment_and_window_barrier(self):
        source = (PATCHES / "frameworks-base.patch").read_text()
        draw = source.split("private int draw(Session", 1)[1].split("private static String watchWindow", 1)[0]
        self.assertIn("session.suspend ? draw(session, windows, deadline, lease) : 0", source)
        self.assertLess(draw.index("awaitEnrollment(session, windows, deadline, lease)"),
                        draw.index("ParcelFileDescriptor.createPipe()"))
        self.assertLess(draw.index('deadline.left("sendWindow")'), draw.index("executeCommand("))
        self.assertLess(draw.index("executeCommand("), draw.index("Os.poll("))
        self.assertIn('else if (!"UNSUPPORTED".equals(result))', draw)
        self.assertIn('throw new IOException("DRAW_" + result)', draw)
        self.assertIn('if (drawn == 0) throw', draw)
        check = "checkWindowEpoch(session, windowKey(windows.get(i)), epochs[i])"
        self.assertIn(check, draw.split('if ("WINDOW_GONE".equals(result))')[1].split('throw new IOException')[0])
        self.assertIn(check, draw.split("if (drawn == 0)")[1].split("return drawn;")[0])
        guard = source.split("private static void checkWindowEpoch(", 1)[1].split(
            "private static long[] awaitEnrollment(", 1)[0]
        self.assertIn("current != null && current.epoch == epoch", guard)
        self.assertLess(guard.index("!permittedWindow"), guard.index("throw new StaleDrawTarget()"))
        self.assertIn('reader.close()', draw)

    def test_enrollment_wait_rechecks_identity_and_budget(self):
        source = (PATCHES / "frameworks-base.patch").read_text()
        gate = source.split("private static long[] awaitEnrollment(", 1)[1].split(
            "private int draw(", 1)[0]
        steps = ["synchronized (session)", "while (true)", "checkDemand(session, lease)",
                 "if (epochs[i] != 0) checkWindowEpoch(session, key, epochs[i])", "source.hasFirstCallback()", "if (ready)",
                 'session.wait(deadline.left("enrollment"))', "Thread.currentThread().interrupt()"]
        self.assertEqual([gate.index(step) for step in steps], sorted(gate.index(step) for step in steps))
        for token in [".pipe", ".stamp()", "supported(", "executeCommand(", "Thread.sleep("]:
            self.assertNotIn(token, gate)
        self.assertIn("return !mRetired && mSequence > 0;", source)

    def test_enrollment_notifications(self):
        source = (PATCHES / "frameworks-base.patch").read_text()
        update = source.split("private void updateWindows(", 1)[1].split(
            "private static void sourceOverflow", 1)[0]
        self.assertLess(update.index("session.windows = windows"), update.index("session.notifyAll()"))
        self.assertLess(update.index("publishFacts("), update.index("mEnroll.execute("))
        widget = source.split("public void widget(", 1)[1].split("private static ThreadPoolExecutor", 1)[0]
        self.assertLess(widget.index("session.widgetCallbacks++"),
                        widget.index("if (receipt == AgentDisplayWindowEpoch.Receipt.FIRST) session.notifyAll()"))
        for trigger in ("session.phase.admitAct(seq)", "session.phase.observe(seq)",
                        "session.phase.think(seq, push)", "session.phase.stop()"):
            self.assertIn("session.notifyAll()", source.split(trigger, 1)[1][:300])
        self.assertIn('stopSession(session, "DISPLAY_CLOSED")', source)
