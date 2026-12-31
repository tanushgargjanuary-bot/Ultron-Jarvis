"""Truthful task inbox: a view-model over the canonical runtime (#173).

The HUD must never claim work is running, cancelled or complete when
the backend does not know. This module is the thin view-model the Qt
HUD (ui.py, main thread) subscribes to — it creates no task authority
of its own:

* UI states are exactly the runtime's vocabulary (queued, planning,
  running, waiting-for-approval, blocked, cancelling, cancelled,
  failed, completed-unverified, completed-verified); unknown states
  are rejected, never mapped to a guess;
* completion is split honestly: a finished run whose postconditions
  were independently verified is completed-verified, everything else
  finished is completed-unverified — executed is not verified;
* "cancelling" is its own state: requesting cancellation does not
  display as cancelled until the runtime confirms it;
* notices are derived from runtime results (DagResult in, notice out)
  with per-node detail, artifact/evidence references carried through,
  and no secrets or full prompts by default;
* the inbox is bounded and persists atomically (save/load), so a
  restart shows the same truth instead of an empty surface.

Widget rendering, keyboard access and worker-to-Qt relay stay in
ui.py; late events for a closed window are the relay's to drop, and
notices remain queryable here regardless.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

MAX_NOTICES = 200


class TaskUiState(str, Enum):
    QUEUED = "queued"
    PLANNING = "planning"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting-for-approval"
    BLOCKED = "blocked"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    FAILED = "failed"
    COMPLETED_UNVERIFIED = "completed-unverified"
    COMPLETED_VERIFIED = "completed-verified"


def parse_ui_state(value) -> TaskUiState | None:
    """The TaskUiState for *value*, or None when it is not runtime vocabulary."""
    try:
        return TaskUiState(str(value or ""))
    except ValueError:
        return None


@dataclass
class TaskNotice:
    """One task's truthful summary for the inbox surface."""

    task_id: str
    title: str
    state: TaskUiState
    detail: str = ""
    node_states: dict = field(default_factory=dict)
    evidence: tuple = ()          # artifact/store references, no secrets
    updated_at: float = 0.0
    acknowledged: bool = False
    dismissed: bool = False

    @property
    def terminal(self) -> bool:
        return self.state in (
            TaskUiState.CANCELLED, TaskUiState.FAILED,
            TaskUiState.COMPLETED_UNVERIFIED, TaskUiState.COMPLETED_VERIFIED)

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "title": self.title,
            "state": self.state.value,
            "detail": self.detail,
            "node_states": dict(self.node_states),
            "evidence": list(self.evidence),
            "updated_at": self.updated_at,
            "acknowledged": self.acknowledged,
            "dismissed": self.dismissed,
        }

    @classmethod
    def from_dict(cls, row) -> "TaskNotice | None":
        if not isinstance(row, dict):
            return None
        state = parse_ui_state(row.get("state"))
        task_id = str(row.get("task_id") or "")
        if state is None or not task_id:
            return None
        try:
            updated = float(row.get("updated_at") or 0.0)
        except (TypeError, ValueError, OverflowError):
            updated = 0.0
        return cls(
            task_id=task_id,
            title=str(row.get("title") or task_id),
            state=state,
            detail=str(row.get("detail") or ""),
            node_states={str(k): str(v)
                         for k, v in (row.get("node_states") or {}).items()},
            evidence=tuple(str(e) for e in (row.get("evidence") or [])),
            updated_at=updated,
            acknowledged=bool(row.get("acknowledged")),
            dismissed=bool(row.get("dismissed")),
        )


def _overall_state(statuses: dict, goal_verified: bool) -> TaskUiState:
    """The honest rollup: verified only when every node completed AND checked."""
    values = set(statuses.values())
    if values <= {"completed"} and statuses:
        return (TaskUiState.COMPLETED_VERIFIED if goal_verified
                else TaskUiState.COMPLETED_UNVERIFIED)
    if "failed" in values or "outcome_unknown" in values:
        return TaskUiState.FAILED
    if "cancelled" in values:
        # A cancel stopped the run; say so instead of calling it failed.
        return TaskUiState.CANCELLED
    if "blocked" in values or "unverified" in values:
        return TaskUiState.BLOCKED
    return TaskUiState.FAILED


def notice_from_dag_result(task_id: str, title: str, result, *,
                           goal_verified: bool = False,
                           evidence=(), now: float | None = None) -> TaskNotice:
    """Build the inbox notice for one finished executor run.

    *result* is a DagResult-shaped object (statuses dict). A run that
    executed cleanly but was never independently goal-verified lands
    as completed-unverified, however green the tool results looked.
    """
    statuses = {str(k): str(v) for k, v in (getattr(result, "statuses", {}) or {}).items()}
    counts: dict[str, int] = {}
    for status in statuses.values():
        counts[status] = counts.get(status, 0) + 1
    detail = ", ".join(f"{k}={counts[k]}" for k in sorted(counts)) or "no nodes"
    return TaskNotice(
        task_id=str(task_id), title=str(title or task_id),
        state=_overall_state(statuses, goal_verified),
        detail=detail, node_states=statuses,
        evidence=tuple(str(e) for e in (evidence or ())),
        updated_at=time.time() if now is None else float(now))


class TaskInbox:
    """Bounded, persistent notice store subscribed to runtime events."""

    def __init__(self, *, max_notices: int = MAX_NOTICES) -> None:
        self._notices: dict[str, TaskNotice] = {}
        self._max = max(1, int(max_notices))

    def upsert(self, notice: TaskNotice) -> TaskNotice:
        """Insert or replace by task_id, then trim the oldest dismissed first."""
        self._notices[notice.task_id] = notice
        while len(self._notices) > self._max:
            victim = self._oldest_dismissed() or self._oldest()
            if victim is None:
                break
            del self._notices[victim]
        return notice

    def apply_event(self, event: dict) -> bool:
        """Apply one runtime event. False when the state is not runtime vocabulary.

        Events look like {"task_id", "state", "title"?, "detail"?,
        "evidence"?}. Unknown states are rejected outright — the inbox
        never invents a terminal status the runtime did not report.
        """
        if not isinstance(event, dict):
            return False
        state = parse_ui_state(event.get("state"))
        task_id = str(event.get("task_id") or "")
        if state is None or not task_id:
            return False
        existing = self._notices.get(task_id)
        notice = TaskNotice(
            task_id=task_id,
            title=str(event.get("title") or (existing.title if existing else task_id)),
            state=state,
            detail=str(event.get("detail") or (existing.detail if existing else "")),
            node_states=dict(existing.node_states) if existing else {},
            evidence=tuple(str(e) for e in (event.get("evidence")
                                            or (existing.evidence if existing else ()))),
            updated_at=float(event.get("now") or time.time()),
        )
        self.upsert(notice)
        return True

    def get(self, task_id: str) -> TaskNotice | None:
        return self._notices.get(str(task_id))

    def notices(self, *, include_dismissed: bool = False) -> list[TaskNotice]:
        rows = [n for n in self._notices.values()
                if include_dismissed or not n.dismissed]
        return sorted(rows, key=lambda n: -n.updated_at)

    def unread_count(self) -> int:
        return sum(1 for n in self._notices.values()
                   if not n.dismissed and not n.acknowledged)

    def _mark(self, task_id: str, flag: str) -> bool:
        """Set the named boolean flag on a notice; False when unknown."""
        notice = self._notices.get(str(task_id))
        if notice is None:
            return False
        setattr(notice, flag, True)
        return True

    def acknowledge(self, task_id: str) -> bool:
        return self._mark(task_id, "acknowledged")

    def dismiss(self, task_id: str) -> bool:
        return self._mark(task_id, "dismissed")

    def _oldest(self) -> str | None:
        if not self._notices:
            return None
        return min(self._notices.values(), key=lambda n: n.updated_at).task_id

    def _oldest_dismissed(self) -> str | None:
        dismissed = [n for n in self._notices.values() if n.dismissed]
        if not dismissed:
            return None
        return min(dismissed, key=lambda n: n.updated_at).task_id

    def to_dict(self) -> dict:
        return {"notices": [n.to_dict() for n in self.notices(include_dismissed=True)]}

    @classmethod
    def from_dict(cls, data) -> "TaskInbox":
        inbox = cls()
        if isinstance(data, dict):
            for row in data.get("notices") or []:
                notice = TaskNotice.from_dict(row)
                if notice is not None:
                    inbox._notices[notice.task_id] = notice
        return inbox


def save_inbox(inbox: TaskInbox, path) -> bool:
    """Persist atomically (temp sibling, then replace). False on failure."""
    target = Path(path)
    temp = target.with_name(f".{target.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps(inbox.to_dict()), encoding="utf-8")
        temp.replace(target)
        return True
    except (OSError, TypeError, ValueError):
        return False
    finally:
        temp.unlink(missing_ok=True)


def load_inbox(path) -> "TaskInbox | None":
    """The persisted inbox, or None when absent/corrupt. Never raises."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return TaskInbox.from_dict(data) if isinstance(data, dict) else None
