"""#164: planner DAGs run under task-bound authorization.

execute_dag passes the planner's AuthRegistry to DagExecutor, which
mints+validates a context per node before dispatch. A revoked
operation is refused before the tool ever runs.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.auth_context import AuthRegistry, mint
from custom_jarvis import plan_state
from custom_jarvis.planner import AutonomousPlanner
from custom_jarvis.task_dag import TaskNode
from custom_jarvis.task_dag_executor import COMPLETED, FAILED
from custom_jarvis.tools import ToolRegistry, ToolResult

try:
    from tempconfig import redirect_config
except ImportError:  # imported as tests.<module>
    from tests.tempconfig import redirect_config


def _planner(calls, *, auth_registry=None):
    registry = ToolRegistry()

    @registry.register(name="tool")
    def tool(path="x"):
        calls.append(path)
        return ToolResult(True, output="done",
                          metadata={"verification": "verified"})

    return AutonomousPlanner(brain=MagicMock(), tool_registry=registry,
                             verbose=False, auth_registry=auth_registry)


def _node(node_id="a", deps=()):
    return TaskNode(node_id=node_id, tool_name="tool",
                    args={"path": node_id}, depends_on=tuple(deps))


def redirect_plan_state(case: unittest.TestCase) -> None:
    """Point plan_state at a temp folder for this test case.

    execute_dag/execute_plan persist checkpoints by default; suites
    must keep them out of the real repo state folder. Shared by the
    planner DAG test modules.
    """
    folder = tempfile.TemporaryDirectory()
    case.addCleanup(folder.cleanup)
    patcher = patch.object(plan_state, "FOLDER",
                           Path(folder.name) / "state")
    patcher.start()
    case.addCleanup(patcher.stop)


class PlannerDagAuthTests(unittest.TestCase):

    def setUp(self):
        redirect_config(self)
        redirect_plan_state(self)

    def test_default_registry_issues_per_node_contexts(self):
        calls = []
        planner = _planner(calls)
        result = planner.execute_dag([_node("a"), _node("b", ["a"])],
                                     task_id="task-1")
        self.assertEqual(result.statuses["a"], COMPLETED)
        self.assertEqual(result.statuses["b"], COMPLETED)
        self.assertEqual(calls, ["a", "b"])
        issued = planner.auth_registry._issued
        self.assertIn("task-1:a", issued)
        self.assertIn("task-1:b", issued)
        ctx = issued["task-1:a"]
        self.assertEqual(ctx.task_id, "task-1")
        self.assertEqual(ctx.capability_id, "tool")

    def test_revoked_operation_is_refused_before_execution(self):
        calls = []
        registry = AuthRegistry()
        # Pre-issue + revoke the deterministic operation id the executor
        # will mint for this node: revocation must stick.
        dummy = registry.issue(mint(
            task_id="task-2", principal="owner", capability_id="tool",
            action="execute", args={"path": "a"},
            operation_id="task-2:a"))
        registry.revoke("task-2", "task-2:a")
        _ = dummy
        planner = _planner(calls, auth_registry=registry)
        result = planner.execute_dag([_node("a")], task_id="task-2")
        self.assertEqual(result.statuses["a"], FAILED)
        self.assertEqual(calls, [])  # tool never ran
        self.assertIn("authorization refused",
                      result.errors["a"])

    def test_auth_disabled_keeps_legacy_path(self):
        calls = []
        planner = _planner(calls, auth_registry=False)
        self.assertIsNone(planner.auth_registry)
        result = planner.execute_dag([_node("a")], task_id="task-3")
        self.assertEqual(result.statuses["a"], COMPLETED)
        self.assertEqual(calls, ["a"])


class PlannerTaskEventSinkTests(unittest.TestCase):
    """#173: finished DAG runs announce one honest inbox event."""

    def setUp(self):
        redirect_config(self)
        redirect_plan_state(self)

    def _planner_with_sink(self, calls, sink, *, fail=False):
        registry = ToolRegistry()

        @registry.register(name="tool")
        def tool(path="x"):
            calls.append(path)
            return ToolResult(not fail, output="done" if not fail else "no",
                              metadata={"verification": "verified"})

        return AutonomousPlanner(brain=MagicMock(), tool_registry=registry,
                                 verbose=False, task_event_sink=sink)

    def test_clean_run_announces_completed_unverified(self):
        events, calls = [], []
        planner = self._planner_with_sink(calls, events.append)
        result = planner.execute_dag([_node("a"), _node("b", ["a"])],
                                     task_id="task-9")
        self.assertTrue(result.ok)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["task_id"], "task-9")
        # No independent whole-goal check runs on this path, so the run
        # is never upgraded to verified on tool results alone.
        self.assertEqual(events[0]["state"], "completed-unverified")
        self.assertIn("completed=2", events[0]["detail"])

    def test_failed_run_announces_failed(self):
        events, calls = [], []
        planner = self._planner_with_sink(calls, events.append, fail=True)
        result = planner.execute_dag([_node("a")], task_id="task-10")
        self.assertFalse(result.ok)
        self.assertEqual(events[0]["state"], "failed")

    def test_cancelled_run_announces_cancelled(self):
        import threading

        events, calls = [], []
        planner = self._planner_with_sink(calls, events.append)
        cancel = threading.Event()
        cancel.set()
        result = planner.execute_dag([_node("a")], task_id="task-11",
                                     cancel_event=cancel)
        self.assertTrue(result.cancelled)
        self.assertEqual(calls, [])
        self.assertEqual(events[0]["state"], "cancelled")

    def test_broken_sink_never_changes_the_result(self):
        def sink(_event):
            raise RuntimeError("inbox is down")

        calls = []
        planner = self._planner_with_sink(calls, sink)
        result = planner.execute_dag([_node("a")], task_id="task-12")
        self.assertTrue(result.ok)
        self.assertEqual(result.statuses["a"], COMPLETED)


if __name__ == "__main__":
    unittest.main()
