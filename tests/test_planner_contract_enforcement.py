"""Issue #162: the planner loop enforces the capability contract.

Before this slice the planner called ToolRegistry.execute with
whatever arguments the brain produced — a missing required argument
became a handler TypeError, and an unknown tool name became a
registry miss, both discovered inside the tool. Now validate_call
runs first: unknown capabilities and missing required arguments are
refused before any handler executes, and the refusal travels the
ordinary reflection path like any tool failure.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from custom_jarvis import plan_state
from custom_jarvis.planner import AutonomousPlanner
from custom_jarvis.tools import ToolRegistry, ToolResult

try:
    from tempconfig import redirect_config
except ImportError:  # imported as tests.<module>
    from tests.tempconfig import redirect_config


class PlannerContractTests(unittest.TestCase):
    def setUp(self):
        redirect_config(self)
        self.calls = []
        registry = ToolRegistry()

        @registry.register(name="needs_path")
        def needs_path(path):
            self.calls.append(path)
            return ToolResult(True, output=f"wrote {path}")

        @registry.register(name="peek")
        def peek():
            self.calls.append("peek")
            return ToolResult(True, output="seen")

        self.brain = MagicMock()
        self.brain.reflect_and_correct.return_value = MagicMock(
            action="ABORT", explanation="stop", new_tool_name=None,
            new_tool_args=None)
        self.planner = AutonomousPlanner(
            brain=self.brain, tool_registry=registry, verbose=False)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.object(plan_state, "FOLDER", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_complete_call_runs_the_tool(self):
        result = self.planner.execute(
            "write it",
            prepared_steps=[{"tool_name": "needs_path",
                             "tool_args": {"path": "a.txt"}}])
        self.assertTrue(result.success)
        self.assertEqual(self.calls, ["a.txt"])

    def test_missing_required_argument_is_refused_before_execution(self):
        result = self.planner.execute(
            "write it",
            prepared_steps=[{"tool_name": "needs_path", "tool_args": {}}])
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])  # handler never invoked
        step = result.plan.steps[0]
        self.assertIn("Contract refusal", step.error or "")
        self.assertIn("missing required argument: path", step.error or "")

    def test_unknown_capability_is_refused_before_execution(self):
        result = self.planner.execute(
            "mystery",
            prepared_steps=[{"tool_name": "ghost_tool", "tool_args": {}}])
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])
        self.assertIn("unknown capability",
                      result.plan.steps[0].error or "")

    def test_no_arg_tool_still_runs(self):
        result = self.planner.execute(
            "peek", prepared_steps=[{"tool_name": "peek", "tool_args": {}}])
        self.assertTrue(result.success)
        self.assertEqual(self.calls, ["peek"])


if __name__ == "__main__":
    unittest.main()
