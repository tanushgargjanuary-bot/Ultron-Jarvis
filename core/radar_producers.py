"""Opportunity-radar signal producers: raw events in, Signals out (#172).

core/opportunity_radar.py is the dedupe core; this module is where
observations become Signals. Producers are pure functions over
caller-supplied records — no I/O, no clocks of their own beyond an
explicit `now` — so the same producer runs over live telemetry, a
replay, or a test fixture with identical results:

* tool_failure_signals — one tool failing repeatedly inside a window
  is a capability/health problem worth surfacing once (dedupe folds
  the reruns); accepts (tool, timestamp[, detail]) tuples or dicts
  with tool/time/error keys, e.g. rows shaped like core.failures
  recent() entries;
* route_degradation_signals — a measured route (core.route_scorecard
  RouteStats) whose verified-rate lower bound stays low despite
  enough attempts is spending money without verified success;
* stale_pr_signals — a pull request untouched past the threshold is
  either blocked or forgotten; either way it deserves one surfacing.

Scoring follows the radar contract (impact x confidence x
(1 + urgency), each clamped by Signal.score). Persistence and
surfacing (HUD inbox, #173) consume Radar.ingest() over these.
"""

from __future__ import annotations

from core.opportunity_radar import Signal


def _event_parts(event) -> tuple[str, float, str] | None:
    """(tool, timestamp, detail) from a tuple or dict event, else None."""
    if isinstance(event, dict):
        tool = str(event.get("tool") or event.get("where") or "").strip()
        stamp = event.get("time", event.get("ts", event.get("timestamp")))
        detail = str(event.get("error") or event.get("detail") or "")
    elif isinstance(event, (tuple, list)) and len(event) >= 2:
        tool = str(event[0] or "").strip()
        stamp = event[1]
        detail = str(event[2] or "") if len(event) > 2 else ""
    else:
        return None
    if not tool:
        return None
    try:
        return tool, float(stamp), detail
    except (TypeError, ValueError, OverflowError):
        return None


def tool_failure_signals(events, *, threshold: int = 3,
                         window_s: float = 3600.0) -> list[Signal]:
    """One Signal per tool whose failures repeat inside the trailing window.

    The window is anchored at the tool's latest failure: a tool that
    failed three times this hour surfaces; one failure last week with
    two last month does not. Below threshold, no signal — a single
    failure is noise the dedupe core should never have to fold.
    """
    threshold = max(1, int(threshold))
    by_tool: dict[str, list[tuple[float, str]]] = {}
    for event in events or []:
        parts = _event_parts(event)
        if parts is not None:
            tool, stamp, detail = parts
            by_tool.setdefault(tool, []).append((stamp, detail))
    signals: list[Signal] = []
    for tool in sorted(by_tool):
        rows = sorted(by_tool[tool])
        latest = rows[-1][0]
        recent = [row for row in rows if latest - row[0] <= window_s]
        count = len(recent)
        if count < threshold:
            continue
        detail = recent[-1][1]
        signals.append(Signal(
            kind="tool_failure",
            subject=tool,
            detail=f"{count} failures within {int(window_s)}s"
                   + (f" — latest: {detail[:120]}" if detail else ""),
            impact=0.6,
            urgency=min(1.0, 0.15 * count),
            confidence=min(1.0, 0.4 + 0.15 * (count - threshold + 1)),
            source="tool_failures",
        ))
    return signals


def route_degradation_signals(stats, *, min_attempts: int = 10,
                              max_rate_lower: float = 0.5) -> list[Signal]:
    """One Signal per measured route that rarely verifiably succeeds.

    Uses the Wilson lower bound, so a route is only accused once the
    sample is big enough to mean something (min_attempts) — and then
    only when even the optimistic reading of its verified rate is
    below max_rate_lower.
    """
    signals: list[Signal] = []
    for entry in stats or []:
        attempts = int(getattr(entry, "attempts", 0) or 0)
        if attempts < max(1, int(min_attempts)):
            continue
        rate = float(getattr(entry, "verified_rate_lower", 0.0) or 0.0)
        if rate >= max_rate_lower:
            continue
        provider = str(getattr(entry, "provider", "") or "")
        model = str(getattr(entry, "model", "") or "")
        signals.append(Signal(
            kind="route_degradation",
            subject=f"{provider}/{model}" if model else provider,
            detail=f"verified-rate lower bound {rate:.2f} over {attempts} attempts",
            impact=0.6,
            urgency=0.2,
            confidence=min(1.0, attempts / 50.0),
            source="route_scorecard",
        ))
    signals.sort(key=lambda s: s.subject)
    return signals


def stale_pr_signals(prs, *, now: float, stale_after_s: float = 7 * 86400.0) -> list[Signal]:
    """One Signal per PR untouched longer than stale_after_s.

    Rows are mappings with a number/title and an `updated_at` epoch.
    Rows without a parseable timestamp are skipped, never guessed at.
    """
    signals: list[Signal] = []
    for pr in prs or []:
        if not isinstance(pr, dict):
            continue
        raw = pr.get("updated_at")
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            continue  # no numeric epoch to judge age by — never guessed at
        updated = float(raw)
        age = float(now) - updated
        if age <= stale_after_s:
            continue
        number = pr.get("number")
        title = str(pr.get("title") or "").strip()
        subject = f"PR #{number}" if number is not None else (title or "pull request")
        days = age / 86400.0
        signals.append(Signal(
            kind="stale_pr",
            subject=subject,
            detail=f"no update for {days:.0f}d" + (f" — {title[:80]}" if title else ""),
            impact=0.4,
            urgency=min(1.0, age / (2.0 * stale_after_s)),
            confidence=0.8,
            source="pull_requests",
        ))
    signals.sort(key=lambda s: s.subject)
    return signals
