"""#163: DAG checkpoints persist to plan_state; levels run concurrently."""

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from custom_jarvis import plan_state
from custom_jarvis.planner import AutonomousPlanner
from custom_jarvis.task_dag import TaskNode
from custom_jarvis.task_dag_executor import (
    DagExecutor,
    completed_from_plan_record,
    plan_record_from_checkpoint,
)
from custom_jarvis.tools import ToolRegistry, ToolResult

try:
    from tempconfig import redirect_config
except ImportError:  # imported as tests.<module>
    from tests.tempconfig import redirect_config


def _nodes():
    return [TaskNode("a", "tool"),
            TaskNode("b", "tool", depends_on=("a",)),
            TaskNode("c", "tool", depends_on=("b",))]


def _registry(calls):
    registry = ToolRegistry()

    @registry.register(name="tool")
    def tool(path="x"):
        calls.append(path)
        return ToolResult(True, output="done",
                          metadata={"verification": "verified"})

    return registry


class ConversionTests(unittest.TestCase):

    def test_checkpoint_converts_to_valid_plan_record(self):
        checkpoint = {
            "task_id": "t1",
            "statuses": {"a": "completed", "b": "failed", "c": "blocked"},
            "attempts": {"a": 1, "b": 1},
            "errors": {"b": "boom"},
        }
        record = plan_record_from_checkpoint(checkpoint, _nodes(), goal="g")
        by_node = {row["description"]: row["status"] for row in record["steps"]}
        self.assertEqual(by_node, {"a": "completed", "b": "failed",
                                   "c": "pending"})
        self.assertEqual(completed_from_plan_record(record), {"a"})
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertTrue(plan_state.save(record, folder))
            loaded = plan_state.load(folder)
            self.assertIsNotNone(loaded)
            self.assertEqual(completed_from_plan_record(loaded), {"a"})

    def test_unverified_and_unknown_are_never_completed(self):
        checkpoint = {"task_id": "t", "statuses": {
            "a": "unverified", "b": "outcome_unknown", "c": "completed"}}
        record = plan_record_from_checkpoint(checkpoint, _nodes())
        by_node = {row["description"]: row["status"] for row in record["steps"]}
        self.assertEqual(by_node["a"], "pending")   # must re-verify on resume
        self.assertEqual(by_node["b"], "failed")    # may have happened
        self.assertEqual(completed_from_plan_record(record), {"c"})


class ParallelLevelTests(unittest.TestCase):

    def test_independent_nodes_actually_run_concurrently(self):
        barrier = threading.Barrier(2, timeout=10)

        def run_tool(node):
            barrier.wait()  # only releases when both nodes are inside
            return ToolResult(True, output=node.node_id)

        nodes = [TaskNode("x", "echo"), TaskNode("y", "echo")]
        result = DagExecutor(run_tool, parallel=True).run(nodes)
        self.assertTrue(result.ok, result.statuses)


class PlannerDagPersistenceTests(unittest.TestCase):

    def setUp(self):
        redirect_config(self)
        self.calls = []
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patcher = patch.object(plan_state, "FOLDER",
                               Path(self.folder.name) / "state")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.planner = AutonomousPlanner(
            tool_registry=_registry(self.calls), verbose=False)

    def test_execute_dag_persists_checkpoint_to_plan_state(self):
        result = self.planner.execute_dag(_nodes(), task_id="goal-1")
        self.assertTrue(result.ok, result.statuses)
        record = plan_state.load()
        self.assertIsNotNone(record)
        done = {row["description"]: row["status"] for row in record["steps"]}
        self.assertEqual(done, {"a": "completed", "b": "completed",
                                "c": "completed"})

    def test_resume_from_plan_state_skips_finished_nodes(self):
        self.planner.execute_dag(_nodes(), task_id="goal-2")
        self.calls.clear()
        record = plan_state.load()
        result = self.planner.execute_dag(
            _nodes(), task_id="goal-2",
            completed=completed_from_plan_record(record))
        self.assertTrue(result.ok, result.statuses)
        self.assertEqual(self.calls, [])  # nothing re-ran


if __name__ == "__main__":
    unittest.main()
