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


class Radar:
    """Stateful dedupe + threshold gate over a stream of Signals."""

    def __init__(self, *, min_score: float = 0.25,
                 window_s: float = 24 * 3600.0) -> None:
        self.min_score = float(min_score)
        self.window_s = float(window_s)
        self._known: dict[str, Finding] = {}

    def ingest(self, signals, now: float | None = None) -> list[Finding]:
        """Fold signals in; return only new, above-threshold findings.

        Repeats inside the window update count/last_seen silently.
        A fingerprint unseen for longer than the window surfaces once
        more as a fresh finding. Order: score descending, then subject.
        """
        stamp = time.time() if now is None else float(now)
        fresh: list[Finding] = []
        for signal in signals:
            fp = fingerprint(signal)
            known = self._known.get(fp)
            if known is not None and stamp - known.last_seen <= self.window_s:
                known.count += 1
                known.last_seen = stamp
                known.score = max(known.score, signal.score)
                if signal.source:
                    known.sources.add(signal.source)
                continue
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
        fresh.sort(key=lambda f: (-f.score, f.subject))
        return fresh

    def known(self) -> list[Finding]:
        """Every finding currently remembered, highest score first."""
        return sorted(self._known.values(),
                      key=lambda f: (-f.score, f.subject))
