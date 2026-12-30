"""Issue #172: producers turn raw records into deduplicated Signals.

Pure-function producers over caller-supplied records: repeated tool
failures inside a window, degraded measured routes, stale PRs. The
integration test proves the producer -> Radar.ingest seam: reruns of
the same underlying problem fold into one finding instead of
re-surfacing.
"""

from __future__ import annotations

import unittest

from core.opportunity_radar import Radar
from core.radar_producers import (
    route_degradation_signals,
    stale_pr_signals,
    tool_failure_signals,
)
from core.route_scorecard import RouteStats


class ToolFailureProducerTests(unittest.TestCase):
    def test_repeated_failures_in_window_emit_one_signal(self):
        events = [("read_file", 100.0, "boom"), ("read_file", 200.0, "boom"),
                  ("read_file", 300.0, "nope"), ("peek", 300.0, "once")]
        signals = tool_failure_signals(events, threshold=3, window_s=3600.0)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].kind, "tool_failure")
        self.assertEqual(signals[0].subject, "read_file")
        self.assertIn("3 failures", signals[0].detail)

    def test_below_threshold_is_silent(self):
        events = [("read_file", 100.0), ("read_file", 200.0)]
        self.assertEqual(tool_failure_signals(events, threshold=3), [])

    def test_old_failures_outside_window_do_not_combine(self):
        events = [("read_file", 0.0), ("read_file", 10.0),
                  ("read_file", 100_000.0), ("read_file", 100_010.0)]
        self.assertEqual(
            tool_failure_signals(events, threshold=3, window_s=3600.0), [])

    def test_dict_events_like_failure_trail_rows(self):
        events = [{"where": "tool.read_file", "time": 100.0, "error": "x"},
                  {"tool": "tool.read_file", "ts": 200.0},
                  {"tool": "tool.read_file", "timestamp": 300.0}]
        signals = tool_failure_signals(events, threshold=3)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].subject, "tool.read_file")

    def test_malformed_events_are_skipped_not_fatal(self):
        events = [None, "junk", ("", 1.0), ("ok", "not-a-time"), ("ok", 5.0)]
        self.assertEqual(tool_failure_signals(events, threshold=2), [])


class RouteDegradationProducerTests(unittest.TestCase):
    def _stats(self, attempts, verified):
        stats = RouteStats(purpose="conversation", provider="Groq",
                           model="llama", attempts=attempts,
                           verified=verified, completed=attempts)
        return stats

    def test_low_verified_rate_with_enough_attempts_signals(self):
        signals = route_degradation_signals([self._stats(20, 0)],
                                            min_attempts=10, max_rate_lower=0.5)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].kind, "route_degradation")
        self.assertEqual(signals[0].subject, "Groq/llama")

    def test_too_few_attempts_is_silent(self):
        self.assertEqual(route_degradation_signals([self._stats(3, 0)],
                                                   min_attempts=10), [])

    def test_healthy_route_is_silent(self):
        self.assertEqual(
            route_degradation_signals([self._stats(20, 19)], min_attempts=10), [])


class StalePrProducerTests(unittest.TestCase):
    def test_stale_pr_signals_fresh_ones_do_not(self):
        now = 1_000_000.0
        prs = [{"number": 42, "title": "Fix thing", "updated_at": now - 30 * 86400},
               {"number": 43, "title": "Fresh", "updated_at": now - 3600},
               {"number": 44, "title": "Broken ts", "updated_at": "soon"}]
        signals = stale_pr_signals(prs, now=now, stale_after_s=7 * 86400)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0].subject, "PR #42")
        self.assertIn("30d", signals[0].detail)


class ProducerRadarIntegrationTests(unittest.TestCase):
    def test_rerun_folds_into_one_finding(self):
        radar = Radar(min_score=0.0)
        events = [("read_file", 100.0, "boom")] * 3
        first = radar.ingest(tool_failure_signals(events, threshold=3))
        second = radar.ingest(tool_failure_signals(
            [("read_file", 200.0, "boom")] * 3, threshold=3))
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])  # same problem: not re-surfaced
        self.assertEqual(radar.known()[0].count, 2)


if __name__ == "__main__":
    unittest.main()
