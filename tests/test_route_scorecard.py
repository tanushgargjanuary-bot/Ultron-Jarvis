"""Issue #167 first slice: measured cost per verified success.

The scorecard must never let an unmeasured route outrank a measured
one, never call a merely-completed attempt verified, and never read a
small sample as certainty (Wilson lower bound). Ranking is by cost
per verified success — the metric #167 defines.
"""

from __future__ import annotations

import unittest

from core.route_scorecard import RouteOutcome, rank, render_markdown, summarise


def _run(provider, model, *, verified, completed, attempts,
         cost_each=0.01, latency_each=2.0, purpose="conversation"):
    return [RouteOutcome(purpose=purpose, provider=provider, model=model,
                         verified=verified, completed=completed,
                         latency_s=latency_each, cost_usd=cost_each,
                         tokens=100)
            for _ in range(attempts)]


class RouteScorecardTests(unittest.TestCase):
    def test_summarise_aggregates_per_route(self):
        outcomes = (_run("cheap", "m1", verified=True, completed=True, attempts=4)
                    + _run("cheap", "m1", verified=False, completed=True, attempts=2)
                    + _run("cheap", "m1", verified=False, completed=False, attempts=1))
        (stats,) = summarise(outcomes)
        self.assertEqual((stats.attempts, stats.verified, stats.completed),
                         (7, 4, 6))
        self.assertAlmostEqual(stats.cost_per_verified_usd, 0.07 / 4)
        self.assertAlmostEqual(stats.mean_latency_s, 2.0)

    def test_cost_per_verified_is_none_without_verified_success(self):
        (stats,) = summarise(_run("new", "m", verified=False, completed=True,
                                  attempts=5))
        self.assertIsNone(stats.cost_per_verified_usd)
        self.assertIsNone(stats.latency_per_verified_s)

    def test_small_sample_never_reads_as_certainty(self):
        (stats,) = summarise(_run("p", "m", verified=True, completed=True,
                                  attempts=3))
        self.assertLess(stats.verified_rate_lower, 1.0)
        self.assertGreater(stats.verified_rate_lower, 0.3)

    def test_rank_orders_by_cost_per_verified(self):
        outcomes = (_run("pricey", "m", verified=True, completed=True,
                         attempts=10, cost_each=0.10)
                    + _run("cheap", "m", verified=True, completed=True,
                           attempts=10, cost_each=0.01)
                    + _run("cheap", "m", verified=False, completed=True,
                           attempts=10, cost_each=0.01))
        ranked, insufficient = rank(summarise(outcomes), "conversation")
        self.assertEqual([s.provider for s in ranked], ["cheap", "pricey"])
        self.assertEqual(insufficient, [])

    def test_unmeasured_route_never_outranks_measured(self):
        outcomes = (_run("measured", "m", verified=True, completed=True,
                         attempts=6, cost_each=0.50)
                    + _run("unmeasured", "m", verified=True, completed=True,
                           attempts=1, cost_each=0.0001))
        ranked, insufficient = rank(summarise(outcomes), "conversation",
                                    min_verified=3)
        self.assertEqual([s.provider for s in ranked], ["measured"])
        self.assertEqual([s.provider for s in insufficient], ["unmeasured"])

    def test_rank_is_scoped_to_purpose(self):
        outcomes = (_run("a", "m", verified=True, completed=True, attempts=5)
                    + _run("b", "m", verified=True, completed=True, attempts=5,
                           purpose="critic"))
        ranked, _ = rank(summarise(outcomes), "critic")
        self.assertEqual([s.provider for s in ranked], ["b"])

    def test_completed_is_not_verified(self):
        (stats,) = summarise(_run("p", "m", verified=False, completed=True,
                                  attempts=10))
        self.assertEqual(stats.verified, 0)
        self.assertEqual(stats.completed, 10)

    def test_render_markdown_has_every_route(self):
        table = render_markdown(summarise(
            _run("prov", "model-x", verified=True, completed=True, attempts=4)))
        self.assertIn("prov/model-x", table)
        self.assertIn("conversation", table)


class RecorderWindowMarkingTests(unittest.TestCase):
    """Issue #167: a verified task credits exactly its serving attempts."""

    def _recorder(self):
        from core.route_scorecard import RouteRecorder

        recorder = RouteRecorder()
        recorder.record(RouteOutcome("conversation", "Groq", "m",
                                     completed=True, recorded_at=100.0))
        recorder.record(RouteOutcome("conversation", "Groq", "m",
                                     completed=True, recorded_at=150.0))
        recorder.record(RouteOutcome("conversation", "Groq", "m",
                                     completed=False, recorded_at=120.0))
        recorder.record(RouteOutcome("sidecar", "Groq", "m",
                                     completed=True, recorded_at=120.0))
        recorder.record(RouteOutcome("conversation", "Groq", "m",
                                     completed=True, recorded_at=900.0))
        return recorder

    def test_marks_only_completed_in_window_for_purpose(self):
        recorder = self._recorder()
        upgraded = recorder.mark_verified_window(100.0, 200.0,
                                                 purpose="conversation")
        self.assertEqual(upgraded, 2)
        (stats,) = [s for s in recorder.summarise()
                    if s.purpose == "conversation"]
        self.assertEqual(stats.verified, 2)
        self.assertEqual(stats.attempts, 4)

    def test_window_without_purpose_marks_all_purposes(self):
        recorder = self._recorder()
        self.assertEqual(recorder.mark_verified_window(0.0, 200.0), 3)

    def test_empty_window_marks_nothing(self):
        recorder = self._recorder()
        self.assertEqual(recorder.mark_verified_window(500.0, 600.0), 0)


if __name__ == "__main__":
    unittest.main()
