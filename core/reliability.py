"""Autonomous Reliability OS: evidence model, lifecycle and learning store.

This module is the central evidence system the mission requires.  Its
honesty rules are encoded, not documented-and-hoped:

- ``skipped`` outcomes classify INCONCLUSIVE, never PASS;
- evidence recorded against an older commit cannot prove a newer one
  (``evaluate_store`` filters by the exact candidate SHA);
- ``BLOCKED`` is separate from FAIL and from INCONCLUSIVE;
- a model's stated confidence is stripped from detail payloads before
  persistence, so it can never be read back as proof (issue: "model
  confidence is not proof").

Reuse, not duplication: pending-proof semantics delegate to
``core.e2e_proof`` (existing PASS/FAIL per-workflow records), and the
store uses the same atomic-write discipline as ``core.e2e_capture``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum

from core.e2e_capture import _atomic_write_json


class Classification(Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    INCONCLUSIVE = "INCONCLUSIVE"


VALID_STATUSES = ("passed", "failed", "blocked", "skipped")


@dataclass
class EvidenceItem:
    """One verification attempt's structured, reproducible result."""

    kind: str                      # mutation | invariant | contract | e2e | unit | ...
    subject: str                   # file/module under test
    detail: dict = field(default_factory=dict)
    status: str = "skipped"        # passed | failed | blocked | skipped
    commit_sha: str = ""
    recorded_at: float = 0.0
    evidence_refs: tuple = ()
    reproducer: str = ""           # exact command or seed that reproduces it

    def __post_init__(self):
        if isinstance(self.detail, dict):
            # Model confidence is not proof: never persist it as evidence.
            self.detail.pop("confidence", None)

    def classification(self) -> Classification:
        if self.status == "passed":
            return Classification.PASS
        if self.status == "failed":
            return Classification.FAIL
        if self.status == "blocked":
            return Classification.BLOCKED
        # skipped (and anything unknown) proves nothing.
        return Classification.INCONCLUSIVE

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "subject": self.subject,
            "detail": self.detail,
            "status": self.status,
            "commit_sha": self.commit_sha,
            "recorded_at": self.recorded_at,
            "evidence_refs": list(self.evidence_refs),
            "reproducer": self.reproducer,
        }


def evidence_from_dict(row: dict) -> EvidenceItem:
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    return EvidenceItem(
        kind=str(row.get("kind") or "unknown"),
        subject=str(row.get("subject") or ""),
        detail=detail,
        status=str(row.get("status") or "skipped"),
        commit_sha=str(row.get("commit_sha") or ""),
        recorded_at=float(row.get("recorded_at") or 0.0),
        evidence_refs=tuple(row.get("evidence_refs") or ()),
        reproducer=str(row.get("reproducer") or ""),
    )


@dataclass
class Lesson:
    """A verified failure lesson the learning loop preserves for reuse."""

    lesson_id: str
    failure_signature: str
    root_cause_hint: str
    regression_test: str
    fix_summary: str
    verdict_status: str           # "verified" only is preservable
    recorded_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "lesson_id": self.lesson_id,
            "failure_signature": self.failure_signature,
            "root_cause_hint": self.root_cause_hint,
            "regression_test": self.regression_test,
            "fix_summary": self.fix_summary,
            "verdict_status": self.verdict_status,
            "recorded_at": self.recorded_at,
        }


# The learning loop's legal order.  "independently_verified" precedes
# "verified": the implementer never certifies their own work.
LIFECYCLE_ORDER = (
    "registered", "analyzed", "defect_detected", "fix_proposed",
    "independently_verified", "verified", "lesson_preserved",
)


@dataclass
class Lifecycle:
    """One candidate's path through the reliability loop."""

    sha: str
    candidate_id: str
    state: str = "registered"
    history: list = field(default_factory=list)

    def transition(self, target: str) -> None:
        if target not in LIFECYCLE_ORDER:
            raise ValueError(f"unknown lifecycle state: {target}")
        current = LIFECYCLE_ORDER.index(self.state)
        nxt = LIFECYCLE_ORDER.index(target)
        if nxt != current + 1:
            raise ValueError(
                f"illegal transition {self.state} -> {target}: "
                "states must advance one step at a time")
        self.state = target
        self.history.append((target, time.time()))


class EvidenceStore:
    """In-memory evidence + lessons; persistence via atomic JSON writes."""

    def __init__(self):
        self._items: list[EvidenceItem] = []
        self._lessons: list[Lesson] = []

    def add(self, item: EvidenceItem) -> EvidenceItem:
        if item.status not in VALID_STATUSES:
            item.status = "skipped"
        if not item.recorded_at:
            item.recorded_at = time.time()
        self._items.append(item)
        return item

    def items(self, commit_sha: str | None = None) -> list[EvidenceItem]:
        if commit_sha is None:
            return list(self._items)
        return [i for i in self._items if i.commit_sha == commit_sha]

    def record_lesson(self, lesson: Lesson) -> Lesson:
        if lesson.verdict_status != "verified":
            raise ValueError(
                "only independently verified lessons may be preserved")
        self._lessons.append(lesson)
        return lesson

    def lessons_for(self, text: str) -> list[Lesson]:
        return [les for les in self._lessons
                if text.lower() in les.failure_signature.lower()]

    def save(self, path) -> bool:
        payload = {
            "evidence": [i.to_dict() for i in self._items],
            "lessons": [les.to_dict() for les in self._lessons],
        }
        return _atomic_write_json(path, payload)

    @classmethod
    def load(cls, path) -> EvidenceStore:
        import json
        from pathlib import Path

        store = cls()
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return store
        if isinstance(raw, dict):
            for row in raw.get("evidence") or []:
                if isinstance(row, dict):
                    store._items.append(evidence_from_dict(row))
            for row in raw.get("lessons") or []:
                if isinstance(row, dict):
                    store._lessons.append(Lesson(**{
                        k: row.get(k, "")
                        for k in Lesson.__dataclass_fields__}))
        return store


def evaluate_store(items, commit_sha: str) -> dict:
    """Classify a candidate commit from its evidence, honestly.

    Returns a dict with per-kind classifications at *this* commit and
    human-readable reasons.  Stale evidence (different SHA) is named,
    never silently counted.
    """
    fresh = [i for i in items if i.commit_sha == commit_sha]
    stale = [i for i in items if i.commit_sha != commit_sha]
    reasons: list[str] = []
    if stale:
        reasons.append(
            f"{len(stale)} evidence item(s) are stale "
            "(recorded against a different commit) and do not prove "
            f"candidate {commit_sha[:12]}")
    by_kind: dict[str, str] = {}
    for item in fresh:
        cls = item.classification().value
        prev = by_kind.get(item.kind)
        rank = {"FAIL": 0, "BLOCKED": 1, "INCONCLUSIVE": 2, "PASS": 3}
        if prev is None or rank[cls] < rank[prev]:
            by_kind[item.kind] = cls
    if any(v == "FAIL" for v in by_kind.values()):
        overall = "FAIL"
    elif any(v == "BLOCKED" for v in by_kind.values()):
        overall = "BLOCKED"
    elif not fresh or any(v == "INCONCLUSIVE" for v in by_kind.values()):
        overall = "INCONCLUSIVE"
        if not fresh:
            reasons.append("no evidence recorded for this candidate commit")
    else:
        overall = "PASS"
    return {"classification": overall, "by_kind": by_kind,
            "fresh": len(fresh), "stale": len(stale), "reasons": reasons}


def reliability_snapshot(store: EvidenceStore, *, commit_sha: str) -> dict:
    """The four-way classification picture for the dashboard/CI matrix."""
    items = store.items(commit_sha)
    counts = {"PASS": 0, "FAIL": 0, "BLOCKED": 0, "INCONCLUSIVE": 0}
    for item in items:
        counts[item.classification().value] += 1
    evaluation = evaluate_store(store.items(), commit_sha)
    return {
        "commit_sha": commit_sha,
        "classification_counts": counts,
        "candidate_state": evaluation["classification"].lower(),
        "by_kind": evaluation["by_kind"],
        "stale_items": evaluation["stale"],
        "lessons": len(store._lessons),
    }
