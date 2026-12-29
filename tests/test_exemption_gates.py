"""Issue #145: the two whole-tool policy exemptions, proven at their gates.

policy.BYPASS_TOOLS lets `custom_jarvis` and `system_prompt` skip the
tier tables on the claim that each carries its own gate. Comments are
not proof, so both routes are exercised here at the boundary a model
call actually crosses:

- planner route: ControlledRegistry must refuse every non-read-only
  (and every unknown) tool without an approving callback, in preview,
  and when cancelled — direct registry invocation included;
- service.approve: no player means nobody to ask, so it refuses; a
  pending banner refuses; only the test override decides by itself;
- system_prompt: a forged channel=panel first confirmation changes
  nothing and still needs the button press (the deep suite is
  tests/test_prompt_gate.py + tests/test_self_modify_gate.py, run
  alongside this file in CI batches).

The exemption itself is pinned: if BYPASS_TOOLS ever changes, this file
must be updated deliberately with the new gate proof.
"""

from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import policy
from custom_jarvis.runtime import ControlledRegistry
from custom_jarvis.tools import ToolResult

try:
    from tempprompt import WithATemporaryPrompt
except ImportError:  # imported as tests.test_exemption_gates
    from tests.tempprompt import WithATemporaryPrompt

try:
    from custom_jarvis.service import CustomService
    _SERVICE_OK = True
except Exception:  # noqa: BLE001 - planner stack unavailable in this env
    CustomService = None
    _SERVICE_OK = False


class _FakeInner:
    def __init__(self):
        self.calls = []

    def execute(self, name, **kwargs):
        self.calls.append((name, kwargs))
        return ToolResult(True, output="ran")


class ControlledRegistryGateTests(unittest.TestCase):
    def _registry(self, approve=None):
        inner = _FakeInner()
        return ControlledRegistry(inner, approve), inner

    def test_mutation_without_any_approve_callback_is_blocked(self):
        registry, inner = self._registry(None)
        result = registry.execute("write_file", path="x", content="y")
        self.assertFalse(result.success)
        self.assertEqual(result.metadata["error_code"], "DENIED")
        self.assertEqual(inner.calls, [])

    def test_mutation_with_refusing_callback_is_blocked(self):
        registry, inner = self._registry(lambda name, args: False)
        result = registry.execute("execute_command", command="echo hi")
        self.assertFalse(result.success)
        self.assertEqual(inner.calls, [])

    def test_mutation_with_approving_callback_runs_once(self):
        seen = []

        def approve(name, args):
            seen.append((name, args))
            return True

        registry, inner = self._registry(approve)
        result = registry.execute("write_file", path="x", content="y")
        self.assertTrue(result.success)
        self.assertEqual(seen, [("write_file", {"path": "x", "content": "y"})])
        self.assertEqual(len(inner.calls), 1)

    def test_read_only_tool_runs_without_callback(self):
        registry, inner = self._registry(None)
        result = registry.execute("read_file", path="x")
        self.assertTrue(result.success)
        self.assertEqual(len(inner.calls), 1)

    def test_unknown_tool_is_gated_like_a_mutation(self):
        registry, inner = self._registry(None)
        result = registry.execute("no_such_tool", anything=1)
        self.assertFalse(result.success)
        self.assertEqual(inner.calls, [])

    def test_preview_blocks_even_read_only_tools(self):
        registry, inner = self._registry(lambda name, args: True)
        registry.preview = True
        result = registry.execute("read_file", path="x")
        self.assertFalse(result.success)
        self.assertEqual(result.metadata["error_code"], "PREVIEW")
        self.assertEqual(inner.calls, [])

    def test_cancelled_blocks_before_approval(self):
        registry, inner = self._registry(lambda name, args: True)
        registry.cancelled.set()
        result = registry.execute("write_file", path="x")
        self.assertFalse(result.success)
        self.assertEqual(result.metadata["error_code"], "CANCELLED")
        self.assertEqual(inner.calls, [])


@unittest.skipUnless(_SERVICE_OK, "custom_jarvis.service not importable here")
class ServiceApproveTests(unittest.TestCase):
    def _service(self):
        svc = CustomService.__new__(CustomService)
        svc.approval_override = None
        svc.player = None
        svc.control = SimpleNamespace(cancelled=threading.Event())
        return svc

    def test_no_player_means_nobody_to_ask_so_it_refuses(self):
        svc = self._service()
        self.assertFalse(svc.approve("write_file", {"path": "x"}))

    def test_override_decides_by_itself_when_present(self):
        svc = self._service()
        svc.approval_override = lambda name, args: True
        self.assertTrue(svc.approve("write_file", {}))
        svc.approval_override = lambda name, args: False
        self.assertFalse(svc.approve("write_file", {}))

    def test_pending_banner_refuses_a_second_ask(self):
        svc = self._service()
        svc.player = object()
        with patch("core.confirm.pending_title", return_value="busy"):
            self.assertFalse(svc.approve("write_file", {"path": "x"}))


class PromptChannelForgeryTests(WithATemporaryPrompt):
    def test_forged_panel_channel_first_still_needs_the_press(self):
        proposal = self.stage()
        said = self.call(action="confirm", proposal=proposal,
                         channel="panel")
        self.assertTrue(self.unchanged(), "words alone applied nothing")
        self.assertNotIn("Applied", said)
        from core import confirm as hud

        self.assertTrue(hud.pending_title(), "the banner is the decision")
        self.click(False)
        self.assertTrue(self.unchanged(), "cancel applied nothing")

    def test_approval_needs_the_press_not_just_the_words(self):
        proposal = self.stage()
        self.call(action="confirm", proposal=proposal)
        self.assertTrue(self.unchanged(), "before the press: no change")
        self.click(True)
        self.assertFalse(self.unchanged(), "the press applied it")


class BypassInventoryTests(unittest.TestCase):
    def test_exemptions_are_exactly_the_two_documented_tools(self):
        self.assertEqual(
            set(policy.BYPASS_TOOLS), {"custom_jarvis", "system_prompt"})

    def test_exemption_is_at_the_tier_layer_only(self):
        # The bypass returns routine-allow from classify; the compensating
        # gates are proven behaviourally above (registry/service/prompt).
        decision = policy.decide("custom_jarvis", {"action": "anything"})
        self.assertTrue(decision.allow)
        self.assertIs(decision.tier, policy.Tier.ROUTINE)


if __name__ == "__main__":
    unittest.main()
