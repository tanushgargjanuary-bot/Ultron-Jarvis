"""Emergency catalogue breadth/uniqueness and the deterministic decision ladder."""

from __future__ import annotations

import unittest

from ultron_workers.emergencies import (
    CATALOGUE,
    CircuitBreaker,
    DecisionKind,
    HealthSignals,
    emergency_by_id,
    evaluate,
)


class CatalogueTests(unittest.TestCase):
    def test_broad_and_unique(self):
        ids = [s.emergency_id for s in CATALOGUE]
        self.assertGreaterEqual(len(ids), 20)
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_entry_fully_specified(self):
        for spec in CATALOGUE:
            self.assertTrue(spec.title, spec.emergency_id)
            self.assertTrue(spec.detection, spec.emergency_id)
            self.assertTrue(spec.automatic_response, spec.emergency_id)
            self.assertTrue(spec.escalate_when, spec.emergency_id)
            self.assertTrue(spec.safe_stop_when, spec.emergency_id)

    def test_lookup(self):
        self.assertIsNotNone(emergency_by_id("ctx_protected_overflow"))
        self.assertIsNone(emergency_by_id("no_such_emergency"))

    def test_previous_gaps_covered(self):
        ids = {s.emergency_id for s in CATALOGUE}
        for expected in (
            "ctx_protected_overflow", "model_missing", "model_corrupt_or_truncated_file",
            "model_wrong_modality", "memory_contention_two_models", "disk_full",
            "sleep_restart_mid_task", "permission_denied", "prompt_injection_from_environment",
            "action_loop_repetition", "partial_completion_unknown_side_effects",
            "ui_shifted_or_popup", "stale_memory_contradiction",
        ):
            self.assertIn(expected, ids)


class DecisionLadderTests(unittest.TestCase):
    def test_nan_measurements_are_not_nominal(self):
        nan = float("nan")
        self.assertEqual(evaluate(HealthSignals(context_ratio=nan)).kind,
                         DecisionKind.SPLIT_TASK)
        unknown = evaluate(HealthSignals(context_ratio=nan, context_known=False))
        self.assertEqual(unknown.kind, DecisionKind.PAUSE_AND_ASK_USER)
        self.assertIn("ctx_unknown_model_limit", unknown.emergency_ids)
        self.assertEqual(evaluate(HealthSignals(free_disk_gb=nan)).kind,
                         DecisionKind.PAUSE_AND_ASK_USER)
        self.assertEqual(evaluate(HealthSignals(free_ram_gb=nan)).kind,
                         DecisionKind.PAUSE_AND_ASK_USER)

    def test_healthy_continues(self):
        self.assertEqual(evaluate(HealthSignals()).kind, DecisionKind.CONTINUE)

    def test_user_interrupt_wins_over_everything(self):
        decision = evaluate(HealthSignals(user_interrupted=True, protected_overflow=True,
                                          consecutive_failures=99))
        self.assertEqual(decision.kind, DecisionKind.SAFE_STOP)
        self.assertIn("user_interrupt_or_change_of_mind", decision.emergency_ids)

    def test_loop_breaks_before_model_restart(self):
        decision = evaluate(HealthSignals(repeated_actions=3, model_alive=False))
        self.assertEqual(decision.kind, DecisionKind.PAUSE_AND_ASK_USER)

    def test_circuit_limit_safe_stop(self):
        decision = evaluate(HealthSignals(consecutive_failures=3, model_alive=True))
        self.assertEqual(decision.kind, DecisionKind.SAFE_STOP)

    def test_protected_overflow_splits_task(self):
        self.assertEqual(evaluate(HealthSignals(protected_overflow=True)).kind,
                         DecisionKind.SPLIT_TASK)
        self.assertEqual(evaluate(HealthSignals(context_ratio=1.0)).kind,
                         DecisionKind.SPLIT_TASK)

    def test_unknown_context_pauses(self):
        self.assertEqual(evaluate(HealthSignals(context_known=False)).kind,
                         DecisionKind.PAUSE_AND_ASK_USER)

    def test_near_full_context_compacts(self):
        self.assertEqual(evaluate(HealthSignals(context_ratio=0.8)).kind,
                         DecisionKind.COMPACT_CONTEXT)

    def test_unknown_side_effects_pause_before_restart(self):
        decision = evaluate(HealthSignals(side_effect_unknown=True, model_alive=False))
        self.assertEqual(decision.kind, DecisionKind.PAUSE_AND_ASK_USER)

    def test_permission_and_modality_pause(self):
        self.assertEqual(evaluate(HealthSignals(permission_denied=True)).kind,
                         DecisionKind.PAUSE_AND_ASK_USER)
        self.assertEqual(evaluate(HealthSignals(modality_ok=False)).kind,
                         DecisionKind.PAUSE_AND_ASK_USER)

    def test_dead_model_restarts_within_budget(self):
        self.assertEqual(evaluate(HealthSignals(model_alive=False)).kind,
                         DecisionKind.RESTART_MODEL)
        self.assertEqual(evaluate(HealthSignals(consecutive_failures=2)).kind,
                         DecisionKind.RESTART_MODEL)

    def test_disk_and_ram_pressure_pause(self):
        self.assertEqual(evaluate(HealthSignals(free_disk_gb=0.2)).kind,
                         DecisionKind.PAUSE_AND_ASK_USER)
        self.assertEqual(evaluate(HealthSignals(free_ram_gb=0.1)).kind,
                         DecisionKind.PAUSE_AND_ASK_USER)

    def test_every_decision_carries_reasons(self):
        for signals in (
            HealthSignals(user_interrupted=True),
            HealthSignals(repeated_actions=5),
            HealthSignals(context_ratio=0.9),
            HealthSignals(model_alive=False),
            HealthSignals(),
        ):
            self.assertTrue(evaluate(signals).reasons)


class CircuitBreakerTests(unittest.TestCase):
    def test_trips_after_limit_and_success_resets(self):
        breaker = CircuitBreaker(limit=3)
        self.assertTrue(breaker.allow_attempt())
        self.assertFalse(breaker.record_failure())
        breaker.record_success()
        self.assertEqual(breaker.consecutive_failures, 0)
        breaker.record_failure()
        breaker.record_failure()
        self.assertTrue(breaker.record_failure())
        self.assertTrue(breaker.tripped)
        self.assertFalse(breaker.allow_attempt())
        breaker.reset()
        self.assertTrue(breaker.allow_attempt())

    def test_invalid_limit_rejected(self):
        with self.assertRaises(ValueError):
            CircuitBreaker(limit=0)


if __name__ == "__main__":
    unittest.main()
