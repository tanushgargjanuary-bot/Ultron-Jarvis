"""Symbolic inference engine + need policy (docs/INFERENCE_NEED.md).

Pins: chained derivation with proof traces, variable-binding consistency,
the four verdicts, weakest-link confidence, explicit-negation semantics
(no negation-as-failure surprises), budget truncation honesty, and every
row of the assess_need decision table (contradiction / ambiguity /
coverage gap / thin confidence / sufficient, across tiers).
"""

from __future__ import annotations

import unittest

from ultron_workers.inference import (
    Fact,
    InferenceEngine,
    Rule,
    apply_calibration,
    assess_need,
    assess_need_for_tier_label,
    atom,
    explain,
    parse_tier_label,
    summarize_needs,
)


def _chain_engine(**budgets) -> InferenceEngine:
    rules = [
        Rule("link-to-connected", "connected", ("$w",),
             body=(atom("link_up", "$w"),)),
        Rule("connected-to-online", "online", ("$w",),
             body=(atom("connected", "$w"), atom("service_ok", "$w"))),
    ]
    return InferenceEngine(rules, **budgets)


def _chain_facts() -> list[Fact]:
    return [
        Fact("link_up", ("wan",), source="sensor:link"),
        Fact("service_ok", ("wan",), source="sensor:probe"),
    ]


class DerivationTests(unittest.TestCase):
    def test_chained_derivation_with_proof_trace(self) -> None:
        result = _chain_engine().infer(_chain_facts())
        self.assertEqual(result.verdict("online", ("wan",)), "proved")
        self.assertFalse(result.truncated)
        step = result.proofs[result.find("online", ("wan",)).key]
        self.assertEqual(step.rule_name, "connected-to-online")
        antecedent_labels = {fact.label() for fact in step.antecedents}
        self.assertIn("connected(wan)", antecedent_labels)
        text = explain(result, "online", ("wan",))
        self.assertIn("connected-to-online", text)
        self.assertIn("link_up(wan)", text)
        self.assertIn("sensor:link", text)

    def test_unknown_goal_stays_unknown(self) -> None:
        result = _chain_engine().infer(_chain_facts())
        self.assertEqual(result.verdict("online", ("lan",)), "unknown")
        self.assertEqual(result.verdict("teleport", ("wan",)), "unknown")
        self.assertIsNone(result.confidence_of("online", ("lan",)))

    def test_variable_binding_consistency(self) -> None:
        engine = InferenceEngine([
            Rule("grandparent", "grandparent", ("$x", "$z"),
                 body=(atom("parent", "$x", "$y"), atom("parent", "$y", "$z"))),
        ])
        facts = [Fact("parent", ("a", "b")), Fact("parent", ("b", "c")),
                 Fact("parent", ("a", "c"))]
        result = engine.infer(facts)
        self.assertEqual(result.verdict("grandparent", ("a", "c")), "proved")
        self.assertEqual(result.verdict("grandparent", ("a", "a")), "unknown")

    def test_weakest_link_confidence(self) -> None:
        facts = [Fact("link_up", ("wan",), confidence=0.6),
                 Fact("service_ok", ("wan",), confidence=0.95)]
        result = _chain_engine().infer(facts)
        self.assertEqual(result.confidence_of("online", ("wan",)), 0.6)

    def test_explicit_negation_and_conflict(self) -> None:
        engine = InferenceEngine([
            Rule("ready-from-checks", "ready", ("$x",),
                 body=(atom("checks_pass", "$x"),)),
            Rule("blocked-from-risk", "ready", ("$x",), head_negated=True,
                 body=(atom("risk_flag", "$x"),)),
            Rule("halted-from-not-ready", "halted", ("$x",),
                 body=(atom("ready", "$x", negated=True),)),
        ])
        facts = [Fact("checks_pass", ("job",)), Fact("risk_flag", ("job",))]
        result = engine.infer(facts)
        self.assertEqual(result.verdict("ready", ("job",)), "conflicted")
        self.assertEqual(result.verdict("halted", ("job",)), "proved")
        self.assertEqual(len(result.conflicts), 1)

    def test_no_negation_as_failure(self) -> None:
        # Absence of a negated fact must NOT satisfy a negated body atom:
        # unknown stays unknown, never silently false.
        engine = InferenceEngine([
            Rule("halted", "halted", ("$x",), body=(atom("ready", "$x", negated=True),)),
        ])
        result = engine.infer([Fact("checks_pass", ("job",))])
        self.assertEqual(result.verdict("halted", ("job",)), "unknown")

    def test_axiom_rule_and_duplicate_seed_confidence(self) -> None:
        engine = InferenceEngine([Rule("always-on", "service_up")])
        facts = [Fact("link_up", ("wan",), confidence=0.4),
                 Fact("link_up", ("wan",), confidence=0.9)]
        result = engine.infer(facts)
        self.assertEqual(result.verdict("service_up"), "proved")
        self.assertEqual(result.confidence_of("link_up", ("wan",)), 0.9)

    def test_step_budget_truncates_honestly(self) -> None:
        engine = InferenceEngine(
            [Rule("p-to-q", "q", ("$x",), body=(atom("p", "$x"),))],
            max_steps=2)
        facts = [Fact("p", (f"n{i}",)) for i in range(30)]
        result = engine.infer(facts)
        self.assertTrue(result.truncated)
        self.assertGreater(result.steps_used, 2)

    def test_deep_chain_completes_within_budget(self) -> None:
        # Regression (regressive audit): naive fixpoint re-derivation made
        # a 400-hop chain take 18.5 s. Semi-naive evaluation must complete
        # deep chains with a small step count.
        engine = InferenceEngine([
            Rule("step", "reach", ("$y",),
                 body=(atom("edge", "$x", "$y"), atom("reach", "$x"))),
            Rule("base", "reach", ("$x",), body=(atom("start", "$x"),)),
        ], max_rounds=500)
        facts = [Fact("start", ("n0",))] + [
            Fact("edge", (f"n{i}", f"n{i + 1}")) for i in range(150)]
        result = engine.infer(facts)
        self.assertEqual(result.verdict("reach", ("n150",)), "proved")
        self.assertFalse(result.truncated)
        # Measured 22,802 examinations; bound is ~2x (naive was ~1.7M).
        self.assertLess(result.steps_used, 50_000)

    def test_truncated_unknown_reason_names_truncation(self) -> None:
        engine = InferenceEngine(
            [Rule("c", "connected", ("$w",), body=(atom("link_up", "$w"),))],
            max_steps=0)
        result = engine.infer([Fact("link_up", ("wan",))])
        self.assertTrue(result.truncated)
        need = assess_need(result, "connected", ("wan",), tier=1)
        self.assertEqual(need.route, "llm_backup")
        self.assertIn("truncated", need.reasons[0])

    def test_validation_guards(self) -> None:
        with self.assertRaises(ValueError):
            Fact("p", confidence=1.5)
        with self.assertRaises(ValueError):
            InferenceEngine([Rule("dup", "a"), Rule("dup", "b")])
        with self.assertRaises(ValueError):
            Fact("")


class NeedPolicyTests(unittest.TestCase):
    def test_sensor_facts_are_symbolically_sufficient(self) -> None:
        # The headline case: system senses -> inference, no neural call.
        engine = InferenceEngine([
            Rule("fail-to-degraded", "degraded", (),
                 body=(atom("check_result", "$check", "fail"),)),
        ])
        facts = [
            Fact("check_result", ("disk_space", "fail"), source="sensor:health"),
            Fact("check_result", ("memory_available", "pass"), source="sensor:health"),
        ]
        result = engine.infer(facts)
        self.assertEqual(result.verdict("degraded"), "proved")
        need = assess_need(result, "degraded", tier=1)
        self.assertFalse(need.needed)
        self.assertEqual(need.route, "symbolic_sufficient")

    def test_pi_contradiction_goes_to_human(self) -> None:
        engine = InferenceEngine([
            Rule("yes", "ready", ("$x",), body=(atom("a", "$x"),)),
            Rule("no", "ready", ("$x",), head_negated=True, body=(atom("b", "$x"),)),
        ])
        result = engine.infer([Fact("a", ("j",)), Fact("b", ("j",))])
        need = assess_need(result, "ready", ("j",), tier=0)
        self.assertTrue(need.needed)
        self.assertEqual(need.route, "human_required")
        self.assertIn("contradiction", need.reasons[0])

    def test_coverage_gap_routes_by_tier(self) -> None:
        result = _chain_engine().infer(_chain_facts())
        low = assess_need(result, "online", ("satellite",), tier=1)
        self.assertEqual((low.needed, low.route), (True, "llm_backup"))
        top = assess_need(result, "online", ("satellite",), tier=4)
        self.assertEqual((top.needed, top.route), (True, "human_required"))

    def test_thin_confidence_routes_by_tier(self) -> None:
        facts = [Fact("link_up", ("wan",), confidence=0.6),
                 Fact("service_ok", ("wan",), confidence=0.9)]
        result = _chain_engine().infer(facts)
        mid = assess_need(result, "online", ("wan",), tier=2)   # needs 0.85
        self.assertEqual((mid.needed, mid.route), (True, "llm_backup"))
        high = assess_need(result, "online", ("wan",), tier=3)  # needs 0.95
        self.assertEqual((high.needed, high.route), (True, "human_required"))

    def test_refuted_at_full_confidence_is_sufficient(self) -> None:
        engine = InferenceEngine([
            Rule("blocked", "ready", ("$x",), head_negated=True,
                 body=(atom("risk", "$x"),)),
        ])
        result = engine.infer([Fact("risk", ("j",))])
        need = assess_need(result, "ready", ("j",), tier=2)
        self.assertEqual(need.verdict, "refuted")
        self.assertFalse(need.needed)
        self.assertEqual(need.route, "symbolic_sufficient")

    def test_ambiguity_margin_and_tier(self) -> None:
        facts = [Fact("link_up", ("wan",)), Fact("service_ok", ("wan",))]
        result = _chain_engine().infer(facts)
        rivals = (Fact("route", ("via_wan",), confidence=0.80),
                  Fact("route", ("via_lan",), confidence=0.75))
        elsewhere = assess_need(result, "route", ("via_wan",), tier=2,
                                alternatives=rivals)
        self.assertEqual(elsewhere.route, "human_required")
        low_tier = assess_need(result, "route", ("via_wan",), tier=1,
                               alternatives=rivals)
        self.assertEqual(low_tier.route, "llm_backup")
        # A clear margin disarms the ambiguity branch (falls to coverage).
        clear_margin = assess_need(result, "route", ("via_wan",), tier=2,
                                   alternatives=rivals, ambiguity_margin=0.5)
        self.assertEqual(clear_margin.route, "llm_backup")
        self.assertEqual(clear_margin.verdict, "unknown")
        # Rivals about a different predicate never trigger ambiguity here.
        unrelated = assess_need(result, "online", ("wan",), tier=2,
                                alternatives=rivals)
        self.assertEqual(unrelated.route, "symbolic_sufficient")

    def test_tier_validation(self) -> None:
        result = _chain_engine().infer(_chain_facts())
        for bad in (5, -1, True, "high"):
            with self.assertRaises(ValueError, msg=f"tier={bad!r}"):
                assess_need(result, "online", ("wan",), tier=bad)  # type: ignore[arg-type]

    def test_receipt_shape(self) -> None:
        result = _chain_engine().infer(_chain_facts())
        payload = assess_need(result, "online", ("wan",), tier=1).to_dict()
        self.assertEqual(set(payload), {"needed", "route", "reasons", "verdict",
                                        "confidence", "required_confidence", "tier",
                                        "raw_confidence", "calibrated_confidence"})
        self.assertEqual(payload["confidence"], 1.0)
        self.assertEqual(payload["raw_confidence"], 1.0)
        self.assertIsNone(payload["calibrated_confidence"])
        self.assertEqual(payload["required_confidence"], 0.7)



class TierLabelTests(unittest.TestCase):
    def test_parse_valid_forms(self) -> None:
        self.assertEqual(parse_tier_label("T0"), 0)
        self.assertEqual(parse_tier_label("t4"), 4)
        self.assertEqual(parse_tier_label("3"), 3)
        self.assertEqual(parse_tier_label(2), 2)

    def test_parse_rejects_garbage_closed(self) -> None:
        for bad in ("T5", "high", "", None, True, 5, -1, "T"):
            with self.assertRaises(ValueError, msg=f"label={bad!r}"):
                parse_tier_label(bad)

    def test_label_wrapper_matches_int_tier(self) -> None:
        result = _chain_engine().infer(_chain_facts())
        via_label = assess_need_for_tier_label(
            result, "online", ("wan",), effectuation_tier="T2")
        via_int = assess_need(result, "online", ("wan",), tier=2)
        self.assertEqual(via_label, via_int)
        with self.assertRaises(ValueError):
            assess_need_for_tier_label(
                result, "online", ("wan",), effectuation_tier="whenever")


class CalibrationTests(unittest.TestCase):
    def test_apply_calibration_buckets(self) -> None:
        bins = [(0.5, 0.8, 0.55), (0.8, 1.0, 0.9)]
        self.assertEqual(apply_calibration(0.85, bins), 0.9)
        self.assertEqual(apply_calibration(1.0, bins), 0.9)
        self.assertEqual(apply_calibration(0.3, bins), 0.3)  # below range: unchanged

    def test_apply_calibration_jarvis_bucket_shape(self) -> None:
        buckets = [{"range": "90-100%", "n": 40, "said": 0.95, "was_right": 0.6}]
        self.assertEqual(apply_calibration(0.92, buckets), 0.6)

    def test_apply_calibration_rejects_malformed(self) -> None:
        with self.assertRaises(ValueError):
            apply_calibration(0.9, [{"range": "junk", "was_right": 0.5}])
        with self.assertRaises(ValueError):
            apply_calibration(0.9, [(0.8, 1.0, 1.5)])
        with self.assertRaises(ValueError):
            apply_calibration(1.5, [(0.0, 1.0, 0.5)])

    def test_calibration_can_demote_a_proved_goal(self) -> None:
        # Stated 0.9 would pass T2 (0.85); measured base rate 0.6 must not.
        engine = InferenceEngine([
            Rule("c", "connected", ("$w",), body=(atom("link_up", "$w"),)),
        ])
        result = engine.infer([Fact("link_up", ("wan",), confidence=0.9)])
        plain = assess_need(result, "connected", ("wan",), tier=2)
        self.assertEqual(plain.route, "symbolic_sufficient")
        calibrated = assess_need(
            result, "connected", ("wan",), tier=2,
            calibration_bins=[{"range": "90-100%", "n": 40,
                               "said": 0.95, "was_right": 0.6}])
        self.assertEqual(calibrated.route, "llm_backup")
        self.assertEqual(calibrated.raw_confidence, 0.9)
        self.assertEqual(calibrated.calibrated_confidence, 0.6)
        self.assertIn("calibrated", calibrated.reasons[0])


class SummarizeNeedsTests(unittest.TestCase):
    def test_counts_and_rates(self) -> None:
        result = _chain_engine().infer(_chain_facts())
        assessments = [
            assess_need(result, "online", ("wan",), tier=0),        # sufficient
            assess_need(result, "online", ("mars",), tier=1),       # llm_backup
            assess_need(result, "online", ("mars",), tier=4),       # human_required
        ]
        summary = summarize_needs(assessments)
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["by_route"],
                         {"human_required": 1, "llm_backup": 1,
                          "symbolic_sufficient": 1})
        self.assertEqual(summary["llm_backup_rate"], 0.3333)
        self.assertEqual(summary["human_required_rate"], 0.3333)
        self.assertEqual(summary["by_tier"], {"0": 1, "1": 1, "4": 1})

    def test_empty_summary_is_zeroed(self) -> None:
        summary = summarize_needs([])
        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["llm_backup_rate"], 0.0)
        self.assertEqual(summary["by_route"], {})


class FuzzPropertyTests(unittest.TestCase):
    def test_seeded_random_rule_sets_keep_invariants(self) -> None:
        # Permanent version of the regressive-audit probe: determinism and
        # proof validity must hold on adversarial random rule sets, in CI.
        import random

        rng = random.Random(20261227)
        preds = ["p0", "p1", "p2"]
        consts = ["a", "b"]
        for _trial in range(12):
            rules = []
            for i in range(4):
                head_arg = rng.choice(["$x", "a"])
                body = tuple(
                    atom(rng.choice(preds), rng.choice(["$x", "a", "b"]),
                         negated=rng.random() < 0.2)
                    for _ in range(rng.randrange(1, 3)))
                rules.append(Rule(f"r{i}", rng.choice(preds),
                                  (head_arg,) * rng.choice([0, 1]),
                                  head_negated=rng.random() < 0.2, body=body))
            facts = [Fact(rng.choice(preds), (rng.choice(consts),),
                          confidence=round(rng.random(), 2),
                          negated=rng.random() < 0.2) for _ in range(6)]
            engine = InferenceEngine(rules, max_rounds=16, max_facts=400)
            first = engine.infer(facts)
            second = engine.infer(facts)
            self.assertEqual({f.key for f in first.facts},
                             {f.key for f in second.facts})
            keys = {f.key for f in first.facts}
            for key, step in first.proofs.items():
                self.assertIn(key, keys)
                for antecedent in step.antecedents:
                    self.assertIn(antecedent.key, keys)

if __name__ == "__main__":
    unittest.main()
