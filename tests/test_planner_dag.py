"""Issues #163/#167: the planner runs task DAGs and credits verified routes.

execute_dag wires the durable executor to the planner's registry with
the same #162 contract pre-flight; postcondition nodes need the tool
result's verified marker. A goal-verified plan marks the route
attempts recorded during its span (#167).
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core.route_scorecard import RouteOutcome, RouteRecorder
from custom_jarvis import plan_state
from custom_jarvis.planner import AutonomousPlanner
from custom_jarvis.task_dag import TaskNode
from custom_jarvis.task_dag_executor import BLOCKED, COMPLETED, FAILED
from custom_jarvis.tools import ToolRegistry, ToolResult

try:
    from tempconfig import redirect_config
except ImportError:  # imported as tests.test_planner_dag
    from tests.tempconfig import redirect_config


def _node(node_id, deps=(), args=None, **kw):
    return TaskNode(node_id=node_id, tool_name=kw.pop("tool_name", "tool"),
                    args=args or {}, depends_on=tuple(deps), **kw)


class PlannerDagTests(unittest.TestCase):
    def setUp(self):
        redirect_config(self)
        # execute_dag persists checkpoints by default; keep them out of
        # the real repo state folder.
        self._folder = tempfile.TemporaryDirectory()
        self.addCleanup(self._folder.cleanup)
        patcher = patch.object(plan_state, "FOLDER",
                               Path(self._folder.name) / "state")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []
        registry = ToolRegistry()

        @registry.register(name="tool")
        def tool(path="x"):
            self.calls.append(path)
            return ToolResult(True, output="done",
                              metadata={"verification": "verified"})

        @registry.register(name="plain")
        def plain():
            self.calls.append("plain")
            return ToolResult(True, output="done")  # executed, unverified

        @registry.register(name="bad")
        def bad():
            self.calls.append("bad")
            return ToolResult(False, error="nope")

        self.planner = AutonomousPlanner(
            brain=MagicMock(), tool_registry=registry, verbose=False)

    def test_chain_executes_in_order(self):
        result = self.planner.execute_dag(
            [_node("a", args={"path": "a"}), _node("b", ["a"], args={"path": "b"})],
            task_id="t1")
        self.assertTrue(result.ok, result.statuses)
        self.assertEqual(self.calls, ["a", "b"])

    def test_failed_dependency_blocks_dependent(self):
        result = self.planner.execute_dag(
            [_node("a", tool_name="bad"), _node("b", ["a"])])
        self.assertEqual(result.statuses["a"], FAILED)
        self.assertEqual(result.statuses["b"], BLOCKED)

    def test_postcondition_needs_verified_marker(self):
        result = self.planner.execute_dag(
            [_node("a", tool_name="plain", postcondition="checked")])
        self.assertEqual(result.statuses["a"], "unverified")
        result2 = self.planner.execute_dag(
            [_node("a", tool_name="tool", postcondition="checked")])
        self.assertEqual(result2.statuses["a"], COMPLETED)

    def test_contract_refusal_preempts_execution(self):
        registry = ToolRegistry()

        @registry.register(name="needs_path")
        def needs_path(path):
            self.calls.append(path)
            return ToolResult(True, output="ok")

        planner = AutonomousPlanner(
            brain=MagicMock(), tool_registry=registry, verbose=False)
        result = planner.execute_dag([_node("a", tool_name="needs_path")])
        self.assertEqual(result.statuses["a"], FAILED)
        self.assertIn("contract refusal", result.errors["a"])
        self.assertEqual(self.calls, [])

    def test_resume_skips_completed_nodes(self):
        nodes = [_node("a", args={"path": "a"}), _node("b", ["a"], args={"path": "b"})]
        first = self.planner.execute_dag(nodes)
        self.calls.clear()
        second = self.planner.execute_dag(nodes, completed=first.to_checkpoint())
        self.assertTrue(second.ok)
        self.assertEqual(self.calls, [])


class PlannerRouteMarkingTests(unittest.TestCase):
    def setUp(self):
        redirect_config(self)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)
        patcher = patch.object(plan_state, "FOLDER", self.ws / "state")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.recorder = RouteRecorder()
        registry = ToolRegistry()
        registry.engine = SimpleNamespace(workspace=str(self.ws))

        @registry.register(name="write_file")
        def write_file(path, content=""):
            target = self.ws / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            # Stand in for the brain's routed LLM call serving this plan:
            # recorded during the run, inside the marking window.
            self.recorder.record(RouteOutcome(
                purpose="conversation", provider="Groq", model="m",
                completed=True, recorded_at=time.time()))
            return ToolResult(True, output="written",
                              metadata={"verification": "verified"})

        brain = MagicMock()
        self.planner = AutonomousPlanner(
            brain=brain, tool_registry=registry, verbose=False,
            route_recorder=self.recorder)

    def test_goal_verified_plan_marks_window_outcomes(self):
        result = self.planner.execute(
            "write the report",
            prepared_steps=[{"tool_name": "write_file",
                             "tool_args": {"path": "report.txt",
                                           "content": "hello"}}])
        self.assertTrue(result.success, result.final_message)
        stats = self.recorder.summarise()
        self.assertEqual(stats[0].verified, 1)
        self.assertEqual(stats[0].attempts, 1)

    def test_unverified_plan_marks_nothing(self):
        result = self.planner.execute(
            "write the report",
            prepared_steps=[{"tool_name": "write_file",
                             "tool_args": {"path": "report.txt",
                                           "content": "hello"}}],
            plan_only=True)
        self.assertTrue(result.success)
        self.assertEqual(self.recorder.outcomes(), [])  # nothing ran, nothing marked


if __name__ == "__main__":
    unittest.main()
