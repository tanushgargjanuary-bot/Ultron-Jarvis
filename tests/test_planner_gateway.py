"""Issue #162: planner execution can route through core.tool_gateway.

GatewayPlannerTools preserves the planner's ToolResult surface —
including metadata the gateway's text outcome cannot carry — while
gaining ExecutionContext/audit/telemetry. Delegated attributes
(on_approval) still land on the wrapped registry, contract pre-flight
still refuses before the gateway is involved, and the planner's
opt-in flag wires it together end to end.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from custom_jarvis import plan_state
from custom_jarvis.planner import AutonomousPlanner
from custom_jarvis.planner_gateway import GatewayPlannerTools
from custom_jarvis.tools import ToolRegistry, ToolResult


def _registry(calls):
    registry = ToolRegistry()

    @registry.register(name="verified_tool")
    def verified_tool(path):
        calls.append(path)
        return ToolResult(True, output=f"wrote {path}",
                          metadata={"verification": "verified",
                                    "artifact_sha256": "abc"})

    @registry.register(name="blocked_tool")
    def blocked_tool():
        calls.append("blocked")
        return ToolResult(False, error="needs human",
                          metadata={"requires_user_action": True})

    @registry.register(name="plain_tool")
    def plain_tool(text=""):
        calls.append(text)
        return f"echo {text}"

    return registry


def setUpModule():
    # Executing tools through the gateway notes their usage, which persists
    # through config_manager into the owner's config/api_keys.json. Redirect
    # it at a temp folder for this module (scripts/verify.py stray check),
    # and drain the usage queue in tearDownModule while still redirected.
    global _CONFIG_TEMP, _CONFIG_PATCHERS
    from memory import config_manager as settings
    _CONFIG_TEMP = tempfile.TemporaryDirectory()
    folder = Path(_CONFIG_TEMP.name)
    _CONFIG_PATCHERS = []
    for attr, value in (("CONFIG_DIR", folder),
                        ("CONFIG_FILE", folder / "api_keys.json")):
        patcher = patch.object(settings, attr, value)
        patcher.start()
        _CONFIG_PATCHERS.append(patcher)


def tearDownModule():
    from core import tool_usage
    tool_usage.settle(2.0)
    for patcher in reversed(_CONFIG_PATCHERS):
        patcher.stop()
    _CONFIG_TEMP.cleanup()


class GatewayPlannerToolsTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.registry = _registry(self.calls)
        self.tools = GatewayPlannerTools(self.registry)

    def test_success_preserves_result_and_metadata(self):
        result = self.tools.execute("verified_tool", path="a.txt")
        self.assertTrue(result.success)
        self.assertEqual(result.output, "wrote a.txt")
        self.assertEqual(result.metadata["verification"], "verified")
        self.assertEqual(result.metadata["artifact_sha256"], "abc")

    def test_failure_preserves_error_and_metadata(self):
        result = self.tools.execute("blocked_tool")
        self.assertFalse(result.success)
        self.assertEqual(result.error, "needs human")
        self.assertTrue(result.metadata["requires_user_action"])

    def test_plain_return_value_still_wraps(self):
        result = self.tools.execute("plain_tool", text="hi")
        self.assertTrue(result.success)
        self.assertEqual(result.output, "echo hi")

    def test_unknown_tool_is_a_clean_failure(self):
        result = self.tools.execute("ghost_tool")
        self.assertFalse(result.success)
        self.assertIn("not registered", result.error)

    def test_list_tools_delegates(self):
        names = {row["name"] for row in self.tools.list_tools()}
        self.assertIn("verified_tool", names)

    def test_attribute_writes_land_on_the_wrapped_registry(self):
        sentinel = object()
        self.tools.on_approval = sentinel
        self.assertIs(self.registry.on_approval, sentinel)
        self.assertIs(self.tools.on_approval, sentinel)

    def test_gateway_telemetry_records_the_call(self):
        self.tools.execute("plain_tool", text="x")
        events = self.tools._gateway.recent_events()
        self.assertEqual([e.tool for e in events], ["plain_tool"])


class PlannerGatewayIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.registry = _registry(self.calls)
        brain = MagicMock()
        brain.reflect_and_correct.return_value = MagicMock(
            action="ABORT", explanation="stop", new_tool_name=None,
            new_tool_args=None)
        self.planner = AutonomousPlanner(
            brain=brain, tool_registry=self.registry, verbose=False,
            route_through_gateway=True)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.object(plan_state, "FOLDER", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_planner_executes_through_gateway(self):
        result = self.planner.execute(
            "write it",
            prepared_steps=[{"tool_name": "verified_tool",
                             "tool_args": {"path": "a.txt"}}])
        self.assertTrue(result.success)
        self.assertEqual(self.calls, ["a.txt"])
        self.assertIsInstance(self.planner.tool_registry, GatewayPlannerTools)

    def test_contract_refusal_still_preempts_the_gateway(self):
        result = self.planner.execute(
            "write it",
            prepared_steps=[{"tool_name": "verified_tool", "tool_args": {}}])
        self.assertFalse(result.success)
        self.assertEqual(self.calls, [])  # gateway never reached


class ServiceWiringTests(unittest.TestCase):
    def test_service_planner_routes_through_gateway_by_default(self):
        """Issue #162 default flip lives at the service construction site."""
        src = (Path(__file__).resolve().parents[1]
               / "custom_jarvis" / "service.py").read_text(encoding="utf-8")
        self.assertIn("route_through_gateway=True", src)
        self.assertIn("route_recorder=LIVE_RECORDER", src)


if __name__ == "__main__":
    unittest.main()
