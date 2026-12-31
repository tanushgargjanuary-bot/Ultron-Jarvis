"""#163 unification: a brain Plan runs on the durable DAG executor.

execute_plan converts steps to a chain of TaskNodes and runs them
through execute_dag — same registry, contracts, authorization and
checkpoint persistence as hand-built DAGs. Step statuses stamp back.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from custom_jarvis.brain import IntentResult, IntentType
from custom_jarvis.planner import (
    AutonomousPlanner,
    Plan,
    PlanStep,
    StepStatus,
)
from custom_jarvis.tools import ToolRegistry, ToolResult

try:
    from tempconfig import redirect_config
except ImportError:  # imported as tests.<module>
    from tests.tempconfig import redirect_config


def _planner(calls):
    registry = ToolRegistry()

    @registry.register(name="tool")
    def tool(path="x"):
        calls.append(path)
        if path == "bad":
            return ToolResult(False, error="nope")
        return ToolResult(True, output="done",
                          metadata={"verification": "verified"})

    return AutonomousPlanner(brain=MagicMock(), tool_registry=registry,
                             verbose=False)


def _plan(paths):
    steps = [PlanStep(step_id=i + 1, description=f"step {i+1}",
                      tool_name="tool", tool_args={"path": p})
             for i, p in enumerate(paths)]
    intent = IntentResult(IntentType.GENERAL_CONVERSATION, 1.0, "test")
    return Plan(goal="test goal", intent=intent, steps=steps)


class ExecutePlanTests(unittest.TestCase):

    def setUp(self):
        from tests.test_planner_dag_auth import redirect_plan_state

        redirect_config(self)
        redirect_plan_state(self)

    def test_plan_runs_in_order_and_stamps_steps(self):
        calls = []
        planner = _planner(calls)
        plan = _plan(["a", "b", "c"])
        result = planner.execute_plan(plan, task_id="plan-1")
        self.assertTrue(result.ok, result.statuses)
        self.assertEqual(calls, ["a", "b", "c"])
        self.assertTrue(all(s.status == StepStatus.COMPLETED
                            for s in plan.steps))
        self.assertTrue(plan.success)

    def test_failed_step_blocks_dependents(self):
        calls = []
        planner = _planner(calls)
        plan = _plan(["a", "bad", "c"])
        result = planner.execute_plan(plan, task_id="plan-2")
        self.assertFalse(result.ok)
        self.assertEqual(calls, ["a", "bad"])  # c never ran
        self.assertEqual(plan.steps[0].status, StepStatus.COMPLETED)
        self.assertEqual(plan.steps[1].status, StepStatus.FAILED)
        self.assertEqual(plan.steps[2].status, StepStatus.SKIPPED)

    def test_resume_skips_completed_steps(self):
        calls = []
        planner = _planner(calls)
        plan = _plan(["a", "b"])
        planner.execute_plan(plan, task_id="plan-3", completed={"1"})
        # Step 1 was already done elsewhere; only step 2 executes.
        self.assertEqual(calls, ["b"])


if __name__ == "__main__":
    unittest.main()
