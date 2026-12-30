"""Issue #164: a human approval mints a task-bound authorization envelope.

run_approved (core/custom_gate.py) now carries an AuthorizationContext
on the frozen call — _auth_context, never inside model args — bound to
the approved tool+args digest, expiring with the receipt. Routine
calls mint nothing: no human approved them, so no envelope claims
otherwise. Revocation fails closed at validate time.
"""

from __future__ import annotations

import asyncio
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import custom_gate


def _resp(id, name, response):
    return SimpleNamespace(id=id, name=name, response=response)


class GateAuthContextTests(unittest.TestCase):
    def _approved_run(self, name, args, call_id="9"):
        """Drive dispatch until the human 'accepts'; return what the handler saw."""
        captured = {}

        async def handler(fc):
            captured["fc"] = fc
            return _resp(fc.id, fc.name, {"result": "ran"})

        def fake_request(key, title, detail, run):
            captured["run"] = run
            return "awaiting confirmation"

        async def go():
            fc = SimpleNamespace(id=call_id, name=name, args=dict(args))
            with patch("core.confirm.pending_title", return_value=None), \
                    patch("core.confirm.request", fake_request):
                await custom_gate.dispatch(fc, handler, None, _resp)
                worker = threading.Thread(target=captured["run"], daemon=True)
                worker.start()
                for _ in range(200):
                    if "fc" in captured:
                        break
                    await asyncio.sleep(0.02)
                worker.join(timeout=5)
            return captured.get("fc")

        return asyncio.run(go())

    def test_approved_call_carries_a_bound_envelope(self):
        fc = self._approved_run("computer_settings", {"action": "restart"})
        self.assertIsNotNone(fc, "handler never ran after approval")
        ctx = custom_gate.auth_context_for(fc)
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx.capability_id, "computer_settings")
        self.assertEqual(ctx.principal, "owner")
        self.assertEqual(ctx.task_id, "voice:9")
        self.assertEqual(ctx.approval_receipt,
                         getattr(fc, "_approval_token", None))
        ok, why = custom_gate._AUTH_REGISTRY.validate(
            ctx, capability_id="computer_settings", action=ctx.action,
            args={"action": "restart"})
        self.assertTrue(ok, why)
        # The envelope is bound to the approved arguments, not just the tool.
        ok, why = custom_gate._AUTH_REGISTRY.validate(
            ctx, capability_id="computer_settings", action=ctx.action,
            args={"action": "shutdown"})
        self.assertFalse(ok)
        self.assertIn("digest", why)

    def test_revocation_fails_closed_after_approval(self):
        fc = self._approved_run("computer_settings", {"action": "restart"},
                                call_id="10")
        ctx = custom_gate.auth_context_for(fc)
        self.assertEqual(custom_gate.revoke_task_auth("voice:10"), 1)
        ok, why = custom_gate._AUTH_REGISTRY.validate(
            ctx, capability_id="computer_settings", action=ctx.action,
            args={"action": "restart"})
        self.assertFalse(ok)
        self.assertIn("revoked", why)

    def test_routine_call_mints_no_envelope(self):
        seen = {}

        async def handler(fc):
            seen["ctx"] = custom_gate.auth_context_for(fc)
            return _resp(fc.id, fc.name, {"result": "ran"})

        async def go():
            fc = SimpleNamespace(id="3", name="system_status", args={})
            with patch("core.confirm.pending_title", return_value=None):
                return await custom_gate.dispatch(fc, handler, None, _resp)

        out = asyncio.run(go())
        self.assertEqual(out.response["result"], "ran")
        self.assertIsNone(seen["ctx"])


class GatewayCarriageTests(unittest.TestCase):
    """Issue #164: the envelope rides ExecutionContext to handlers."""

    def test_execution_context_carries_authorization_context(self):
        from core.auth_context import mint
        from core.tool_gateway import ExecutionContext

        ctx = mint(task_id="voice:9", principal="owner",
                   capability_id="computer_settings", action="restart",
                   args={"action": "restart"}, ttl_s=600.0, now=1000.0)
        execution = ExecutionContext.create(
            "computer_settings", {"action": "restart"},
            authorization_context=ctx)
        self.assertIs(execution.authorization_context, ctx)

    def test_execution_context_defaults_to_no_authorization(self):
        from core.tool_gateway import ExecutionContext

        execution = ExecutionContext.create("system_status", {})
        self.assertIsNone(execution.authorization_context)

    def test_main_forwards_envelope_from_frozen_call(self):
        from pathlib import Path

        main_src = (Path(__file__).resolve().parents[1] / "main.py").read_text(
            encoding="utf-8")
        self.assertIn(
            'authorization_context=getattr(fc, "_auth_context", None)', main_src)
        self.assertIn(
            '"authorization_context": getattr(fc, "_auth_context", None)',
            main_src)


if __name__ == "__main__":
    unittest.main()
