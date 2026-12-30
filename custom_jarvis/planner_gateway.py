"""Route planner tool execution through the unified gateway (#162).

The voice/main path already executes through core.tool_gateway
(ExecutionContext with args digest, timeout, outcome contract, audit);
the planner path called ToolRegistry.execute directly. This adapter
closes that seam without breaking the planner's synchronous,
ToolResult-shaped interface:

* every call registers the underlying tool as a gateway inline handler
  and dispatches with a fresh ExecutionContext (approved-args digest,
  timeout), so telemetry/audit/outcome parsing apply identically;
* the handler stashes the registry's ToolResult by correlation id, so
  planner-consumed metadata (verification, evidence, backup_id,
  requires_user_action, ...) survives the text-shaped gateway outcome
  untouched — the gateway never has to understand tool results;
* calls the gateway itself refuses (unknown tool, exception before the
  handler ran) come back as synthesized ToolResults carrying the
  gateway status, so the planner's failure/reflection path sees one
  uniform shape.

Attribute access for anything else (engine, on_approval, begin_plan)
delegates to the wrapped registry, so wrappers such as
ControlledRegistry keep their approval behaviour when the planner
swaps its on_approval observer.

Timeout honesty: the gateway preempts awaitable handlers at timeout;
synchronous registry handlers run to completion on the dispatch
thread, exactly as a direct execute() did before. The #148
outcome_unknown rule therefore applies where preemption is possible
and is documented, not silently assumed, elsewhere.

execute() must be called from synchronous code (no running event
loop): each call drives one dispatch on its own loop.
"""

from __future__ import annotations

import asyncio

from core.tool_gateway import ExecutionContext, ToolGateway
from custom_jarvis.tools import ToolResult


class GatewayPlannerTools:
    """ToolRegistry-shaped facade executing via core.tool_gateway."""

    def __init__(self, registry, *, timeout_s: float = 120.0):
        self._registry = registry
        self._gateway = ToolGateway()
        self._timeout_s = float(timeout_s)
        self._results: dict[str, ToolResult] = {}

    # -- delegation: engine, on_approval, begin_plan, anything else -------

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.__dict__["_registry"], name)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            super().__setattr__(name, value)
        else:
            setattr(self.__dict__["_registry"], name, value)

    # -- registry-shaped surface -------------------------------------------

    def list_tools(self, category=None):
        if category is None:
            return self._registry.list_tools()
        try:
            return self._registry.list_tools(category)
        except TypeError:
            return [row for row in self._registry.list_tools()
                    if row.get("category") == category]

    def execute(self, name: str, **kwargs) -> ToolResult:
        """Run one tool through the gateway; always returns a ToolResult."""
        ctx = ExecutionContext.create(name, kwargs, timeout_s=self._timeout_s)

        def handler(args, _ctx):
            result = self._registry.execute(name, **args)
            self._results[_ctx.correlation_id] = result
            if result.success:
                return result.output or "Done."
            return result.error or "Failed."

        self._gateway.register_inline(name, handler)
        outcome = asyncio.run(
            self._gateway.dispatch(name, dict(kwargs), context=ctx))
        stashed = self._results.pop(ctx.correlation_id, None)
        if stashed is not None:
            return stashed
        failed = outcome.reason_code == "exception" or outcome.status == "failed"
        metadata = {
            "gateway_status": outcome.status,
            "gateway_correlation": ctx.correlation_id,
        }
        return ToolResult(
            success=not failed,
            output="" if failed else outcome.raw_result,
            error=outcome.raw_result if failed else None,
            execution_time=round(outcome.duration_ms / 1000.0, 3),
            metadata=metadata,
        )
