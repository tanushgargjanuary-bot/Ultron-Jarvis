"""Issue #171: a repair candidate must earn acceptance from evidence.

The gate is fail-closed: no source evidence, no falsifying test, a
guardrail regression, or no measured improvement all reject. The
ledger keeps rejected experiments too — failed hypotheses are
evidence, and acceptance here only means "may proceed to self-change
stages", never "applied".
"""

from __future__ import annotations

import unittest

from custom_jarvis.repair_experiments import (
    Experiment,
    ExperimentLedger,
    evaluate_experiment,
)


def experiment(**over):
    kw = dict(
        experiment_id="exp-1",
        hypothesis="Caching the snapshot halves repeated reads",
        expected_outcome="read latency drops ≥30% with no new failures",
        falsifying_test="tests/test_thing.py::test_reads_are_fresh",
        source_evidence="failure_memory: read_file timed out 12x on 2026-12-30",
        baseline={"latency_s": 1.0, "errors": 12},
        candidate={"latency_s": 0.6, "errors": 12},
        guardrails=("errors",),
    )
    kw.update(over)
    return Experiment(**kw)


class RepairExperimentTests(unittest.TestCase):
    def test_measured_improvement_without_guardrail_regression_accepts(self):
        verdict = evaluate_experiment(experiment())
        self.assertTrue(verdict.accepted, verdict.reasons)

    def test_no_evidence_rejects(self):
        verdict = evaluate_experiment(experiment(source_evidence=""))
        self.assertFalse(verdict.accepted)
        self.assertTrue(any("evidence" in r for r in verdict.reasons))

    def test_no_falsifying_test_rejects(self):
        verdict = evaluate_experiment(experiment(falsifying_test=""))
        self.assertFalse(verdict.accepted)

    def test_no_hypothesis_rejects(self):
        verdict = evaluate_experiment(experiment(hypothesis=""))
        self.assertFalse(verdict.accepted)

    def test_guardrail_regression_rejects_even_with_improvement(self):
        verdict = evaluate_experiment(
            experiment(candidate={"latency_s": 0.5, "errors": 13}))
        self.assertFalse(verdict.accepted)
        self.assertTrue(any("guardrail regressed: errors" in r
                            for r in verdict.reasons))

    def test_guardrail_within_tolerance_passes(self):
        verdict = evaluate_experiment(
            experiment(candidate={"latency_s": 0.5, "errors": 13},
                       tolerance={"errors": 1}))
        self.assertTrue(verdict.accepted, verdict.reasons)

    def test_no_improvement_rejects(self):
        verdict = evaluate_experiment(experiment(
            candidate={"latency_s": 1.0, "errors": 12}))
        self.assertFalse(verdict.accepted)
        self.assertTrue(any("no measured improvement" in r
                            for r in verdict.reasons))

    def test_higher_is_better_direction(self):
        verdict = evaluate_experiment(
            experiment(baseline={"success_rate": 0.8, "errors": 2},
                       candidate={"success_rate": 0.9, "errors": 2}),
            directions={"success_rate": "higher"})
        self.assertTrue(verdict.accepted, verdict.reasons)

    def test_ledger_records_both_verdicts_and_round_trips(self):
        ledger = ExperimentLedger()
        ledger.judge_and_record(experiment())
        ledger.judge_and_record(experiment(
            experiment_id="exp-2", candidate={"latency_s": 2.0, "errors": 99}))
        summary = ledger.summary()
        self.assertEqual(summary, {"total": 2, "accepted": 1, "rejected": 1})
        restored = ExperimentLedger.from_dict(ledger.to_dict())
        self.assertEqual(restored.summary(), summary)
        self.assertEqual(restored.records()[0]["experiment_id"], "exp-1")

    def test_from_dict_tolerates_garbage(self):
        self.assertEqual(ExperimentLedger.from_dict(None).summary()["total"], 0)
        self.assertEqual(
            ExperimentLedger.from_dict({"records": ["junk"]}).summary()["total"], 0)


if __name__ == "__main__":
    unittest.main()
