"""Issue #175: the setup diagnostics worker must never touch Qt.

The worker thread reports through a plain deque inbox; the overlay's own
QTimer drains it on the UI thread (the providers-panel pattern). The older
shape — a pyqtSignal emitted from the worker — is the exact cross-thread
pattern AGENTS.md forbids after the 2026-11-25 crash, and these tests pin
its absence: source scans run everywhere, the worker/drain behaviour runs
where Qt is importable.
"""

from __future__ import annotations

import os
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
UI_SRC = (ROOT / "ui.py").read_text(encoding="utf-8")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    import ui
    _UI_OK = True
except Exception:  # noqa: BLE001 - no Qt in this environment (e.g. sandbox)
    ui = None
    _UI_OK = False

if _UI_OK:
    _APP = QApplication.instance() or QApplication([])


class DiagSourceScanTests(unittest.TestCase):
    def test_no_signal_remains(self):
        self.assertNotIn("diag_done = pyqtSignal", UI_SRC)
        self.assertNotIn("self.diag_done", UI_SRC)
        self.assertNotIn("diag_done.emit", UI_SRC)

    def test_worker_is_static_and_touches_no_qt(self):
        start = UI_SRC.index("def _diag_worker")
        self.assertIn("@staticmethod", UI_SRC[start - 40:start])
        end = UI_SRC.index("def _drain_diag_inbox", start)
        segment = UI_SRC[start:end]
        self.assertNotIn("emit", segment)
        self.assertNotIn("self.", segment)
        self.assertIn("inbox.append((generation, lines))", segment)

    def test_mailbox_wiring(self):
        self.assertIn("self._diag_inbox", UI_SRC)
        self.assertIn("timeout.connect(self._drain_diag_inbox)", UI_SRC)
        self.assertIn("args=(key, self._diag_inbox, generation)", UI_SRC)


@unittest.skipUnless(_UI_OK, "Qt not importable in this environment")
class DiagWorkerFunctionTests(unittest.TestCase):
    def test_worker_puts_lines_in_the_inbox(self):
        inbox = deque()

        async def fake_probe(key, model):
            return ([f"DIAG: probed {len(key)} chars"], {})

        with patch("core.live_probe.run_probe_detailed", fake_probe):
            ui.SetupOverlay._diag_worker("AQ.fake", inbox, 7)
        self.assertEqual(list(inbox), [(7, ["DIAG: probed 7 chars"])])

    def test_drain_shows_current_generation_and_discards_stale(self):
        overlay = ui.SetupOverlay()
        try:
            overlay._diag_generation = 1
            overlay._diag_btn.setEnabled(False)
            overlay._diag_inbox.append((1, ["DIAG: hello"]))
            overlay._drain_diag_inbox()
            self.assertTrue(overlay._diag_btn.isEnabled())
            self.assertIn("Diagnostics done", overlay._error.text())

            overlay._diag_generation = 2
            overlay._error.setText("keep me")
            overlay._diag_inbox.append((1, ["DIAG: stale"]))
            overlay._drain_diag_inbox()
            self.assertEqual(overlay._error.text(), "keep me")
        finally:
            overlay.deleteLater()


if __name__ == "__main__":
    unittest.main()
