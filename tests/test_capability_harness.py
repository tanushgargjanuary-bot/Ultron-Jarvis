"""Issue #161: the capability harness itself is exercised by tests.

The harness runs real end-to-end goals with independent postcondition
verifiers; this suite proves the harness contract: at least ten
executed goals, every one reaching ``integration-tested``, statuses
drawn only from the issue's vocabulary, and a rendered truth table.
A goal that cannot verify independently must never report green —
``broken`` is the failure status and the runner exits nonzero.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts.capability_harness import (
    STATUSES,
    executed_goals,
    render_markdown,
    run_harness,
)


class CapabilityHarnessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.workspace = Path(cls._tmp.name)
        cls.rows = run_harness(cls.workspace)
        # TEMP-DIAG (round-32 Windows hunt): surface the two remaining
        # suspect verdicts as check annotations (cap ~10/run), since job
        # logs are unreachable from the delivery sandbox. Round 1 showed
        # the other ten goals integration-tested on Windows. Removed
        # once the Windows failure is named.
        for row in cls.rows:
            if row["goal_id"] in ("sandbox-compute", "gate-routine-dispatch"):
                print(f"::error::CAPDIAG {row['goal_id']} {row['status']} "
                      f"{str(row.get('detail') or '')[:160]}")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_at_least_ten_executed_goals(self):
        executed = [r for r in self.rows if r["executed"]]
        self.assertGreaterEqual(len(executed), 10)

    def test_every_executed_goal_is_integration_tested(self):
        for row in self.rows:
            if row["executed"]:
                self.assertEqual(row["status"], "integration-tested", row)

    def test_statuses_come_from_the_161_vocabulary(self):
        self.assertEqual(
            STATUSES,
            ("implemented-unverified", "unit-tested", "integration-tested",
             "hosted-platform-tested", "owner-machine-tested", "preview",
             "broken", "not implemented"))
        for row in self.rows:
            self.assertIn(row["status"], STATUSES)

    def test_each_goal_has_an_independent_verifier(self):
        for goal in executed_goals():
            self.assertIsNotNone(goal.run, goal.goal_id)
            self.assertIsNotNone(goal.verify, goal.goal_id)
            self.assertIsNot(goal.run, goal.verify)

    def test_declared_rows_are_honest_about_offline_limits(self):
        declared = {r["goal_id"]: r for r in self.rows if not r["executed"]}
        self.assertEqual(declared["planner-llm-loop"]["status"],
                         "implemented-unverified")
        self.assertEqual(declared["voice-live-engines"]["status"],
                         "implemented-unverified")
        self.assertEqual(declared["owner-machine-profile"]["status"],
                         "not implemented")
        for row in declared.values():
            self.assertTrue(row.get("note"))

    def test_markdown_table_renders_every_goal(self):
        table = render_markdown(self.rows)
        for row in self.rows:
            self.assertIn(row["title"], table)
            self.assertIn(row["status"], table)


if __name__ == "__main__":
    unittest.main()
