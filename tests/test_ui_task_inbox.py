"""Issue #173: the task inbox panel renders the view model, nothing more.

Source-shape pins run everywhere (the panel exists, is wired to a
thread-safe signal, and its buttons mark the view model only); the
behavioural render runs where Qt is importable.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI_SRC = (ROOT / "ui.py").read_text(encoding="utf-8")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    import ui
    from core.task_inbox import TaskInbox
    _UI_OK = True
except Exception:  # noqa: BLE001 - no Qt in this environment (e.g. sandbox)
    ui = None
    _UI_OK = False

if _UI_OK:
    _APP = QApplication.instance() or QApplication([])


class PanelSourceTests(unittest.TestCase):
    """Pins that hold without Qt."""

    def test_panel_class_and_thread_safe_entry_exist(self):
        self.assertIn("class TaskInboxPanel(QWidget):", UI_SRC)
        self.assertIn("_task_event_sig", UI_SRC)
        self.assertIn("def notify_task_event(self, event):", UI_SRC)
        # The JarvisUI wrapper is documented thread-safe (code_checks scans).
        self.assertIn('"""Thread-safe: report a runtime task event', UI_SRC)

    def test_radar_timer_is_wired_into_the_window(self):
        # #172: the cycle runs on a Qt timer from the window itself, and
        # announces through the log — the persisted store, not the
        # timer, guarantees nothing resurfaces after a restart.
        self.assertIn("def _start_radar_timer(self):", UI_SRC)
        self.assertIn("self._start_radar_timer()", UI_SRC)
        self.assertIn("run_radar_cycle(failure_events=failures.recent(200),",
                      UI_SRC)
        # #167: route-degradation signals come from the live recorder,
        # so the cycle must hand it over, not run recorderless.
        self.assertIn("from core.route_scorecard import LIVE_RECORDER", UI_SRC)
        self.assertIn("recorder=LIVE_RECORDER,", UI_SRC)

    def test_panel_has_no_runtime_authority(self):
        # The panel marks the view model only — no cancel/approve/start.
        panel_src = UI_SRC.split("class TaskInboxPanel")[1]
        panel_src = panel_src.split("\nclass ")[0]
        for forbidden in ("cancel_task", "approve", "start_task", "execute_dag"):
            self.assertNotIn(forbidden, panel_src)
        self.assertIn("acknowledge", panel_src)
        self.assertIn("dismiss", panel_src)


@unittest.skipUnless(_UI_OK, "Qt not importable in this environment")
class PanelRenderTests(unittest.TestCase):

    def test_rows_render_state_verbatim(self):
        inbox = TaskInbox()
        panel = ui.TaskInboxPanel()
        panel.set_inbox(inbox)
        inbox.apply_event({"task_id": "t1", "state": "cancelling",
                           "title": "Deploy", "detail": "stopping"})
        inbox.apply_event({"task_id": "t2", "state": "completed-unverified",
                           "title": "Report"})
        panel.refresh()
        texts = [w.text() for w in panel.findChildren(type(panel._title))]
        self.assertTrue(any("2 unread" in t for t in texts))
        labels = [lbl.text() for lbl in panel.findChildren(
            panel._title.__class__)]
        self.assertIn("cancelling", labels)
        self.assertIn("completed-unverified", labels)
        self.assertNotIn("cancelled", labels)

    def test_dismiss_button_removes_notice(self):
        inbox = TaskInbox()
        panel = ui.TaskInboxPanel()
        panel.set_inbox(inbox)
        inbox.apply_event({"task_id": "t1", "state": "failed",
                           "title": "Build"})
        panel.refresh()
        self.assertEqual(len(inbox.notices()), 1)
        panel._act("t1", "dismiss")
        self.assertEqual(inbox.notices(), [])


if __name__ == "__main__":
    unittest.main()
