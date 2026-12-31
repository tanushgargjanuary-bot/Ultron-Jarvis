"""#174 capture side: records are stamped with THIS platform and SHA."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.e2e_capture import (current_platform, load_evidence,
                              record_result, evaluate_store)
from core.e2e_proof import WORKFLOWS


class CaptureTests(unittest.TestCase):

    def test_record_stamps_platform_python_and_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "evidence.json"
            record = record_result(
                "voice", "passed", store_path=store,
                commit_sha="abc1234deadbeef", provider="test-provider",
                evidence_refs=("run-1",), now=1_700_000_000.0)
            self.assertEqual(record.platform, current_platform())
            self.assertEqual(record.commit_sha, "abc1234deadbeef")
            self.assertTrue(record.python_version)
            self.assertEqual(record.provider, "test-provider")

            loaded = load_evidence(store)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0].evidence_refs, ("run-1",))
            self.assertEqual(loaded[0].recorded_at, 1_700_000_000.0)

    def test_status_is_normalised(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "evidence.json"
            record = record_result("voice", "something-else",
                                   store_path=store, commit_sha="abc1234")
            self.assertEqual(record.status, "failed")

    def test_wrong_commit_evidence_never_proves(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "evidence.json"
            record_result("voice", "passed", store_path=store,
                          commit_sha="oldsha0001", now=1_700_000_000.0)
            report = evaluate_store(store, commit_sha="newsha0002",
                                    platforms=(current_platform(),),
                                    now=1_700_000_100.0)
            verdict = report.verdicts["voice"]
            self.assertEqual(verdict.by_platform[current_platform()],
                             "wrong-commit")
            self.assertEqual(report.supported_claims(), [])
            self.assertNotIn("voice", report.supported_claims())

    def test_proven_only_for_the_exact_commit_and_platform(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "evidence.json"
            for workflow in WORKFLOWS:
                record_result(workflow, "passed", store_path=store,
                              commit_sha="exactsha1", now=1_700_000_000.0)
            report = evaluate_store(store, commit_sha="exactsha1",
                                    platforms=(current_platform(),),
                                    now=1_700_000_100.0)
            self.assertTrue(report.ok)
            self.assertEqual(sorted(report.supported_claims()),
                             sorted(WORKFLOWS))

    def test_empty_sha_records_honestly_as_unproven(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "evidence.json"
            with mock.patch.dict(os.environ, {"GITHUB_SHA": ""}):
                record = record_result("voice", "passed",
                                       store_path=store, commit_sha="",
                                       now=1_700_000_000.0)
            self.assertEqual(record.commit_sha, "")
            report = evaluate_store(store, commit_sha="anything1",
                                    platforms=(current_platform(),),
                                    now=1_700_000_100.0)
            self.assertFalse(report.ok)

    def test_corrupt_store_loads_empty_never_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp) / "evidence.json"
            store.write_text("{not json", encoding="utf-8")
            self.assertEqual(load_evidence(store), [])


if __name__ == "__main__":
    unittest.main()
