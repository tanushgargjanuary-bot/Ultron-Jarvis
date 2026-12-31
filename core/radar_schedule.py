"""Producers -> Radar -> disk: the opportunity radar on a schedule (#172).

`collect_live_signals` turns what the running process already knows
into Signals through the existing producers (route degradation from
the live recorder's summarised stats; repeated tool failures from
caller-supplied failure events). `run_radar_cycle` ingests them into
a Radar loaded from disk, persists the dedupe memory back, and
returns only NEW findings — a restart must never re-surface what was
already surfaced. All failure is silent-by-design at the edges but
never silent in the result: a cycle that could not load or save says
so in its report instead of pretending nothing happened.
"""

from __future__ import annotations

import time
from pathlib import Path

from core import failures
from core.opportunity_radar import Radar, load_radar, save_radar
from core.radar_producers import route_degradation_signals, tool_failure_signals

# Where dedupe memory lives beside the other per-user state.
RADAR_PATH = Path.home() / ".jarvis" / "radar.json"


def collect_live_signals(recorder=None, failure_events=(), *,
                         now: float | None = None) -> list:
    """Signals from live process state, via the existing producers."""
    stamp = time.time() if now is None else float(now)
    signals = []
    if recorder is not None:
        try:
            stats = recorder.summarise()
        except Exception:  # noqa: BLE001 - a broken recorder must not break the cycle
            stats = []
        signals.extend(route_degradation_signals(stats))
    signals.extend(_tool_failures(failure_events, stamp))
    return signals


def _tool_failures(events, now):
    # tool_failure_signals anchors its window at the latest failure, so
    # no `now` is needed; events carry their own timestamps.
    return tool_failure_signals(events)


def run_radar_cycle(radar_path=RADAR_PATH, recorder=None,
                    failure_events=(), *, now: float | None = None,
                    announce=None) -> dict:
    """One ingest->persist cycle. Returns a report dict.

    report: {"loaded": bool, "saved": bool, "new": [finding dicts],
             "signals": int, "metrics": radar.metrics() snapshot}
    `announce(finding)` is called once per NEW finding (the surfacing
    hook — player/voice/log); its failures never fail the cycle.
    """
    stamp = time.time() if now is None else float(now)
    radar = load_radar(radar_path)
    loaded = radar is not None
    if radar is None:
        radar = Radar()
    signals = collect_live_signals(recorder, failure_events, now=stamp)
    fresh = radar.ingest(signals, now=stamp)
    saved = save_radar(radar, radar_path)
    if announce is not None:
        for finding in fresh:
            try:
                announce(finding)
            except Exception as exc:  # noqa: BLE001 - surfacing must not fail the cycle
                failures.note("radar.announce", exc)
    return {
        "loaded": loaded,
        "saved": saved,
        "signals": len(signals),
        "metrics": radar.metrics(),
        "new": [f.to_dict() if hasattr(f, "to_dict") else {
            "fingerprint": f.fingerprint, "kind": f.kind,
            "subject": f.subject, "detail": f.detail, "score": f.score,
        } for f in fresh],
    }


def _lifecycle(radar_path, fingerprint, verb, *args) -> bool:
    """Load the persisted radar, apply one lifecycle verb, save it back.

    False when the fingerprint is unknown or the store cannot be
    loaded/saved — the caller (inbox dismissal, a CLI) hears the
    honest answer instead of a pretend success.
    """
    radar = load_radar(radar_path)
    if radar is None:
        return False
    if not getattr(radar, verb)(fingerprint, *args):
        return False
    return save_radar(radar, radar_path)


def dismiss_finding(radar_path, fingerprint) -> bool:
    """Owner rejected this finding: it never surfaces again while known."""
    return _lifecycle(radar_path, fingerprint, "dismiss")


def resolve_finding(radar_path, fingerprint) -> bool:
    """Finding handled elsewhere: suppressed like a dismissal."""
    return _lifecycle(radar_path, fingerprint, "resolve")


def snooze_finding(radar_path, fingerprint, until: float) -> bool:
    """Quiet this fingerprint until *until* (epoch seconds), then re-surface."""
    return _lifecycle(radar_path, fingerprint, "snooze", float(until))
