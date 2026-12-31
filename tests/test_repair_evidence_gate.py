"""#171: activation is evidence-gated and ledgered, not just test-passed."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from custom_jarvis.hot_repair import ContractCase, HotRepairManager

STRIP = ('def adapt(args):\n    result = dict(args)\n'
         '    result["path"] = str(args.get("path", "")).strip()\n'
         '    return result\n')
CASES = [ContractCase({"path": " note.txt ", "limit": 4},
                      {"path": "note.txt", "limit": 4})]


class EvidenceGateTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.manager = HotRepairManager(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_activation_records_an_accepted_experiment(self):
        tested = self.manager.test("read_file", STRIP, CASES)
        version = self.manager.activate(tested, CASES)
        self.assertTrue(version)
        records = self.manager.experiments.records()
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]["verdict"]["accepted"])
        self.assertEqual(records[0]["verdict"]["experiment_id"],
                         records[0]["experiment_id"])

    def test_candidate_with_no_improvement_over_baseline_is_rejected(self):
        # An identity adapter passes no contract it shouldn't... it fails
        # the contract check first (that's pre-existing). The evidence
        # gate must ALSO refuse an experiment whose candidate metric does
        # not beat the baseline, even with passing checks.
        from custom_jarvis.repair_experiments import Experiment

        # A flat experiment (candidate no better than baseline) is
        # rejected through the same ledger path activation uses.
        flat = Experiment(
            experiment_id="flat-1", hypothesis="h", expected_outcome="o",
            falsifying_test="t", source_evidence="e",
            baseline={"contracts_passed": 1},
            candidate={"contracts_passed": 1},
        )
        verdict = self.manager.experiments.judge_and_record(
            flat, directions={"contracts_passed": "higher"})
        self.assertFalse(verdict.accepted)
        self.assertEqual(
            self.manager.experiments.records()[-1]["verdict"]["accepted"],
            False)


if __name__ == "__main__":
    unittest.main()
