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

import json
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from core.e2e_capture import _atomic_write_json
from core.evidence_provenance import (
    DEFAULT_TTL_S,
    ProvenanceError,
    sha256_file,
    verify_receipt,
)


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
    # --- provenance (round 44): identity, environment, integrity ---
    evidence_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    execution_id: str = ""
    repo: str = ""                       # exact repository identity
    runner_id: str = ""                  # trusted runner that produced it
    producer_id: str = ""                # logical producer (signed claim)
    command: tuple = ()                  # exact argv that ran
    env_fingerprint: dict = field(default_factory=dict)
    started_at: float = 0.0
    ended_at: float = 0.0
    exit_code: int | None = None
    counts: dict = field(default_factory=dict)  # executed/passed/failed/...
    artifact_hashes: dict = field(default_factory=dict)  # ref -> sha256
    key_id: str = ""
    signature: str = ""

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

    def provenance_payload(self) -> dict:
        """The signed statement: every field except key/signature."""
        return {
            "schema_version": 1,
            "kind": self.kind,
            "subject": self.subject,
            "detail": self.detail,
            "status": self.status,
            "commit_sha": self.commit_sha,
            "recorded_at": self.recorded_at,
            "evidence_refs": list(self.evidence_refs),
            "reproducer": self.reproducer,
            "evidence_id": self.evidence_id,
            "execution_id": self.execution_id,
            "repo": self.repo,
            "runner_id": self.runner_id,
            "producer_id": self.producer_id,
            "command": list(self.command),
            "env_fingerprint": self.env_fingerprint,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "exit_code": self.exit_code,
            "counts": self.counts,
            "artifact_hashes": self.artifact_hashes,
        }

    def to_dict(self) -> dict:
        payload = self.provenance_payload()
        payload["key_id"] = self.key_id
        payload["signature"] = self.signature
        return payload


def _num(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"evidence field {name} is not numeric")
    return float(value)


def _str_dict(value, name):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TypeError(f"evidence field {name} is not an object")
    return value


def _list_field(row, name):
    value = row.get(name) or ()
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"evidence field {name} is not a list")
    return value


def _text_field(row, name, default=""):
    return str(row.get(name) or default)


def _provenance_fields(row) -> dict:
    return {
        "evidence_id": _text_field(row, "evidence_id", uuid.uuid4().hex),
        "execution_id": _text_field(row, "execution_id"),
        "repo": _text_field(row, "repo"),
        "runner_id": _text_field(row, "runner_id"),
        "producer_id": _text_field(row, "producer_id"),
        "command": tuple(str(part) for part in _list_field(row, "command")),
        "env_fingerprint": _str_dict(row.get("env_fingerprint"),
                                     "env_fingerprint"),
        "started_at": _num(row.get("started_at", 0.0), "started_at"),
        "ended_at": _num(row.get("ended_at", 0.0), "ended_at"),
        "exit_code": row.get("exit_code"),
        "counts": _str_dict(row.get("counts"), "counts"),
        "artifact_hashes": _str_dict(row.get("artifact_hashes"),
                                     "artifact_hashes"),
        "key_id": _text_field(row, "key_id"),
        "signature": _text_field(row, "signature"),
    }


def evidence_from_dict(row: dict) -> EvidenceItem:
    """Rebuild an item, raising on malformed rows.

    Missing provenance fields default empty (pre-round-44 stores stay
    readable); wrong types are rejected so the loader can quarantine
    the row instead of trusting a coercion.
    """
    if not isinstance(row, dict):
        raise TypeError("evidence row is not an object")
    status = row.get("status", "skipped")
    if not isinstance(status, str):
        raise TypeError("evidence status is not a string")
    core_fields = {
        "kind": _text_field(row, "kind", "unknown"),
        "subject": _text_field(row, "subject"),
        "detail": _str_dict(row.get("detail"), "detail"),
        "status": status,
        "commit_sha": _text_field(row, "commit_sha"),
        "recorded_at": _num(row.get("recorded_at", 0.0), "recorded_at"),
        "evidence_refs": tuple(_list_field(row, "evidence_refs")),
        "reproducer": _text_field(row, "reproducer"),
    }
    return EvidenceItem(**core_fields, **_provenance_fields(row))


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
    """One candidate's path through the reliability loop.

    Round 44: reaching ``independently_verified`` (and beyond) requires
    a named actor, and that actor must not be the implementer.  A bare
    state transition is no longer sufficient to claim independence.
    """

    sha: str
    candidate_id: str
    implementer_id: str = ""
    state: str = "registered"
    history: list = field(default_factory=list)

    def transition(self, target: str, *, actor: str = "") -> None:
        if target not in LIFECYCLE_ORDER:
            raise ValueError(f"unknown lifecycle state: {target}")
        current = LIFECYCLE_ORDER.index(self.state)
        nxt = LIFECYCLE_ORDER.index(target)
        if nxt != current + 1:
            raise ValueError(
                f"illegal transition {self.state} -> {target}: "
                "states must advance one step at a time")
        if nxt >= LIFECYCLE_ORDER.index("independently_verified"):
            if not actor:
                raise ValueError(
                    "independent verification requires an actor identity")
            if self.implementer_id and actor == self.implementer_id:
                raise ValueError(
                    "the implementer cannot verify their own change")
        self.state = target
        self.history.append((target, time.time(), actor))


class EvidenceStore:
    """In-memory evidence + lessons; persistence via atomic JSON writes."""

    def __init__(self):
        self._items: list[EvidenceItem] = []
        self._lessons: list[Lesson] = []
        self.rejected: list[dict] = []   # quarantined malformed rows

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
        """Load a store, quarantining anything malformed.

        Fail closed: unreadable files and bad rows land in
        ``store.rejected`` with reasons; they never become items and
        can therefore never classify as proof.
        """
        store = cls()
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            store.rejected.append(
                {"reason": f"unreadable evidence store: {error}"})
            return store
        if not isinstance(raw, dict):
            store.rejected.append(
                {"reason": "evidence store is not a JSON object"})
            return store
        for row in raw.get("evidence") or []:
            try:
                store._items.append(evidence_from_dict(row))
            except (ValueError, TypeError) as error:
                store.rejected.append(
                    {"reason": f"malformed evidence row: {error}",
                     "row": repr(row)[:200]})
        for row in raw.get("lessons") or []:
            try:
                store._lessons.append(Lesson(**{
                    k: row.get(k, "")
                    for k in Lesson.__dataclass_fields__}))
            except (TypeError, ValueError) as error:
                store.rejected.append(
                    {"reason": f"malformed lesson row: {error}"})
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


def _signature_problem(item, label, trusted_keys):
    if not item.signature or not item.key_id:
        return f"{label}: missing provenance signature"
    try:
        verify_receipt(item.provenance_payload(), item.key_id,
                       item.signature, trusted_keys)
    except ProvenanceError as error:
        return f"{label}: invalid signature ({error})"
    return ""


def _identity_problems(item, label, expected_repo, trusted_runners,
                       implementer_id):
    problems = []
    if expected_repo and item.repo != expected_repo:
        problems.append(f"{label}: evidence from unrelated repository "
                        f"{item.repo!r} (expected {expected_repo!r})")
    if trusted_runners is not None and item.runner_id not in trusted_runners:
        problems.append(f"{label}: untrusted runner {item.runner_id!r}")
    if implementer_id and item.producer_id == implementer_id:
        problems.append(f"{label}: producer is the implementer — no "
                        "independent verification")
    return problems


def _timing_problems(item, label, moment, max_age_s):
    if not item.ended_at:
        return [f"{label}: missing provenance timestamps"]
    if moment - item.ended_at > max_age_s:
        return [f"{label}: expired attestation"]
    if item.ended_at > moment + 300:
        return [f"{label}: attestation dated in the future"]
    return []


def _executed_problem(item, label):
    if item.status != "passed":
        return []
    executed = item.counts.get("executed")
    if isinstance(executed, int) and executed >= 1:
        return []
    return [f"{label}: passed without proven executed tests"]


def _artifact_problems(item, label):
    problems = []
    for ref, digest in item.artifact_hashes.items():
        ref_path = Path(str(ref))
        if not ref_path.is_file():
            problems.append(f"{label}: artifact missing {ref}")
        elif sha256_file(ref_path) != digest:
            problems.append(f"{label}: artifact modified {ref}")
    return problems


def _item_problems(item, *, expected_repo, trusted_keys, trusted_runners,
                   implementer_id, moment, max_age_s, check_artifacts):
    label = f"{item.kind}/{item.subject}#{item.evidence_id[:8]}"
    problems = []
    sig_problem = _signature_problem(item, label, trusted_keys)
    if sig_problem:
        problems.append(sig_problem)
    problems.extend(_identity_problems(item, label, expected_repo,
                                       trusted_runners, implementer_id))
    problems.extend(_timing_problems(item, label, moment, max_age_s))
    problems.extend(_executed_problem(item, label))
    if check_artifacts:
        problems.extend(_artifact_problems(item, label))
    return problems


def validate_provenance(items, *, expected_repo: str = "",
                        trusted_keys=None, trusted_runners=None,
                        implementer_id: str = "", now: float | None = None,
                        max_age_s: float = DEFAULT_TTL_S,
                        check_artifacts: bool = True) -> tuple:
    """Split *items* into cryptographically valid ones and reasons.

    Rejects: missing/invalid signatures, untrusted keys or runners,
    wrong-repository evidence, implementer-produced evidence (no
    independence), expired or future-dated attestations, passed items
    without a proven executed-test count, and artifacts whose current
    bytes no longer match their signed SHA-256.
    """
    valid: list = []
    reasons: list = []
    moment = time.time() if now is None else now
    for item in items:
        problems = _item_problems(
            item, expected_repo=expected_repo, trusted_keys=trusted_keys,
            trusted_runners=trusted_runners,
            implementer_id=implementer_id, moment=moment,
            max_age_s=max_age_s, check_artifacts=check_artifacts)
        if problems:
            reasons.extend(problems)
        else:
            valid.append(item)
    return valid, reasons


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
        "rejected": len(store.rejected),
    }
