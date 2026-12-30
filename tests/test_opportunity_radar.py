"""Issue #172 first slice: one finding per failure, however often polled.

A rerun of the same CI failure (new SHA, new timestamp, new line
number) must fingerprint identically and fold into one finding; only
new, above-threshold findings surface; repeats inside the window stay
quiet but counted.
"""

from __future__ import annotations

import unittest

from core.opportunity_radar import Radar, Signal, fingerprint, normalize


def _ci(sha, when, line, score_kw=None):
    kw = dict(impact=0.9, urgency=0.5, confidence=0.9, source="ci")
    kw.update(score_kw or {})
    return Signal(
        kind="ci_failure",
        subject=f"test_login at auth.py:{line}",
        detail=f"head {sha} run {when} AssertionError",
        **kw)


class OpportunityRadarTests(unittest.TestCase):
    def test_reruns_with_new_sha_and_time_dedupe(self):
        a = _ci("abc1234", "2026-12-29T10:00:00Z", 41)
        b = _ci("def5678", "2026-12-29T11:30:00Z", 57)
        self.assertEqual(fingerprint(a), fingerprint(b))

    def test_normalize_strips_volatile_tokens(self):
        out = normalize("Run 550e8400-e29b-41d4-a716-446655440000 at "
                        "2026-12-29 failed at module.py:123")
        self.assertNotIn("550e8400", out)
        self.assertNotIn("2026-12-29", out)
        self.assertTrue(out.endswith("module.py"))

    def test_repeated_polls_surface_once_and_count(self):
        radar = Radar(min_score=0.25, window_s=3600)
        first = radar.ingest([_ci("abc1234", "2026-12-29T10:00:00Z", 41)],
                             now=1000.0)
        second = radar.ingest([_ci("def5678", "2026-12-29T11:00:00Z", 41)],
                              now=2000.0)
        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        (known,) = radar.known()
        self.assertEqual(known.count, 2)

    def test_below_threshold_is_suppressed_but_remembered(self):
        radar = Radar(min_score=0.9)
        weak = Signal(kind="noise", subject="minor thing", impact=0.1,
                      confidence=0.1)
        self.assertEqual(radar.ingest([weak], now=0.0), [])
        self.assertEqual(len(radar.known()), 1)

    def test_distinct_subjects_both_surface_ranked_by_score(self):
        radar = Radar(min_score=0.1)
        low = Signal(kind="stale_pr", subject="PR #1", impact=0.3,
                     confidence=0.5)
        high = Signal(kind="ci_failure", subject="test_x", impact=1.0,
                      urgency=1.0, confidence=1.0)
        fresh = radar.ingest([low, high], now=0.0)
        self.assertEqual([f.subject for f in fresh], ["test_x", "PR #1"])

    def test_finding_resurfaces_once_after_window(self):
        radar = Radar(min_score=0.1, window_s=100)
        sig = _ci("abc1234", "2026-12-29T10:00:00Z", 41)
        self.assertEqual(len(radar.ingest([sig], now=0.0)), 1)
        self.assertEqual(radar.ingest([sig], now=50.0), [])
        again = radar.ingest([sig], now=500.0)
        self.assertEqual(len(again), 1)
        self.assertEqual(again[0].count, 1)   # fresh finding, fresh count

    def test_score_clamps_inputs(self):
        sig = Signal(kind="k", subject="s", impact=5, confidence=2,
                     urgency=-1)
        self.assertEqual(sig.score, 1.0)


if __name__ == "__main__":
    unittest.main()
