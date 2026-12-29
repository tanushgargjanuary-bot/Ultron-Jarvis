"""Issue #148: a timeout is outcome-unknown, not a retryable failure.

Cancelling the await does not stop an executor thread that already
started, and retrying a non-idempotent tool can duplicate the side
effect. These tests prove: the gateway reports timeouts as
unverified/outcome_unknown with retryable=False; the underlying work
runs exactly once; and the planner refuses to reflect-and-retry an
outcome-unknown failure for a non-read-only tool (while read-only
tools may still retry).
"""

from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace

from core import outcome
from core.tool_gateway import ExecutionContext, ToolGateway
from custom_jarvis.planner import AutonomousPlanner
from custom_jarvis.tools import ToolRegistry, ToolResult


class _SlowActionRegistry:
    """Action-registry stand-in: records calls, blocks past the timeout."""

    def __init__(self, delay=1.2):
        self.calls = []
        self.delay = delay

    def has(self, name):
        return name == "slow_tool"

    def scheduling(self, name):
        return None

    def run(self, name, args, ctx):
        self.calls.append(name)
        time.sleep(self.delay)
        return "finished"


class GatewayTimeoutTests(unittest.TestCase):
    def _dispatch(self, gateway, registry, timeout_s=0.2):
        ctx = ExecutionContext.create("slow_tool", {}, timeout_s=timeout_s)
        return asyncio.run(gateway.dispatch(
            "slow_tool", {}, context=ctx, action_registry=registry,
            track_usage=False))

    def test_sync_timeout_is_outcome_unknown_not_retryable(self):
        registry = _SlowActionRegistry()
        result = self._dispatch(ToolGateway(), registry)
        print(f"::error::DIAG gw-sync: status={result.status} "
              f"code={result.reason_code} retryable={result.retryable}")
        self.assertEqual(result.status, outcome.UNVERIFIED)
        self.assertEqual(result.reason_code, "outcome_unknown")
        self.assertFalse(result.retryable)
        self.assertIn("do not repeat", result.raw_result)
        # The executor thread finishes its single run; nothing re-executes.
        time.sleep(1.4)
        self.assertEqual(registry.calls, ["slow_tool"])

    def test_async_timeout_is_outcome_unknown(self):
        calls = []

        async def handler(args, ctx):
            calls.append("ran")
            await asyncio.sleep(2)
            return "finished"

        gateway = ToolGateway()
        gateway.register_inline("slow_tool", handler)
        result = self._dispatch(gateway, None)
        self.assertEqual(result.status, outcome.UNVERIFIED)
        self.assertEqual(result.reason_code, "outcome_unknown")
        self.assertEqual(calls, ["ran"])

    def test_fast_handler_unaffected(self):
        registry = _SlowActionRegistry(delay=0)
        result = self._dispatch(ToolGateway(), registry, timeout_s=5)
        self.assertNotEqual(result.status, outcome.UNVERIFIED)
        self.assertEqual(registry.calls, ["slow_tool"])


class _StubBrain:
    def __init__(self, actions):
        self.actions = list(actions)
        self.reflections = 0

    def reflect_and_correct(self, **kwargs):
        self.reflections += 1
        action = self.actions.pop(0) if self.actions else "ABORT"
        return SimpleNamespace(action=action, explanation="stub",
                               new_tool_name=None, new_tool_args=None)


class _UnknownRegistry(ToolRegistry):
    def __init__(self, readonly=False):
        super().__init__()
        self.calls = []
        self._readonly = readonly

    def is_read_only(self, name):
        return self._readonly

    def execute(self, name, **kwargs):  # noqa: ARG002 - planner-shaped
        self.calls.append(name)
        return ToolResult(
            False, error="timed out; outcome unknown",
            metadata={"outcome_unknown": True})


class PlannerTimeoutGateTests(unittest.TestCase):
    def test_non_idempotent_unknown_is_never_retried(self):
        brain = _StubBrain(["RETRY_WITH_NEW_ARGS"])
        registry = _UnknownRegistry(readonly=False)
        planner = AutonomousPlanner(
            brain=brain, tool_registry=registry, verbose=False)
        result = planner.execute(
            "write the file",
            prepared_steps=[{"tool_name": "write_file",
                             "tool_args": {"path": "x"}}])
        self.assertFalse(result.success)
        self.assertEqual(registry.calls, ["write_file"])  # exactly once
        self.assertEqual(brain.reflections, 0)            # never even reflected

    def test_read_only_unknown_may_still_retry(self):
        brain = _StubBrain(["RETRY_WITH_NEW_ARGS", "ABORT"])
        registry = _UnknownRegistry(readonly=True)
        planner = AutonomousPlanner(
            brain=brain, tool_registry=registry, verbose=False)
        result = planner.execute(
            "list files",
            prepared_steps=[{"tool_name": "list_dir",
                             "tool_args": {"path": "."}}])
        self.assertFalse(result.success)  # stub ABORT on second reflection
        self.assertEqual(registry.calls, ["list_dir", "list_dir"])
        self.assertEqual(brain.reflections, 2)


if __name__ == "__main__":
    unittest.main()
