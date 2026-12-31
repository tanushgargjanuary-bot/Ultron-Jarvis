"""#167: route choice prefers measured cost per VERIFIED success.

Measurement reorders only routes that consent/quota already allowed:
a measured-cheap route never overrides a consent gate, insufficient
evidence keeps configured order, and a missing/broken scorecard falls
back to configured order unchanged.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.route_scorecard import RouteOutcome, RouteRecorder
from core.routing import (
    Fallback,
    Provider,
    Purpose,
    Route,
    RoutingTable,
)


def _table(*, scorecard=None, allow_paid=False):
    table = RoutingTable(
        allow_paid_fallback=allow_paid, scorecard=scorecard)
    table.add_provider(Provider("Pricey"))
    table.add_provider(Provider("Cheap"))
    table.add_provider(Provider("PaidCo", paid=True))
    table.set_route(Purpose.CONVERSATION, "Pricey", "big")
    table.fallbacks = [Fallback(Route("Cheap", "small")),
                       Fallback(Route("PaidCo", "pro"))]
    return table


def _record(recorder, provider, model, *, verified, cost, n=4):
    for _ in range(n):
        recorder.record(RouteOutcome(
            purpose="conversation", provider=provider, model=model,
            verified=verified, completed=True, cost_usd=cost, latency_s=0.1))


class MeasuredRoutingTests(unittest.TestCase):

    def test_measured_cheap_verified_wins_over_configured_primary(self):
        recorder = RouteRecorder()
        _record(recorder, "Cheap", "small", verified=True, cost=0.01)
        _record(recorder, "Pricey", "big", verified=True, cost=0.50)
        table = _table(scorecard=recorder, allow_paid=True)
        chosen = table.choose(Purpose.CONVERSATION)
        self.assertEqual((chosen.provider, chosen.model), ("Cheap", "small"))

    def test_consent_gate_beats_measurement(self):
        # PaidCo is measured cheapest+verified, but paid fallback is not
        # allowed: it must not even be a candidate.
        recorder = RouteRecorder()
        _record(recorder, "PaidCo", "pro", verified=True, cost=0.001)
        table = _table(scorecard=recorder, allow_paid=False)
        chosen = table.choose(Purpose.CONVERSATION)
        self.assertEqual(chosen.provider, "Pricey")  # configured primary
        self.assertNotIn("PaidCo",
                         [r.provider for r in table.candidates("conversation")])

    def test_insufficient_verified_evidence_keeps_configured_order(self):
        recorder = RouteRecorder()
        _record(recorder, "Cheap", "small", verified=True, cost=0.01, n=1)
        table = _table(scorecard=recorder, allow_paid=True)
        self.assertEqual(table.scorecard_min_verified, 3)
        self.assertEqual(table.choose("conversation").provider, "Pricey")

    def test_unverified_successes_do_not_count(self):
        recorder = RouteRecorder()
        _record(recorder, "Cheap", "small", verified=False, cost=0.01, n=9)
        table = _table(scorecard=recorder, allow_paid=True)
        self.assertEqual(table.choose("conversation").provider, "Pricey")

    def test_no_scorecard_keeps_configured_order(self):
        table = _table(scorecard=None, allow_paid=True)
        self.assertEqual(table.choose("conversation").provider, "Pricey")

    def test_broken_scorecard_falls_back_to_configured_order(self):
        class Broken:
            def summarise(self):
                raise RuntimeError("gone")

        table = _table(scorecard=Broken(), allow_paid=True)
        self.assertEqual(table.choose("conversation").provider, "Pricey")

    def test_ranked_order_among_measured_routes(self):
        recorder = RouteRecorder()
        _record(recorder, "PaidCo", "pro", verified=True, cost=0.001)
        _record(recorder, "Cheap", "small", verified=True, cost=0.01)
        _record(recorder, "Pricey", "big", verified=True, cost=0.50)
        table = _table(scorecard=recorder, allow_paid=True)
        order = [r.provider for r in
                 table._measured_first(table.candidates("conversation"),
                                       "conversation")]
        self.assertEqual(order, ["PaidCo", "Cheap", "Pricey"])


if __name__ == "__main__":
    unittest.main()
