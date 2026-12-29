"""Tests for core/tool_gateway.py — unified capability gateway and execution contracts."""
from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import patch

from core import outcome
from core.tool_gateway import (
    ExecutionContext,
    ToolGateway,
    compute_args_digest,
    parse_outcome,
    strip_null_args,
)


class _DummyActionRegistry:
    def __init__(self):
        self.calls = []

    def has(self, name: str) -> bool:
        return name == "demo_action"

    def scheduling(self, name: str):
        return "WHEN_IDLE" if name == "demo_action" else None

    def run(self, name: str, args: dict, ctx: dict) -> str:
        self.calls.append((name, args, ctx))
        return outcome.done(name, count=len(args))


class _DummyPluginRegistry:
    def has(self, name: str) -> bool:
        return name == "demo_plugin"

    def scheduling(self, name: str):
        return None

    def run(self, name: str, args: dict, player=None, session_memory=None) -> str:
        return outcome.unverified(name, "awaiting_ui")


class ToolGatewayTests(unittest.TestCase):
    def test_strip_null_args_drops_only_none_values(self):
        cleaned = strip_null_args({"a": 1, "b": None, "c": "", "d": False})
        self.assertEqual(cleaned, {"a": 1, "c": "", "d": False})
        self.assertEqual(strip_null_args(None), {})

    def test_execution_context_binds_deterministic_digest(self):
        d1 = compute_args_digest("open_app", {"b": 2, "a": 1})
        d2 = compute_args_digest("open_app", {"a": 1, "b": 2})
        self.assertEqual(d1, d2)
        ctx = ExecutionContext.create("open_app", {"a": 1, "b": 2}, workspace="ws")
        self.assertEqual(ctx.approved_digest, d1)
        self.assertEqual(ctx.workspace, "ws")
        self.assertEqual(len(ctx.correlation_id), 12)

    def test_parse_outcome_extracts_status_and_reason(self):
        raw = outcome.failed("file_controller", "permission_denied", path="x")
        parsed = parse_outcome(raw, duration_ms=12.34, correlation_id="abc123")
        self.assertEqual(parsed.status, outcome.FAILED)
        self.assertEqual(parsed.reason_code, "permission_denied")
        self.assertTrue(parsed.retryable)

    def test_dispatch_routes_inline_action_plugin_mcp_and_unknown(self):
        gw = ToolGateway()

        async def _inline(args, ctx):
            return outcome.done("inline_ok", cid=ctx.correlation_id, x=args["x"])

        gw.register_inline("inline_tool", _inline, scheduling="SILENT")
        actions = _DummyActionRegistry()
        plugins = _DummyPluginRegistry()
        mcp = {"mcp_tool": {"handler": lambda args: f"mcp:{args.get('q')}"}}

        async def _run():
            with patch("core.tool_usage.note"):
                r_in = await gw.dispatch("inline_tool", {"x": 5, "drop": None})
                r_act = await gw.dispatch("demo_action", {"k": "v"}, action_registry=actions)
                r_plg = await gw.dispatch("demo_plugin", {}, plugin_registry=plugins)
                r_mcp = await gw.dispatch("mcp_tool", {"q": "hi"}, mcp_tools=mcp)
                r_unk = await gw.dispatch("missing_tool", {})
            return r_in, r_act, r_plg, r_mcp, r_unk

        r_in, r_act, r_plg, r_mcp, r_unk = asyncio.run(_run())
        self.assertEqual(r_in.status, outcome.DONE)
        self.assertEqual(r_in.scheduling, "SILENT")
        self.assertEqual(r_act.status, outcome.DONE)
        self.assertEqual(r_act.scheduling, "WHEN_IDLE")
        self.assertEqual(r_plg.status, outcome.UNVERIFIED)
        self.assertEqual(r_mcp.raw_result, "mcp:hi")
        self.assertIn("Unknown tool", r_unk.raw_result)
        self.assertEqual(len(gw.recent_events()), 5)
        self.assertEqual(gw.recent_events()[0].source, "inline")

    def test_dispatch_respects_cancellation_and_timeout(self):
        gw = ToolGateway()

        async def _slow(_args, _ctx):
            await asyncio.sleep(0.5)
            return "late"

        gw.register_inline("slow_tool", _slow)
        ev = threading.Event()
        ev.set()
        ctx_cancel = ExecutionContext.create("slow_tool", {}, cancel_event=ev)
        ctx_timeout = ExecutionContext.create("slow_tool", {}, timeout_s=0.02)

        async def _run():
            with patch("core.tool_usage.note"), patch("core.failures.note"):
                rc = await gw.dispatch("slow_tool", {}, context=ctx_cancel)
                rt = await gw.dispatch("slow_tool", {}, context=ctx_timeout)
            return rc, rt

        rc, rt = asyncio.run(_run())
        self.assertEqual(rc.status, outcome.FAILED)
        self.assertEqual(rc.reason_code, "cancelled")
        # A timeout is outcome-unknown (issue #148): the await was cancelled,
        # the work may not have been. Never a plain failure, never retryable.
        self.assertEqual(rt.status, outcome.UNVERIFIED)
        self.assertEqual(rt.reason_code, "outcome_unknown")
        self.assertFalse(rt.retryable)
        self.assertIn("timed out", rt.raw_result)


if __name__ == "__main__":
    unittest.main()
