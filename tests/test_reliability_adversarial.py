"""Reliability OS round 44: adversarial acceptance suite.

Each test is an attack the guardian must refuse, plus the legitimate
independently verified candidate it must still approve.  Written RED
against v1 first: probes showed empty mutation sets and fabricated
unsigned PASS records were approved by the v1 guardian.
"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from core.evidence_provenance import EvidenceSigner, sha256_file
from core.reliability import (
    EvidenceItem,
    EvidenceStore,
    Lifecycle,
    validate_provenance,
)
from custom_jarvis.reliability_engine import (
    Target,
    TestRunResult,
    analyze_target,
    classify_files,
    evaluate_candidate,
    run_verification,
    subprocess_suite,
)


def _diag(message):
    """Emit a GitHub ::error annotation on failure paths only."""
    safe = (message.replace("%", "%25").replace("\r", "%0D")
            .replace("\n", "%0A"))
    print(f"::error::RELDIAG {safe}", flush=True)


def guarded_verify(label, **kwargs):
    try:
        return run_verification(**kwargs)
    except Exception as error:
        _diag(f"{label} run_verification raised "
              f"{type(error).__name__}: {error}")
        raise


SHA = "a" * 40
NOW = 1_700_000_000.0
REPO = "Ultron-Jarvis"
IMPLEMENTER = "implementer-x"


def make_signer(producer_id="independent-runner", runner_id="runner-1",
                seed=b"\x01" * 32):
    return EvidenceSigner.from_seed(seed, producer_id=producer_id,
                                     runner_id=runner_id)


def signed_item(signer, *, kind="mutation", status="passed", sha=SHA,
                repo=REPO, executed=3, ended_at=None, producer_id=None,
                detail=None, artifact_hashes=None):
    item = EvidenceItem(
        kind=kind, subject="core/e2e_capture.py",
        detail=detail or {"detail": "ok"}, status=status, commit_sha=sha,
        recorded_at=NOW - 120.0, reproducer="adversarial-fixture",
        repo=repo, started_at=NOW - 60.0,
        ended_at=NOW - 30.0 if ended_at is None else ended_at,
        exit_code=0 if status == "passed" else 1,
        counts={"executed": executed, "passed": executed,
                "failed": 0, "skipped": 0, "blocked": 0},
        artifact_hashes=artifact_hashes or {},
        command=("python", "-m", "unittest", "tests.test_e2e_capture"),
        env_fingerprint={"os": "posix", "python": "3.11"},
    )
    signer.sign_item(item, producer_id=producer_id)
    return item


class GuardianCase(unittest.TestCase):
    def setUp(self):
        self.signer = make_signer()
        self.trusted = {self.signer.key_id: self.signer.public_bytes}
        self.guardian_kw = {
            "implementer_id": IMPLEMENTER, "trusted_keys": self.trusted,
            "trusted_runners": {self.signer.runner_id},
            "expected_repo": REPO, "now": NOW}

    def evaluate(self, items, **kw):
        merged = dict(self.guardian_kw)
        merged.update(kw)
        return evaluate_candidate(SHA, items, candidate_id="cand", **merged)


class RefusalTests(GuardianCase):
    def test_01_empty_mutation_set_is_refused(self):
        store = EvidenceStore()
        result = guarded_verify(
            "empty-mutants", store=store, commit_sha=SHA, mutants={},
            run_tests=lambda tree: TestRunResult(ok=True, executed=3),
            signer=self.signer, producer_id="independent-runner")
        self.assertFalse(result["ready"])
        decision = self.evaluate(store.items(), now=None)
        self.assertFalse(decision["approved"])
        self.assertIn("INCONCLUSIVE", decision["classification"])

    def test_02_all_skipped_suite_is_refused(self):
        store = EvidenceStore()
        result = guarded_verify(
            "zero-executed", store=store, commit_sha=SHA,
            mutants={"core/e2e_capture.py": ("def record_result(",
                                             "def record_result_off(")},
            run_tests=lambda tree: TestRunResult(ok=True, executed=0,
                                                 skipped=4),
            signer=self.signer, producer_id="independent-runner")
        self.assertFalse(result["ready"])
        decision = self.evaluate(store.items(), now=None)
        self.assertFalse(decision["approved"])

    def test_02b_zero_named_tests_cannot_build_a_suite(self):
        with self.assertRaises(ValueError):
            subprocess_suite(())

    def test_03_stale_commit_evidence_is_refused(self):
        item = signed_item(self.signer, sha="b" * 40)
        decision = self.evaluate([item])
        self.assertFalse(decision["approved"])
        self.assertTrue(any("stale" in r for r in decision["reasons"]))

    def test_04_fabricated_pass_json_is_refused(self):
        row = EvidenceItem(kind="mutation", subject="x", status="passed",
                           commit_sha=SHA).to_dict()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "evidence.json"
            path.write_text(json.dumps({"evidence": [row], "lessons": []}),
                            encoding="utf-8")
            store = EvidenceStore.load(path)
        decision = self.evaluate(store.items())
        self.assertFalse(decision["approved"])
        self.assertTrue(any("provenance" in r or "signature" in r
                            for r in decision["reasons"]))

    def test_05_modified_evidence_after_signing_is_refused(self):
        item = signed_item(self.signer)
        item.detail["detail"] = "tampered after signing"
        valid, reasons = validate_provenance(
            [item], trusted_keys=self.trusted, now=NOW)
        self.assertEqual(valid, [])
        self.assertTrue(any("signature" in r for r in reasons))

    def test_05b_modified_artifact_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp) / "log.txt"
            artifact.write_text("genuine output", encoding="utf-8")
            item = signed_item(
                self.signer,
                artifact_hashes={str(artifact): sha256_file(artifact)})
            artifact.write_text("altered output", encoding="utf-8")
            valid, reasons = validate_provenance(
                [item], trusted_keys=self.trusted, now=NOW)
        self.assertEqual(valid, [])
        self.assertTrue(any("artifact" in r for r in reasons))
        self.assertEqual(hashlib.sha256(b"genuine output").hexdigest(),
                         item.artifact_hashes[str(artifact)])

    def test_06_invalid_signature_is_refused(self):
        item = signed_item(self.signer)
        item.signature = ("A" * 88)
        decision = self.evaluate([item])
        self.assertFalse(decision["approved"])

    def test_07_implementer_self_verification_is_refused(self):
        item = signed_item(self.signer, producer_id=IMPLEMENTER)
        decision = self.evaluate([item])
        self.assertFalse(decision["approved"])
        self.assertTrue(any("independent" in r or "implementer" in r
                            for r in decision["reasons"]))

    def test_08_missing_security_capability_is_refused(self):
        items = [signed_item(self.signer, kind="mutation"),
                 signed_item(self.signer, kind="contract")]
        decision = self.evaluate(items, category="security")
        self.assertFalse(decision["approved"])
        self.assertTrue(any("invariant" in r for r in decision["reasons"]))
        plan = analyze_target(Target(REPO, SHA), category="security",
                              capabilities={"mutation", "contract"})
        invariant_row = next(r for r in plan if r["technique"] == "invariant")
        self.assertFalse(invariant_row["available"])

    def test_09_surviving_mutant_is_refused(self):
        store = EvidenceStore()
        result = guarded_verify(
            "surviving-mutant", store=store, commit_sha=SHA,
            mutants={"core/e2e_capture.py": ("def record_result(",
                                             "def record_result_off(")},
            run_tests=lambda tree: TestRunResult(ok=True, executed=3),
            signer=self.signer, producer_id="independent-runner")
        self.assertFalse(result["killed"])
        decision = self.evaluate(store.items(), now=None)
        self.assertFalse(decision["approved"])
        self.assertEqual(decision["classification"], "FAIL")

    def test_10_unrelated_repository_evidence_is_refused(self):
        item = signed_item(self.signer, repo="not-ultron")
        decision = self.evaluate([item])
        self.assertFalse(decision["approved"])
        self.assertTrue(any("repository" in r for r in decision["reasons"]))

    def test_expired_attestation_is_refused(self):
        item = signed_item(self.signer, ended_at=NOW - 8 * 24 * 3600)
        decision = self.evaluate([item])
        self.assertFalse(decision["approved"])
        self.assertTrue(any("expired" in r for r in decision["reasons"]))

    def test_untrusted_runner_is_refused(self):
        rogue = make_signer(runner_id="runner-rogue", seed=b"\x02" * 32)
        item = signed_item(rogue)
        trusted = dict(self.trusted)
        trusted[rogue.key_id] = rogue.public_bytes
        decision = evaluate_candidate(
            SHA, [item], candidate_id="cand",
            implementer_id=IMPLEMENTER, trusted_keys=trusted,
            trusted_runners={"runner-1"}, expected_repo=REPO, now=NOW)
        self.assertFalse(decision["approved"])

    def test_no_trusted_keys_fails_closed(self):
        item = signed_item(self.signer)
        decision = self.evaluate([item], trusted_keys={})
        self.assertFalse(decision["approved"])

    def test_passed_with_zero_executed_is_refused(self):
        item = signed_item(self.signer, executed=0)
        decision = self.evaluate([item], category="doc")
        self.assertFalse(decision["approved"])

    def test_failed_run_is_not_erased_by_incomplete_later_run(self):
        failed = signed_item(self.signer, kind="mutation", status="failed",
                             executed=3)
        later_unit = signed_item(self.signer, kind="unit")
        decision = self.evaluate([failed, later_unit])
        self.assertFalse(decision["approved"])
        self.assertEqual(decision["classification"], "FAIL")


class LegitimateCandidateTests(GuardianCase):
    def test_independently_verified_candidate_passes(self):
        items = [signed_item(self.signer, kind="mutation"),
                 signed_item(self.signer, kind="unit")]
        decision = self.evaluate(items, category="routine")
        self.assertEqual(decision["classification"], "PASS")
        self.assertTrue(decision["approved"])

    def test_store_roundtrip_preserves_valid_provenance(self):
        store = EvidenceStore()
        store.add(signed_item(self.signer))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.json"
            self.assertTrue(store.save(path))
            loaded = EvidenceStore.load(path)
        valid, reasons = validate_provenance(
            loaded.items(), trusted_keys=self.trusted,
            trusted_runners={"runner-1"}, expected_repo=REPO, now=NOW)
        self.assertEqual(len(valid), 1, reasons)


class CorruptionTests(GuardianCase):
    def test_garbage_store_file_fails_closed_without_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "garbage.json"
            path.write_bytes(b"\x00\x01 not json at all {{{")
            store = EvidenceStore.load(path)
        self.assertEqual(store.items(), [])
        self.assertGreaterEqual(len(store.rejected), 1)

    def test_malformed_rows_are_quarantined_not_trusted(self):
        rows = [
            {"kind": "mutation", "status": "passed",
             "commit_sha": SHA, "recorded_at": "not-a-number"},
            "not-even-a-dict",
            {"kind": "mutation", "status": 42, "commit_sha": SHA},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.json"
            path.write_text(json.dumps({"evidence": rows, "lessons": []}),
                            encoding="utf-8")
            store = EvidenceStore.load(path)
        self.assertEqual(store.items(), [])
        self.assertEqual(len(store.rejected), 3)


class RiskSignalTests(unittest.TestCase):
    def test_classify_files_categories(self):
        self.assertEqual(classify_files(["docs/guide.md"]), "doc")
        self.assertEqual(classify_files(["core/x.py"]), "routine")
        self.assertEqual(
            classify_files(["custom_jarvis/reliability_engine.py"]),
            "critical")
        self.assertEqual(classify_files(["core/policy.py"]), "critical")
        self.assertEqual(classify_files(["db/migrations/001.sql"]),
                         "persistence")
        self.assertEqual(classify_files(["docs/a.md", "core/x.py"]),
                         "routine")

    def test_analyze_target_uses_failure_history(self):
        plan = analyze_target(Target(REPO, SHA),
                              failure_history=("invariant",))
        row = next(r for r in plan if r["technique"] == "invariant")
        self.assertIn("prior", row["rationale"])
        self.assertEqual(plan[0]["technique"], "mutation")


class LifecycleIndependenceTests(unittest.TestCase):
    def test_verified_states_need_an_independent_actor(self):
        lifecycle = Lifecycle(SHA, "cand-1", implementer_id=IMPLEMENTER)
        lifecycle.transition("analyzed", actor=IMPLEMENTER)
        lifecycle.transition("defect_detected", actor=IMPLEMENTER)
        lifecycle.transition("fix_proposed", actor=IMPLEMENTER)
        with self.assertRaises(ValueError):
            lifecycle.transition("independently_verified",
                                 actor=IMPLEMENTER)
        with self.assertRaises(ValueError):
            lifecycle.transition("independently_verified", actor="")
        lifecycle.transition("independently_verified", actor="verifier-2")
        lifecycle.transition("verified", actor="verifier-2")
        self.assertEqual(lifecycle.state, "verified")


if __name__ == "__main__":
    unittest.main()
