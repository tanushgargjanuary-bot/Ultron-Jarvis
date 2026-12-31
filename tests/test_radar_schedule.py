"""#172: producers adopt persistence — ingest, save, reload, dedupe."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import failures
from core.radar_producers import tool_failure_signals
from core.radar_schedule import (collect_live_signals, dismiss_finding,
                                 run_radar_cycle, snooze_finding)
from core.route_scorecard import RouteOutcome, RouteRecorder


def _degraded_recorder():
    recorder = RouteRecorder()
    for _ in range(12):
        recorder.record(RouteOutcome(
            purpose="chat", provider="p", model="m",
            completed=False, verified=False))
    return recorder


NOW = 1_700_000_000.0
EVENTS = [("flaky_tool", NOW - 10, "boom"),
          ("flaky_tool", NOW - 500, "boom"),
          ("flaky_tool", NOW - 1000, "boom")]


class RadarScheduleTests(unittest.TestCase):

    def test_collect_from_live_recorder_and_events(self):
        signals = collect_live_signals(_degraded_recorder(), EVENTS,
                                       now=NOW)
        kinds = {s.kind for s in signals}
        self.assertIn("route_degradation", kinds)
        self.assertIn("tool_failure", kinds)

    def test_cycle_persists_and_dedupes_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            announced = []
            first = run_radar_cycle(path, _degraded_recorder(), EVENTS,
                                    now=NOW, announce=announced.append)
            self.assertTrue(first["saved"])
            self.assertEqual(first["loaded"], False)
            self.assertGreaterEqual(len(first["new"]), 1)
            self.assertEqual(len(announced), len(first["new"]))

            # Restart: same signals, memory loaded — nothing re-surfaces.
            second = run_radar_cycle(path, _degraded_recorder(), EVENTS,
                                     now=NOW + 60)
            self.assertTrue(second["loaded"])
            self.assertEqual(second["new"], [])

    def test_announce_failure_never_fails_the_cycle(self):
        def boom(_finding):
            raise RuntimeError("player gone")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            report = run_radar_cycle(path, _degraded_recorder(), EVENTS,
                                     now=NOW, announce=boom)
            self.assertTrue(report["saved"])
            self.assertGreaterEqual(len(report["new"]), 1)

    def test_no_live_state_no_findings_but_still_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            report = run_radar_cycle(path, None, (), now=NOW)
            self.assertEqual(report["new"], [])
            self.assertTrue(report["saved"])
            self.assertTrue(path.is_file())

    def test_report_carries_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            report = run_radar_cycle(path, None, EVENTS, now=NOW)
            self.assertEqual(report["metrics"]["surfaced"], 1)
            self.assertEqual(report["metrics"]["signals_seen"], 1)

    def test_dismiss_and_snooze_helpers_persist(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            report = run_radar_cycle(path, None, EVENTS, now=NOW)
            fp = report["new"][0]["fingerprint"]
            self.assertTrue(dismiss_finding(path, fp))
            later = run_radar_cycle(path, None, EVENTS, now=NOW + 900_000)
            self.assertEqual(later["new"], [])   # dismissal survives restart
            self.assertEqual(later["metrics"]["dismissed"], 1)
            self.assertFalse(dismiss_finding(path, "unknown-fingerprint"))

    def test_snooze_helper_defers_then_resurfaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            report = run_radar_cycle(path, None, EVENTS, now=NOW)
            fp = report["new"][0]["fingerprint"]
            self.assertTrue(snooze_finding(path, fp, NOW + 1000))
            quiet = run_radar_cycle(path, None, EVENTS, now=NOW + 500)
            self.assertEqual(quiet["new"], [])
            again = run_radar_cycle(path, None, EVENTS, now=NOW + 2000)
            self.assertEqual(len(again["new"]), 1)

    def test_failure_notes_carry_time_for_the_producers(self):
        failures.clear()
        self.addCleanup(failures.clear)
        for _ in range(3):
            failures.note("some_tool.run", RuntimeError("boom"))
        events = failures.recent(10)
        self.assertTrue(all(isinstance(e.get("time"), float) for e in events))
        signals = tool_failure_signals(events)
        self.assertEqual([s.kind for s in signals], ["tool_failure"])


if __name__ == "__main__":
    unittest.main()
