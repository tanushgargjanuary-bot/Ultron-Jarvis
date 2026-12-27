"""Retry-shape compiler: class-driven shapes, exhaustion, cheap-first order.

Every error class gets an exact-shape assertion; the never-retry classes
must stay never-retry (that is the money/loop protection), and the
cheap-first ordering must be deterministic and non-mutating.
"""

from __future__ import annotations

import unittest

from ultron_workers.retry_shapes import (
    compile_retry_shape,
    order_cheap_first,
    should_retry,
)


class CompileShapeTests(unittest.TestCase):
    def test_transient_shapes_retry_bounded(self) -> None:
        for kind in ("timeout", "network", "server_error"):
            shape = compile_retry_shape(kind)
            self.assertEqual(shape.action, "retry", kind)
            self.assertEqual(shape.max_attempts, 3, kind)
            self.assertTrue(shape.jitter, kind)
            self.assertTrue(shape.reason, kind)

    def test_rate_limit_and_quota_are_gentler(self) -> None:
        for kind in ("rate_limit", "quota"):
            shape = compile_retry_shape(kind)
            self.assertEqual(shape.action, "retry", kind)
            self.assertEqual(shape.max_attempts, 2, kind)
            self.assertGreaterEqual(shape.base_delay_s, 2.0, kind)

    def test_auth_and_invalid_request_never_retry_identical(self) -> None:
        for kind in ("auth", "invalid_request"):
            shape = compile_retry_shape(kind)
            self.assertEqual(shape.action, "fix_first", kind)
            self.assertEqual(shape.max_attempts, 0, kind)
            self.assertFalse(should_retry(shape, 0), kind)

    def test_permanent_gives_up(self) -> None:
        for kind in ("permanent", "not_found"):
            self.assertEqual(compile_retry_shape(kind).action, "give_up", kind)

    def test_unknown_class_is_conservative(self) -> None:
        shape = compile_retry_shape("something_new")
        self.assertEqual(shape.action, "retry")
        self.assertEqual(shape.max_attempts, 2)
        self.assertIn("unknown", shape.reason)

    def test_exhaustion_flips_to_give_up_with_reason(self) -> None:
        shape = compile_retry_shape("timeout", attempt=3)
        self.assertEqual(shape.action, "give_up")
        self.assertIn("exhausted", shape.reason)
        self.assertFalse(should_retry(shape, 3))
        self.assertTrue(should_retry(compile_retry_shape("timeout", attempt=2), 2))

    def test_http_status_aliases_classify_named(self) -> None:
        # Regression (regressive audit): raw statuses must not fall into
        # the unknown bucket and pointlessly retry a permanent failure.
        self.assertEqual(compile_retry_shape("404").action, "give_up")
        self.assertEqual(compile_retry_shape("http_404").action, "give_up")
        self.assertEqual(compile_retry_shape("403").action, "fix_first")
        self.assertEqual(compile_retry_shape("429").max_attempts, 2)
        self.assertEqual(compile_retry_shape("http_503").action, "retry")
        self.assertEqual(compile_retry_shape("validation").action, "fix_first")

    def test_kind_normalisation_and_attempt_guard(self) -> None:
        self.assertEqual(compile_retry_shape("  TIMEOUT ").action, "retry")
        self.assertEqual(compile_retry_shape("").action, "retry")  # unknown bucket
        with self.assertRaises(ValueError):
            compile_retry_shape("timeout", attempt=-1)

    def test_shape_dict_is_the_receipt(self) -> None:
        payload = compile_retry_shape("auth").to_dict()
        self.assertEqual(set(payload), {"action", "max_attempts", "base_delay_s",
                                        "backoff", "jitter", "reason"})
        self.assertIn("cannot succeed", payload["reason"])


class CheapFirstTests(unittest.TestCase):
    def test_tier_then_latency_then_name(self) -> None:
        candidates = [
            {"name": "cloud-premium", "cost_tier": "premium", "latency_ms": 10},
            {"name": "local-slow", "cost_tier": "local", "latency_ms": 900},
            {"name": "local-fast", "cost_tier": "local", "latency_ms": 50},
            {"name": "cached", "cost_tier": "free"},
            {"name": "metered", "cost_tier": "metered", "latency_ms": 5},
        ]
        ordered = order_cheap_first(candidates)
        self.assertEqual([c["name"] for c in ordered],
                         ["cached", "local-fast", "local-slow", "metered", "cloud-premium"])

    def test_unknown_tier_and_missing_latency_sort_last_in_tier(self) -> None:
        candidates = [
            {"name": "mystery", "cost_tier": "???"},
            {"name": "metered", "cost_tier": "metered", "latency_ms": 1},
        ]
        ordered = order_cheap_first(candidates)
        self.assertEqual([c["name"] for c in ordered], ["metered", "mystery"])

    def test_input_not_mutated(self) -> None:
        candidates = [{"name": "b", "cost_tier": "premium"},
                      {"name": "a", "cost_tier": "free"}]
        snapshot = [dict(c) for c in candidates]
        order_cheap_first(candidates)
        self.assertEqual(candidates, snapshot)


if __name__ == "__main__":
    unittest.main()
