"""#174: proof accounting — claims only where evidence at the exact SHA exists."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.e2e_proof import (FAILED, MISSING, PASSED, STALE, WRONG_COMMIT,
                            WORKFLOWS, EvidenceRecord, evaluate_proof)

SHA = "a" * 40
OLD = "b" * 40
NOW = 1_700_000_000.0
PLATFORMS = ("windows", "linux")


def _record(workflow, platform="windows", status=PASSED, sha=SHA, at=NOW):
    return EvidenceRecord(workflow=workflow, platform=platform, status=status,
                          commit_sha=sha, recorded_at=at,
                          evidence_refs=(f"runs/{workflow}-{platform}",))


def _full_suite(sha=SHA, at=NOW, failures=()):
    records = [_record(w, p, sha=sha, at=at)
               for w in WORKFLOWS for p in PLATFORMS]
    return [r for r in records
            if (r.workflow, r.platform) not in set(failures)]


class ProofGate(unittest.TestCase):

    def test_full_evidence_at_sha_is_ok_and_claimable(self):
        report = evaluate_proof(_full_suite(), commit_sha=SHA,
                                platforms=PLATFORMS, now=NOW)
        self.assertTrue(report.ok)
        self.assertEqual(sorted(report.supported_claims()),
                         sorted(WORKFLOWS))
        self.assertEqual(report.gaps(), [])

    def test_missing_platform_evidence_blocks_claim(self):
        records = [r for r in _full_suite() if r.platform == "windows"]
        report = evaluate_proof(records, commit_sha=SHA,
                                platforms=PLATFORMS, now=NOW)
        self.assertFalse(report.ok)
        self.assertEqual(report.supported_claims(), [])
        self.assertTrue(any("linux: missing" in g for g in report.gaps()))

    def test_wrong_commit_evidence_is_never_proven(self):
        report = evaluate_proof(_full_suite(sha=OLD), commit_sha=SHA,
                                platforms=PLATFORMS, now=NOW)
        self.assertFalse(report.ok)
        states = {s for v in report.verdicts.values()
                  for s in v.by_platform.values()}
        self.assertEqual(states, {WRONG_COMMIT})

    def test_any_failure_overrides_a_pass(self):
        records = _full_suite()
        records.append(_record("voice", "windows", status=FAILED))
        report = evaluate_proof(records, commit_sha=SHA,
                                platforms=PLATFORMS, now=NOW)
        self.assertEqual(report.verdicts["voice"].by_platform["windows"],
                         FAILED)
        self.assertFalse(report.ok)
        self.assertNotIn("voice", report.supported_claims())

    def test_stale_evidence_is_not_fresh_proof(self):
        fresh = 3600.0
        records = _full_suite(at=NOW - 7200)
        report = evaluate_proof(records, commit_sha=SHA, platforms=PLATFORMS,
                                freshness_s=fresh, now=NOW)
        self.assertFalse(report.ok)
        states = {s for v in report.verdicts.values()
                  for s in v.by_platform.values()}
        self.assertEqual(states, {STALE})
        # Same records with no freshness window are otherwise proven.
        unleashed = evaluate_proof(records, commit_sha=SHA,
                                   platforms=PLATFORMS, now=NOW)
        self.assertTrue(unleashed.ok)

    def test_no_evidence_is_all_missing(self):
        report = evaluate_proof([], commit_sha=SHA, platforms=PLATFORMS,
                                now=NOW)
        self.assertFalse(report.ok)
        self.assertEqual(report.supported_claims(), [])
        states = {s for v in report.verdicts.values()
                  for s in v.by_platform.values()}
        self.assertEqual(states, {MISSING})

    def test_unrequired_workflows_and_platforms_ignored(self):
        records = _full_suite() + [
            _record("telemetry", "windows"),
            _record("voice", "macos"),
        ]
        report = evaluate_proof(records, commit_sha=SHA,
                                platforms=PLATFORMS, now=NOW)
        self.assertTrue(report.ok)
        self.assertNotIn("telemetry", report.verdicts)

    def test_required_workflows_cover_issue_174(self):
        for name in ("voice", "desktop", "browser_artifact", "multi_step",
                     "recovery", "authorization", "memory",
                     "provider_routing", "self_change", "install_relaunch"):
            self.assertIn(name, WORKFLOWS)

    def test_render_markdown_is_honest(self):
        report = evaluate_proof(_full_suite(failures={("voice", "linux")}),
                                commit_sha=SHA, platforms=PLATFORMS, now=NOW)
        text = report.render_markdown()
        self.assertIn(SHA, text)
        self.assertIn("| voice | proven | missing |", text)
        self.assertIn("voice on linux: missing", text)


if __name__ == "__main__":
    unittest.main()
