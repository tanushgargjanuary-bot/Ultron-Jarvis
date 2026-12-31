"""Issue #163: the DAG executor runs validated graphs and resumes safely.

Fail-closed semantics under test: invalid graphs never run; a failed
or unverified dependency blocks (never silently skips) its dependents;
retries and timeout-retries happen only for known-idempotent nodes;
contract and authorization refusals stop a node before its tool runs;
a resumed run never re-runs completed work.
"""

from __future__ import annotations

import json
import threading
import unittest

from core.auth_context import AuthRegistry
from core.capability_contract import CapabilityContract
from custom_jarvis.task_dag import TaskNode
from custom_jarvis.task_dag_executor import (
    BLOCKED,
    CANCELLED,
    COMPLETED,
    FAILED,
    OUTCOME_UNKNOWN,
    UNVERIFIED,
    DagExecutor,
    completed_from_checkpoint,
)


def node(node_id, deps=(), **kw):
    kw.setdefault("args", {"path": f"{node_id}.txt"})
    return TaskNode(node_id=node_id, tool_name=kw.pop("tool_name", "tool"),
                    depends_on=tuple(deps), **kw)


class Recorder:
    """run_tool fake: records calls; outcomes scripted per node id."""

    def __init__(self, script=None):
        self.calls = []
        self.script = script or {}

    def __call__(self, nd):
        self.calls.append(nd.node_id)
        outcome = self.script.get(nd.node_id, True)
        if callable(outcome):
            return outcome(nd)
        if isinstance(outcome, list):
            step = outcome.pop(0)
            if isinstance(step, BaseException):
                raise step
            return step
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class DagExecutorTests(unittest.TestCase):
    def test_chain_runs_in_dependency_order(self):
        rec = Recorder()
        result = DagExecutor(rec).run([node("a"), node("b", ["a"]),
                                       node("c", ["b"])])
        self.assertTrue(result.ok)
        self.assertEqual(rec.calls, ["a", "b", "c"])
        self.assertEqual(result.statuses,
                         {"a": COMPLETED, "b": COMPLETED, "c": COMPLETED})

    def test_failed_dependency_blocks_dependents_not_siblings(self):
        rec = Recorder({"b": False})
        result = DagExecutor(rec).run([
            node("a"), node("b", ["a"]), node("c", ["a"]), node("d", ["b", "c"])])
        self.assertFalse(result.ok)
        self.assertEqual(result.statuses["b"], FAILED)
        self.assertEqual(result.statuses["c"], COMPLETED)
        self.assertEqual(result.statuses["d"], BLOCKED)
        self.assertNotIn("d", rec.calls)

    def test_invalid_graph_raises_before_anything_runs(self):
        rec = Recorder()
        with self.assertRaises(ValueError):
            DagExecutor(rec).run([node("a", ["b"]), node("b", ["a"])])
        self.assertEqual(rec.calls, [])

    def test_retry_only_for_known_idempotent_nodes(self):
        rec = Recorder({"a": [False, False, True]})
        result = DagExecutor(rec).run(
            [node("a", idempotent=True, max_attempts=3)])
        self.assertEqual(result.statuses["a"], COMPLETED)
        self.assertEqual(result.attempts["a"], 3)

        rec2 = Recorder({"a": [False, True]})
        result2 = DagExecutor(rec2).run([node("a", max_attempts=3)])
        self.assertEqual(result2.statuses["a"], FAILED)
        self.assertEqual(result2.attempts["a"], 1)

    def test_timeout_is_outcome_unknown_and_not_blindly_retried(self):
        rec = Recorder({"a": TimeoutError("slow"), "b": True})
        result = DagExecutor(rec).run([node("a"), node("b", ["a"])])
        self.assertEqual(result.statuses["a"], OUTCOME_UNKNOWN)
        self.assertEqual(result.attempts["a"], 1)
        self.assertEqual(result.statuses["b"], BLOCKED)

    def test_timeout_retries_when_known_idempotent(self):
        rec = Recorder({"a": [TimeoutError("slow"), True]})
        result = DagExecutor(rec).run(
            [node("a", idempotent=True, max_attempts=2)])
        self.assertEqual(result.statuses["a"], COMPLETED)
        self.assertEqual(result.attempts["a"], 2)

    def test_contract_refusal_never_calls_the_tool(self):
        contracts = {"tool": CapabilityContract(
            name="tool", required_args=("path", "mode"))}
        rec = Recorder()
        result = DagExecutor(rec, contracts=contracts).run([node("a")])
        self.assertEqual(result.statuses["a"], FAILED)
        self.assertIn("contract refusal", result.errors["a"])
        self.assertEqual(rec.calls, [])

    def test_unknown_capability_is_refused(self):
        rec = Recorder()
        result = DagExecutor(rec, contracts={}).run([node("a")])
        self.assertEqual(result.statuses["a"], FAILED)
        self.assertEqual(rec.calls, [])

    def test_authorization_runs_under_a_bound_context(self):
        registry = AuthRegistry()
        rec = Recorder()
        result = DagExecutor(rec, auth_registry=registry,
                             task_id="task-7").run([node("a")])
        self.assertEqual(result.statuses["a"], COMPLETED)
        self.assertEqual(rec.calls, ["a"])

    def test_authorization_refusal_stops_the_node(self):
        registry = AuthRegistry()
        registry.validate = lambda *a, **k: (False, "boom")  # noqa: ARG005
        rec = Recorder()
        result = DagExecutor(rec, auth_registry=registry).run([node("a")])
        self.assertEqual(result.statuses["a"], FAILED)
        self.assertIn("authorization refused", result.errors["a"])
        self.assertEqual(rec.calls, [])

    def test_postcondition_without_verifier_is_unverified(self):
        rec = Recorder()
        result = DagExecutor(rec).run(
            [node("a", postcondition="file exists"), node("b", ["a"])])
        self.assertEqual(result.statuses["a"], UNVERIFIED)
        self.assertEqual(result.statuses["b"], BLOCKED)

    def test_postcondition_verdict_gates_completion(self):
        rec = Recorder()
        exc = DagExecutor(rec, verifier=lambda nd, out: nd.node_id == "a")
        result = exc.run([node("a", postcondition="p"),
                          node("b", ["a"], postcondition="p")])
        self.assertEqual(result.statuses["a"], COMPLETED)
        self.assertEqual(result.statuses["b"], UNVERIFIED)

    def test_resume_never_reruns_completed_work(self):
        first = DagExecutor(Recorder({"b": False})).run(
            [node("a"), node("b", ["a"]), node("c", ["b"])])
        self.assertEqual(completed_from_checkpoint(first.to_checkpoint()), {"a"})

        rec = Recorder()
        second = DagExecutor(rec, completed=first.to_checkpoint(),
                             task_id=first.task_id).run(
            [node("a"), node("b", ["a"]), node("c", ["b"])])
        self.assertTrue(second.ok)
        self.assertEqual(rec.calls, ["b", "c"])  # "a" not re-run

    def test_checkpoint_callback_receives_json_safe_states(self):
        states = []
        DagExecutor(Recorder(), on_checkpoint=states.append).run(
            [node("a"), node("b", ["a"])])
        self.assertTrue(states)
        json.dumps(states[-1])  # must serialize as-is
        self.assertEqual(states[-1]["statuses"]["b"], COMPLETED)

    def test_parallel_level_completes(self):
        rec = Recorder()
        result = DagExecutor(rec, parallel=True).run(
            [node("a"), node("b", ["a"]), node("c", ["a"]), node("d", ["b", "c"])])
        self.assertTrue(result.ok)
        self.assertEqual(sorted(rec.calls), ["a", "b", "c", "d"])


class DagCancellationTests(unittest.TestCase):
    """#163: cancel starts no new work and never rewrites real outcomes."""

    def test_preset_cancel_runs_nothing(self):
        rec = Recorder()
        cancel = threading.Event()
        cancel.set()
        result = DagExecutor(rec, cancel_event=cancel).run(
            [node("a"), node("b", ["a"])])
        self.assertEqual(rec.calls, [])
        self.assertEqual(result.statuses, {"a": CANCELLED, "b": CANCELLED})
        self.assertTrue(result.cancelled)
        self.assertFalse(result.ok)

    def test_cancel_mid_run_stops_later_nodes(self):
        cancel = threading.Event()

        def first(_nd):
            cancel.set()
            return True

        rec = Recorder({"a": first})
        result = DagExecutor(rec, cancel_event=cancel).run(
            [node("a"), node("b", ["a"]), node("c", ["b"])])
        self.assertEqual(rec.calls, ["a"])
        self.assertEqual(result.statuses["a"], COMPLETED)
        self.assertEqual(result.statuses["b"], CANCELLED)
        self.assertEqual(result.statuses["c"], CANCELLED)
        self.assertTrue(result.cancelled)
        self.assertFalse(result.ok)

    def test_cancel_between_attempts_prevents_retry(self):
        cancel = threading.Event()

        def fail_once(_nd):
            cancel.set()
            return False

        rec = Recorder({"a": fail_once})
        result = DagExecutor(rec, cancel_event=cancel).run(
            [node("a", idempotent=True, max_attempts=3)])
        self.assertEqual(rec.calls, ["a"])          # no blind retry
        self.assertEqual(result.statuses["a"], CANCELLED)
        self.assertEqual(result.attempts["a"], 1)

    def test_in_flight_node_reports_its_real_outcome(self):
        started = threading.Event()
        release = threading.Event()
        cancel = threading.Event()

        def blocking(_nd):
            started.set()
            release.wait(10)
            return True

        rec = Recorder({"a": blocking})
        holder = {}
        thread = threading.Thread(
            target=lambda: holder.setdefault(
                "r", DagExecutor(rec, cancel_event=cancel).run([node("a")])))
        thread.start()
        self.assertTrue(started.wait(10))
        cancel.set()
        release.set()
        thread.join(10)
        result = holder["r"]
        # Work already running when cancel landed finished truthfully;
        # nothing was stopped, so nothing claims to be cancelled.
        self.assertEqual(result.statuses["a"], COMPLETED)
        self.assertFalse(result.cancelled)
        self.assertTrue(result.ok)

    def test_cancelled_nodes_stay_pending_in_plan_record(self):
        from custom_jarvis.task_dag_executor import plan_record_from_checkpoint

        cancel = threading.Event()
        cancel.set()
        nodes = [node("a")]
        result = DagExecutor(Recorder(), cancel_event=cancel).run(nodes)
        record = plan_record_from_checkpoint(result.to_checkpoint(), nodes)
        self.assertEqual(record["steps"][0]["status"], "pending")


if __name__ == "__main__":
    unittest.main()
