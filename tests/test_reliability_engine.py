"""Autonomous Reliability OS: evidence engine and learning-loop contracts.

These tests pin the verbatim honesty rules from the mission brief:
``skipped`` never counts as passing, stale CI never proves a newer commit,
model confidence is never proof, and only an independently verified
candidate may be approved.  The defect seeded by the vertical-slice demo
is caught by the verification engine; the fix passes it; an insufficiently
verified candidate is refused approval.
"""

import unittest

from core.evidence_provenance import EvidenceSigner
from core.reliability import (
    Classification,
    EvidenceItem,
    EvidenceStore,
    Lesson,
    Lifecycle,
    reliability_snapshot,
)
from custom_jarvis.reliability_engine import (
    Target,
    TestRunResult,
    analyze_target,
    evaluate_candidate,
    run_verification,
)


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.store = EvidenceStore()
        self.signer = EvidenceSigner.from_seed(
            b"\x03" * 32, producer_id="independent-runner",
            runner_id="runner-test")
        self.group_kw = {
            "implementer_id": "impl-1",
            "trusted_keys": {self.signer.key_id: self.signer.public_bytes},
            "trusted_runners": {"runner-test"}, "now": 200.0}
        self.mutants = {
            "core/e2e_capture.py": (
                "def record_result(", "def record_result_disabled(",
            ),
        }

    def sign(self, item, producer_id=None):
        item.ended_at = item.ended_at or max(item.recorded_at, 100.0)
        item.started_at = item.started_at or item.ended_at - 10.0
        if item.status == "passed" and not item.counts:
            item.counts = {"executed": 3, "passed": 3, "failed": 0,
                           "skipped": 0, "blocked": 0}
        self.signer.sign_item(item, producer_id=producer_id)
        return item

    def seed_mutant(self, item, status="passed", sha="a" * 40):
        item.status = status
        item.commit_sha = sha
        return item

    def evidence(self, **kw):
        base = {
            "kind": "mutation", "subject": "core/evidence.py",
            "detail": {"mutant": "record_result rename"},
            "commit_sha": "a" * 40, "recorded_at": 100.0,
        }
        base.update(kw)
        return EvidenceItem(**base)


class ClassificationTests(StoreTestCase):
    def test_skipped_is_never_passing(self):
        item = self.evidence(status="skipped")
        self.assertEqual(item.classification(), Classification.INCONCLUSIVE)

    def test_fresh_passing_evidence_passes(self):
        item = self.seed_mutant(self.evidence())
        self.assertEqual(item.classification(), Classification.PASS)

    def test_failed_evidence_fails(self):
        item = self.evidence(status="failed")
        self.assertEqual(item.classification(), Classification.FAIL)

    def test_evidence_for_older_commit_is_not_proof(self):
        fresh = self.seed_mutant(self.evidence(), sha="b" * 40)
        old = self.evidence(status="passed", commit_sha="a" * 40)
        decision = evaluate_candidate(
            "b" * 40, [self.sign(fresh), self.sign(old)],
            candidate_id="cand-1", category="doc", **self.group_kw)
        self.assertEqual(decision["classification"],
                         Classification.PASS.value)
        stale_only = evaluate_candidate(
            "b" * 40, [old], candidate_id="c2", category="doc",
            **self.group_kw)
        self.assertEqual(stale_only["classification"],
                         Classification.INCONCLUSIVE.value)
        self.assertTrue(any("stale" in reason
                            for reason in stale_only["reasons"]))

    def test_blocked_when_gates_cannot_run(self):
        item = self.evidence(status="blocked",
                             detail={"reason": "environment unavailable"})
        self.assertEqual(item.classification(), Classification.BLOCKED)

    def test_insufficiently_verified_candidate_is_refused(self):
        item = self.seed_mutant(self.evidence(), sha="b" * 40)
        decision = evaluate_candidate(
            "b" * 40, [self.sign(item)], candidate_id="cand-x",
            required_kinds=("mutation", "invariant"),
            **self.group_kw)
        self.assertEqual(decision["classification"],
                         Classification.INCONCLUSIVE.value)
        self.assertFalse(decision["approved"])
        self.assertTrue(any("mutation" in reason or "invariant" in reason
                            for reason in decision["reasons"]))

    def test_confidence_is_never_proof(self):
        item = self.evidence(status="skipped", commit_sha="a" * 40,
                             detail={"confidence": 0.99})
        self.assertNotIn("confidence", item.to_dict()["detail"]
                         if isinstance(item.to_dict().get("detail"), dict)
                         else {})
        decision = evaluate_candidate("a" * 40, [item], candidate_id="c3",
                                      **self.group_kw)
        self.assertEqual(decision["classification"],
                         Classification.INCONCLUSIVE.value)


class VerificationEngineTests(StoreTestCase):
    def test_seeded_mutant_is_detected_and_fix_passes(self):
        """The vertical-slice demo's core mechanics (mission acceptance iv-v)."""
        sha = "a" * 40

        def suite(tree):
            # The mutated copy lives in a temp dir; the real tree passes.
            return TestRunResult(
                ok="reliability-mutant" not in str(tree), executed=3)

        detected = run_verification(
            store=self.store, commit_sha=sha,
            mutants=self.mutants, run_tests=suite, signer=self.signer,
            producer_id="independent-runner",
        )
        self.assertTrue(detected["killed"])
        unchanged = run_verification(
            store=EvidenceStore(), commit_sha=sha,
            mutants={},
            run_tests=lambda tree: TestRunResult(ok=True, executed=3),
            signer=self.signer, producer_id="independent-runner",
        )
        # An empty mutation set proves nothing (round 44).
        self.assertFalse(unchanged["ready"])
        self.assertTrue(unchanged["inconclusive"])
        gw = dict(self.group_kw, now=None)
        decision = evaluate_candidate(
            sha, self.store.items(), candidate_id="cand-fix", **gw)
        self.assertEqual(decision["classification"],
                         Classification.PASS.value)
        self.assertTrue(decision["approved"])

    def test_uncaught_mutant_fails_the_candidate(self):
        sha = "a" * 40
        result = run_verification(
            store=self.store, commit_sha=sha,
            mutants=self.mutants,
            run_tests=lambda tree: TestRunResult(ok=False, executed=2),
            signer=self.signer, producer_id="independent-runner",
        )
        self.assertFalse(result["killed"])
        gw = dict(self.group_kw, now=None)
        decision = evaluate_candidate(
            sha, self.store.items(), candidate_id="cand-bad", **gw)
        self.assertEqual(decision["classification"],
                         Classification.FAIL.value)
        self.assertFalse(decision["approved"])

    def test_analyze_target_recommends_cheap_first(self):
        target = Target(repo="Ultron-Jarvis", commit_sha="a" * 40,
                        surface=("core/evidence.py",))
        plan = analyze_target(target)
        self.assertGreaterEqual(len(plan), 3)
        techniques = [row["technique"] for row in plan]
        self.assertEqual(techniques[0], "mutation")
        self.assertIn("contract", techniques)
        costs = [row["relative_cost"] for row in plan]
        self.assertEqual(costs, sorted(costs))


class LifecycleTests(StoreTestCase):
    def test_learning_loop_records_and_retrieves_lessons(self):
        lesson = Lesson(
            lesson_id="les-1",
            failure_signature="evidence.record_result rename",
            root_cause_hint="public API removed without caller update",
            regression_test="tests.test_e2e_capture.EvidenceCaptureTests",
            fix_summary="restore public record_result name",
            verdict_status="verified",
            recorded_at=200.0,
        )
        self.store.record_lesson(lesson)
        found = self.store.lessons_for("record_result")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].lesson_id, "les-1")

    def test_unverified_lesson_is_not_preserved_as_verified(self):
        lesson = Lesson(
            lesson_id="les-2",
            failure_signature="flaky timer",
            root_cause_hint="unknown",
            regression_test="tests.test_x",
            fix_summary="none yet",
            verdict_status="unverified",
            recorded_at=200.0,
        )
        with self.assertRaises(ValueError):
            self.store.record_lesson(lesson)

    def test_snapshot_distinguishes_all_four_classifications(self):
        self.store.add(self.evidence(status="passed", commit_sha="a" * 40,
                                     recorded_at=100.0))
        self.store.add(self.evidence(status="failed", commit_sha="a" * 40,
                                     recorded_at=101.0))
        self.store.add(self.evidence(status="blocked", commit_sha="a" * 40,
                                     recorded_at=102.0))
        self.store.add(self.evidence(status="skipped", commit_sha="a" * 40,
                                     recorded_at=103.0))
        snap = reliability_snapshot(self.store, commit_sha="a" * 40)
        counts = snap["classification_counts"]
        self.assertEqual(counts["PASS"], 1)
        self.assertEqual(counts["FAIL"], 1)
        self.assertEqual(counts["BLOCKED"], 1)
        self.assertEqual(counts["INCONCLUSIVE"], 1)
        # One FAIL dominates: the candidate is not verified, ever.
        self.assertEqual(snap["candidate_state"], "fail")


class LifecycleStateTests(unittest.TestCase):
    def test_state_machine_rejects_skipping_independent_verification(self):
        lifecycle = Lifecycle(sha="a" * 40, candidate_id="cand-9",
                              implementer_id="impl-1")
        with self.assertRaises(ValueError):
            lifecycle.transition("verified", actor="verifier-2")

    def test_implementer_cannot_claim_independent_verification(self):
        lifecycle = Lifecycle(sha="a" * 40, candidate_id="cand-9",
                              implementer_id="impl-1")
        for state in ("analyzed", "defect_detected", "fix_proposed"):
            lifecycle.transition(state, actor="impl-1")
        with self.assertRaises(ValueError):
            lifecycle.transition("independently_verified", actor="impl-1")
        with self.assertRaises(ValueError):
            lifecycle.transition("independently_verified", actor="")

    def test_state_machine_walks_the_loop_in_order(self):
        lifecycle = Lifecycle(sha="a" * 40, candidate_id="cand-9",
                              implementer_id="impl-1")
        for state in ("analyzed", "defect_detected", "fix_proposed"):
            lifecycle.transition(state, actor="impl-1")
        lifecycle.transition("independently_verified", actor="verifier-2")
        lifecycle.transition("verified", actor="verifier-2")
        self.assertEqual(lifecycle.state, "verified")


if __name__ == "__main__":
    unittest.main()
