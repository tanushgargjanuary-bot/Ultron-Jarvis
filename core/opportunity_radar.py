"""Deduplicated opportunity signals: normalize, fingerprint, suppress.

Issue #172's first slice. A proactive assistant that re-surfaces the
same failure on every poll trains its owner to ignore it. This module
is the dedupe core every signal source (exact-head CI failures,
repeated tool failures, health issues, stale PRs) feeds:

* normalize() strips volatile tokens (commit SHAs, timestamps, UUIDs,
  line numbers) so a rerun of the same failure fingerprints identically;
* fingerprint() is a stable sha256 over kind + normalized subject +
  normalized detail;
* Radar.ingest() returns only NEW findings at or above the score
  threshold, ranked; repeats inside the window increment the known
  finding's count instead of surfacing again. After the window, the
  same fingerprint may surface once more (a still-broken thing deserves
  one reminder, not silence forever).

Persistence is part of the core: save_radar/load_radar write the
dedupe memory atomically so a restart does not re-surface every known
finding as new (producers live in core/radar_producers.py).

Signal inventory this core is built for (producers are later slices):
exact-head CI failure/regression, stale or blocked PR, repeated test
failures, repeated tool failures, false-success claims, slow/expensive
routes, broken provider availability, capability gaps, missing
end-to-end proof. Scoring is impact x confidence x (1 + urgency),
each clamped to [0, 1] by the caller-facing Signal fields.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass, field

_SHA = re.compile(r"\b[0-9a-f]{7,40}\b")
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
                   r"[0-9a-f]{4}-[0-9a-f]{12}\b")
_TIME = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[t ]\d{2}:\d{2}(?::\d{2})?"
                   r"(?:\.\d+)?(?:z|[+-]\d{2}:?\d{2})?)?\b")
_LINE_REF = re.compile(r"(?::\d+)+$")

_FINDING_STATUSES = frozenset({"active", "dismissed", "snoozed", "resolved"})


def normalize(text: str) -> str:
    """Strip volatile tokens so reruns of one failure match themselves."""
    out = str(text or "").lower()          # first: regexes assume lowercase
    out = _UUID.sub("<id>", out)
    out = _TIME.sub("<time>", out)
    out = _SHA.sub("<sha>", out)
    out = _LINE_REF.sub("", out.strip())
    return " ".join(out.split())


@dataclass(frozen=True)
class Signal:
    """One observed event from any signal source."""

    kind: str                      # e.g. "ci_failure", "tool_failure"
    subject: str                   # what it is about, e.g. a test id or PR
    detail: str = ""               # evidence summary (no secrets)
    impact: float = 0.5            # 0..1 expected value of acting
    urgency: float = 0.0           # 0..1 time pressure
    confidence: float = 0.5        # 0..1 evidence strength
    source: str = ""

    @property
    def score(self) -> float:
        impact = min(1.0, max(0.0, float(self.impact)))
        confidence = min(1.0, max(0.0, float(self.confidence)))
        urgency = min(1.0, max(0.0, float(self.urgency)))
        return round(impact * confidence * (1.0 + urgency), 6)


MAX_STORED_FINDINGS = 500


def _float_or(value, default: float) -> float:
    """float(value) when parseable, else *default* (bad knobs never lose findings)."""
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _int_or(value, default: int) -> int:
    """int(value) when parseable and non-negative, else *default*."""
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _status_or(value) -> str:
    """A Finding status from stored data; anything unknown reads active."""
    status = str(value or "active")
    return status if status in _FINDING_STATUSES else "active"


def fingerprint(signal: Signal) -> str:
    """Stable identity for a signal across reruns and repolls."""
    payload = "|".join([
        normalize(signal.kind),
        normalize(signal.subject),
        normalize(signal.detail),
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass
class Finding:
    """A deduplicated, surfaceable opportunity."""

    fingerprint: str
    kind: str
    subject: str
    detail: str = ""
    score: float = 0.0
    count: int = 1                 # observations folded into this finding
    first_seen: float = 0.0
    last_seen: float = 0.0
    sources: set = field(default_factory=set)
    # Lifecycle (#172): active findings may surface; dismissed/resolved
    # never surface again while known; snoozed stay quiet until
    # snoozed_until, then surface once as a fresh finding.
    status: str = "active"
    snoozed_until: float = 0.0

    def to_dict(self) -> dict:
        return {
            "fingerprint": self.fingerprint,
            "kind": self.kind,
            "subject": self.subject,
            "detail": self.detail,
            "score": self.score,
            "count": self.count,
            "first_seen": self.first_seen,
            "last_seen": self.last_seen,
            "sources": sorted(self.sources),
            "status": self.status,
            "snoozed_until": self.snoozed_until,
        }

    @classmethod
    def from_dict(cls, row) -> "Finding | None":
        """One finding from stored data, or None when the row is malformed."""
        if not isinstance(row, dict):
            return None
        fp = str(row.get("fingerprint") or "")
        kind = str(row.get("kind") or "")
        subject = str(row.get("subject") or "")
        if not fp or not kind or not subject:
            return None
        try:
            return cls(
                fingerprint=fp, kind=kind, subject=subject,
                detail=str(row.get("detail") or ""),
                score=float(row.get("score") or 0.0),
                count=max(1, int(row.get("count") or 1)),
                first_seen=float(row.get("first_seen") or 0.0),
                last_seen=float(row.get("last_seen") or 0.0),
                sources={str(s) for s in (row.get("sources") or [])},
                status=_status_or(row.get("status")),
                snoozed_until=float(row.get("snoozed_until") or 0.0),
            )
        except (TypeError, ValueError, OverflowError):
            return None


class Radar:
    """Stateful dedupe + threshold gate over a stream of Signals."""

    def __init__(self, *, min_score: float = 0.25,
                 window_s: float = 24 * 3600.0) -> None:
        self.min_score = float(min_score)
        self.window_s = float(window_s)
        self._known: dict[str, Finding] = {}
        # Lifetime counters (#172 metrics): every signal seen, every
        # finding surfaced, every repeat folded silently into a known
        # fingerprint. Persisted with the snapshot.
        self._signals_seen = 0
        self._surfaced = 0
        self._folded = 0

    def ingest(self, signals, now: float | None = None) -> list[Finding]:
        """Fold signals in; return only new, above-threshold findings.

        Repeats inside the window update count/last_seen silently.
        A fingerprint unseen for longer than the window surfaces once
        more as a fresh finding. Order: score descending, then subject.
        """
        stamp = time.time() if now is None else float(now)
        fresh: list[Finding] = []
        for signal in signals:
            self._signals_seen += 1
            fp = fingerprint(signal)
            known = self._known.get(fp)
            if known is not None:
                previous_seen = known.last_seen
                known.count += 1
                known.last_seen = stamp
                known.score = max(known.score, signal.score)
                if signal.source:
                    known.sources.add(signal.source)
                if known.status in ("dismissed", "resolved"):
                    # The owner already answered this fingerprint; a
                    # repeat observation updates the count, never the
                    # surfacing. Suppression lasts while the finding is
                    # known (the store caps by score, as documented).
                    self._folded += 1
                    continue
                snooze_expired = (known.status == "snoozed"
                                  and stamp >= known.snoozed_until)
                if known.status == "snoozed" and not snooze_expired:
                    self._folded += 1
                    continue
                if not snooze_expired \
                        and stamp - previous_seen <= self.window_s:
                    self._folded += 1
                    continue
                # Window lapsed, or a snooze expired: surface once more
                # as a fresh finding (fresh count), exactly like a
                # first sighting. A snooze is the owner's own timer, so
                # its expiry surfaces regardless of the dedupe window.
            finding = Finding(
                fingerprint=fp,
                kind=signal.kind,
                subject=signal.subject,
                detail=signal.detail,
                score=signal.score,
                count=1,
                first_seen=stamp,
                last_seen=stamp,
                sources={signal.source} if signal.source else set(),
            )
            self._known[fp] = finding
            if finding.score >= self.min_score:
                fresh.append(finding)
                self._surfaced += 1
        fresh.sort(key=lambda f: (-f.score, f.subject))
        return fresh

    def known(self) -> list[Finding]:
        """Every finding currently remembered, highest score first."""
        return sorted(self._known.values(),
                      key=lambda f: (-f.score, f.subject))

    # -- lifecycle (#172: one dismissal/snooze mechanism) ---------------------

    def _set_status(self, fp: str, status: str, snoozed_until: float = 0.0) -> bool:
        finding = self._known.get(str(fp or ""))
        if finding is None:
            return False
        finding.status = status
        finding.snoozed_until = float(snoozed_until)
        return True

    def dismiss(self, fp: str) -> bool:
        """The owner rejected this finding: never surface it again while known."""
        return self._set_status(fp, "dismissed")

    def resolve(self, fp: str) -> bool:
        """Mark this finding handled elsewhere: suppressed like a dismissal."""
        return self._set_status(fp, "resolved")

    def snooze(self, fp: str, until: float) -> bool:
        """Quiet this fingerprint until *until* (epoch seconds), then re-surface."""
        return self._set_status(fp, "snoozed", snoozed_until=float(until))

    def metrics(self) -> dict:
        """Alert-quality counters, not raw volume (#172).

        signals_seen/surfaced/folded are lifetime totals; the status
        counts describe what the owner did with what surfaced
        (dismissed = rejected noise, resolved = handled, snoozed =
        deferred). A dismissed-heavy store is a producer problem the
        next tuning round can see.
        """
        counts = {"active": 0, "dismissed": 0, "snoozed": 0, "resolved": 0}
        for finding in self._known.values():
            if finding.status in counts:
                counts[finding.status] += 1
        return {
            "signals_seen": self._signals_seen,
            "surfaced": self._surfaced,
            "folded": self._folded,
            "known": len(self._known),
            "active": counts["active"],
            "dismissed": counts["dismissed"],
            "snoozed": counts["snoozed"],
            "resolved": counts["resolved"],
        }

    def to_dict(self) -> dict:
        """JSON-safe snapshot; findings capped at MAX_STORED_FINDINGS by score."""
        return {
            "min_score": self.min_score,
            "window_s": self.window_s,
            "findings": [f.to_dict() for f in self.known()[:MAX_STORED_FINDINGS]],
            "counters": {
                "signals_seen": self._signals_seen,
                "surfaced": self._surfaced,
                "folded": self._folded,
            },
        }

    @classmethod
    def from_dict(cls, data) -> "Radar":
        """Restore a snapshot; malformed rows are skipped, never fatal."""
        radar = cls()
        if isinstance(data, dict):
            radar.min_score = _float_or(data.get("min_score"), radar.min_score)
            radar.window_s = _float_or(data.get("window_s"), radar.window_s)
            for row in data.get("findings") or []:
                finding = Finding.from_dict(row)
                if finding is not None:
                    radar._known[finding.fingerprint] = finding
            counters = data.get("counters") or {}
            if isinstance(counters, dict):
                radar._signals_seen = _int_or(counters.get("signals_seen"), 0)
                radar._surfaced = _int_or(counters.get("surfaced"), 0)
                radar._folded = _int_or(counters.get("folded"), 0)
        return radar


def save_radar(radar: Radar, path) -> bool:
    """Persist the radar atomically (temp sibling, then replace).

    False when the write failed — the in-memory radar is unaffected
    either way; persistence must never take the loop down with it.
    """
    import json as _json
    import uuid as _uuid
    from pathlib import Path as _Path

    target = _Path(path)
    temp = target.with_name(f".{target.name}.tmp-{_uuid.uuid4().hex[:8]}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(_json.dumps(radar.to_dict()), encoding="utf-8")
        temp.replace(target)
        return True
    except (OSError, TypeError, ValueError):
        return False
    finally:
        temp.unlink(missing_ok=True)


def load_radar(path) -> "Radar | None":
    """The persisted radar, or None when absent/corrupt. Never raises."""
    import json as _json
    from pathlib import Path as _Path

    try:
        data = _json.loads(_Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return Radar.from_dict(data) if isinstance(data, dict) else None
