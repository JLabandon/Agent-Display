"""Validate the F05 source/trace contract and the attribution of recorded rows."""
from pathlib import Path
import unittest
from unittest.mock import patch

from f05_trace import BUFFER, CAPTURE, REGULAR, SKIP, count_trace, summarize


class F05TraceTests(unittest.TestCase):
    def test_markers_are_generated_by_the_expected_paths(self):
        root = Path(__file__).resolve().parents[1]
        framework = (root / "patches/frameworks-base.patch").read_text()
        native = (root / "patches/frameworks-native.patch").read_text()
        config = (root / "configs/agentdisplay-perfetto.pbtxt").read_text()
        callback = framework.split("+    private void registerAgentDrawCallback()", 1)[1]
        callback, draw = callback.split("private boolean performDraw(", 1)
        self.assertIn("registerRtFrameCallback(new FrameDrawingCallback()", callback)
        self.assertIn("return produced ->", callback)
        self.assertIn("if (trace && produced)", callback)
        self.assertIn(f'"{BUFFER} d=" + display', callback)
        self.assertIn("registerAgentDrawCallback();", draw)
        self.assertIn(f'{REGULAR} d=', native)
        self.assertIn("state.layerFilter.layerStack.id", native)
        self.assertIn(f'{CAPTURE} d=', framework)
        self.assertIn(f'{SKIP} d=', native)
        self.assertIn('atrace_categories: "view"', config)
        self.assertIn('atrace_categories: "gfx"', config)
        self.assertIn('atrace_apps: "dev.jlab.agentdisplay.tests"', config)

    def test_count_is_scoped_to_display_and_deduplicates_hwui_receipts(self):
        rows = [
            dict(kind="idle", name=f"{BUFFER} d=6 l=9 p=2 f=12", events=4),
            dict(kind="idle", name=f"{BUFFER} d=6 l=9 p=2 f=12", events=2),
            dict(kind="idle", name=f"{BUFFER} d=6 l=9 p=3 f=12", events=1),
            dict(kind="idle", name=f"{BUFFER} d=60 l=9 p=3 f=12", events=1),
            dict(kind="observation", name=f"{REGULAR} d=6 n=55", events=3),
        ]
        counts = summarize(rows, 6)
        self.assertEqual(counts["idle"][BUFFER], 2)
        self.assertEqual(counts["observation"][REGULAR], 3)
        self.assertEqual(counts["idle"][REGULAR], 0)

    def test_invalid_hwui_receipt_is_rejected(self):
        rows = [dict(kind="idle", name=f"{BUFFER} d=6 l=unknown", events=1)]
        with self.assertRaisesRegex(RuntimeError, "Invalid HWUI marker"):
            summarize(rows, 6)

    def test_partial_range_or_loss_cannot_be_scored_as_zero(self):
        bounds = [{"start_ts": 100, "end_ts": 150}]
        with patch("f05_trace.query", side_effect=[bounds, [{"name": "overrun"}]]):
            with self.assertRaisesRegex(RuntimeError, "contains loss"):
                count_trace("tp", "trace", 6, [("idle", 105, 130)])
        with patch("f05_trace.query", side_effect=[bounds, []]):
            with self.assertRaisesRegex(RuntimeError, "outside trace bounds"):
                count_trace("tp", "trace", 6, [("idle", 105, 160)])
