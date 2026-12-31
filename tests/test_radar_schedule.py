"""#172: producers adopt persistence — ingest, save, reload, dedupe."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.radar_schedule import collect_live_signals, run_radar_cycle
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


if __name__ == "__main__":
    unittest.main()
