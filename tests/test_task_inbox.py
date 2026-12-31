"""#173: the inbox view-model reports only runtime vocabulary, honestly."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.task_inbox import (TaskInbox, TaskNotice, TaskUiState,
                             load_inbox, notice_from_dag_result,
                             parse_ui_state, save_inbox)


class StateVocabulary(unittest.TestCase):

    def test_all_runtime_states_parse(self):
        for word in ("queued", "planning", "running", "waiting-for-approval",
                     "blocked", "cancelling", "cancelled", "failed",
                     "completed-unverified", "completed-verified"):
            self.assertIsNotNone(parse_ui_state(word), word)

    def test_unknown_states_rejected_not_guessed(self):
        for word in ("done", "ok", "success", "error", "", None, "COMPLETED"):
            self.assertIsNone(parse_ui_state(word), repr(word))


class DagResultNotices(unittest.TestCase):

    def _notice(self, statuses, verified=False):
        result = SimpleNamespace(statuses=statuses)
        return notice_from_dag_result("t1", "Title", result,
                                      goal_verified=verified, now=100.0)

    def test_clean_run_without_goal_check_is_unverified(self):
        notice = self._notice({"a": "completed", "b": "completed"})
        self.assertEqual(notice.state, TaskUiState.COMPLETED_UNVERIFIED)
        self.assertTrue(notice.terminal)

    def test_clean_run_goal_verified_is_verified(self):
        notice = self._notice({"a": "completed"}, verified=True)
        self.assertEqual(notice.state, TaskUiState.COMPLETED_VERIFIED)

    def test_failure_and_unknown_outcome_are_failed(self):
        self.assertEqual(self._notice({"a": "failed"}).state, TaskUiState.FAILED)
        self.assertEqual(self._notice({"a": "outcome_unknown"}).state,
                         TaskUiState.FAILED)

    def test_blocked_nodes_are_blocked_not_completed(self):
        notice = self._notice({"a": "completed", "b": "blocked"})
        self.assertEqual(notice.state, TaskUiState.BLOCKED)
        self.assertFalse(notice.terminal)
        self.assertIn("blocked=1", notice.detail)
        self.assertIn("completed=1", notice.detail)

    def test_cancelled_run_says_cancelled_not_failed(self):
        notice = self._notice({"a": "completed", "b": "cancelled"})
        self.assertEqual(notice.state, TaskUiState.CANCELLED)
        self.assertIn("cancelled=1", notice.detail)
        # but a genuine failure still outranks the cancellation
        notice = self._notice({"a": "failed", "b": "cancelled"})
        self.assertEqual(notice.state, TaskUiState.FAILED)

    def test_evidence_refs_carried_no_secrets(self):
        result = SimpleNamespace(statuses={"a": "completed"})
        notice = notice_from_dag_result(
            "t", "T", result, evidence=("artifacts/run-1/manifest.json",),
            now=1.0)
        self.assertEqual(notice.evidence, ("artifacts/run-1/manifest.json",))


class InboxBehaviour(unittest.TestCase):

    def test_apply_event_then_get(self):
        inbox = TaskInbox()
        self.assertTrue(inbox.apply_event({
            "task_id": "t1", "state": "running", "title": "Deploy",
            "detail": "step 2 of 3", "now": 10.0}))
        notice = inbox.get("t1")
        self.assertEqual(notice.state, TaskUiState.RUNNING)
        self.assertEqual(notice.title, "Deploy")

    def test_apply_event_rejects_unknown_state(self):
        inbox = TaskInbox()
        self.assertFalse(inbox.apply_event({"task_id": "t1", "state": "done"}))
        self.assertIsNone(inbox.get("t1"))  # nothing invented

    def test_cancelling_is_not_cancelled(self):
        inbox = TaskInbox()
        inbox.apply_event({"task_id": "t", "state": "cancelling", "now": 1.0})
        self.assertEqual(inbox.get("t").state, TaskUiState.CANCELLING)
        self.assertFalse(inbox.get("t").terminal)
        inbox.apply_event({"task_id": "t", "state": "cancelled", "now": 2.0})
        self.assertTrue(inbox.get("t").terminal)

    def test_upsert_replaces_by_task_id(self):
        inbox = TaskInbox()
        inbox.upsert(TaskNotice(task_id="t", title="T",
                                state=TaskUiState.RUNNING, updated_at=1.0))
        inbox.upsert(TaskNotice(task_id="t", title="T",
                                state=TaskUiState.FAILED, updated_at=2.0))
        self.assertEqual(len(inbox.notices()), 1)
        self.assertEqual(inbox.get("t").state, TaskUiState.FAILED)

    def test_unread_dismiss_acknowledge(self):
        inbox = TaskInbox()
        inbox.upsert(TaskNotice(task_id="a", title="A",
                                state=TaskUiState.FAILED, updated_at=1.0))
        inbox.upsert(TaskNotice(task_id="b", title="B",
                                state=TaskUiState.COMPLETED_VERIFIED,
                                updated_at=2.0))
        self.assertEqual(inbox.unread_count(), 2)
        self.assertTrue(inbox.acknowledge("a"))
        self.assertEqual(inbox.unread_count(), 1)
        self.assertTrue(inbox.dismiss("b"))
        self.assertEqual([n.task_id for n in inbox.notices()], ["a"])
        self.assertFalse(inbox.dismiss("missing"))
        self.assertFalse(inbox.acknowledge("missing"))

    def test_bounded_trim_dismissed_first(self):
        inbox = TaskInbox(max_notices=3)
        for index in range(3):
            inbox.upsert(TaskNotice(
                task_id=f"t{index}", title="", state=TaskUiState.FAILED,
                updated_at=float(index)))
        inbox.dismiss("t0")  # oldest, dismissed → trimmed first
        inbox.upsert(TaskNotice(task_id="t3", title="",
                                state=TaskUiState.FAILED, updated_at=3.0))
        self.assertEqual(len(inbox.notices(include_dismissed=True)), 3)
        self.assertIsNone(inbox.get("t0"))

    def test_persistence_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inbox.json"
            inbox = TaskInbox()
            inbox.upsert(TaskNotice(
                task_id="t", title="T", state=TaskUiState.BLOCKED,
                detail="needs approval", node_states={"n": "blocked"},
                evidence=("run/42",), updated_at=5.0))
            self.assertTrue(save_inbox(inbox, path))
            loaded = load_inbox(path)
            self.assertIsNotNone(loaded)
            notice = loaded.get("t")
            self.assertEqual(notice.state, TaskUiState.BLOCKED)
            self.assertEqual(notice.node_states, {"n": "blocked"})
            self.assertEqual(notice.evidence, ("run/42",))

    def test_load_corrupt_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "inbox.json"
            path.write_text("nope", encoding="utf-8")
            self.assertIsNone(load_inbox(path))
            self.assertIsNone(load_inbox(Path(tmp) / "absent.json"))


if __name__ == "__main__":
    unittest.main()
