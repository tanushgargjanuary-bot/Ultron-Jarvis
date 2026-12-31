"""Unified capability gateway and execution contracts for ULTRON.

Implements Stages 2 and 3 of the target architecture:
  * Immutable ``ExecutionContext`` with correlation ID, workspace, platform,
    canonical approved-argument SHA-256 digest, timeout, and cancellation token.
  * Structured ``ToolOutcome`` normalized from ``core.outcome`` status lines
    (done / unverified / failed / started / ask) or plain-text responses.
  * ``ToolGateway``: single async dispatch path unifying inline handlers, MCP
    tools, built-in actions, and drop-in plugins with redacted audit telemetry.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import platform
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from core import action_audit, failures, outcome, tool_usage

_KNOWN_STATUSES = frozenset({
    outcome.DONE,
    outcome.UNVERIFIED,
    outcome.FAILED,
    outcome.ASK,
    outcome.STARTED,
})


def compute_args_digest(tool_name: str, args: dict[str, Any]) -> str:
    """Return a deterministic SHA-256 hex digest binding tool name and sanitized args."""
    payload = json.dumps(
        {"tool": tool_name, "args": args},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()


def strip_null_args(raw_args: dict[str, Any] | None) -> dict[str, Any]:
    """Drop keys with explicit None values so dict.get defaults behave uniformly."""
    if not raw_args:
        return {}
    return {k: v for k, v in raw_args.items() if v is not None}


@dataclass(frozen=True)
class ExecutionContext:
    """Immutable execution context passed through the capability gateway."""

    correlation_id: str
    workspace: str
    platform_name: str
    approved_digest: str
    timeout_s: float = 120.0
    cancel_event: threading.Event | None = field(default=None, compare=False)
    # Issue #164: the AuthorizationContext minted at human approval
    # (core/auth_context via core/custom_gate), carried for handlers that
    # must prove task-bound authorization. None for routine calls.
    authorization_context: Any | None = field(default=None, compare=False)

    @property
    def is_cancelled(self) -> bool:
        return bool(self.cancel_event and self.cancel_event.is_set())

    @classmethod
    def create(
        cls,
        tool_name: str,
        args: dict[str, Any],
        *,
        workspace: str = "",
        timeout_s: float = 120.0,
        cancel_event: threading.Event | None = None,
        authorization_context: Any | None = None,
    ) -> "ExecutionContext":
        return cls(
            correlation_id=uuid.uuid4().hex[:12],
            workspace=workspace,
            platform_name=platform.system(),
            approved_digest=compute_args_digest(tool_name, args),
            timeout_s=timeout_s,
            cancel_event=cancel_event,
            authorization_context=authorization_context,
        )


@dataclass(frozen=True)
class ToolOutcome:
    """Typed internal outcome extracted from a tool response."""

    status: str
    raw_result: str
    duration_ms: float
    correlation_id: str
    reason_code: str = ""
    retryable: bool = False
    scheduling: str | None = None
    audit_line: str = ""


def parse_outcome(
    raw_result: Any,
    *,
    duration_ms: float,
    correlation_id: str,
    scheduling: str | None = None,
    audit_line: str = "",
    failed_exc: bool = False,
) -> ToolOutcome:
    """Parse structured status and reason code from a tool's text return value."""
    text = str(raw_result if raw_result is not None else "Done.")
    status = outcome.FAILED if failed_exc else "unlabelled"
    reason_code = "exception" if failed_exc else ""

    if text.startswith("status="):
        head = text.split(None, 1)[0]
        parsed = head.partition("=")[2].strip()
        if parsed in _KNOWN_STATUSES:
            status = parsed
    if "reason=" in text:
        for tok in text.split():
            if tok.startswith("reason="):
                reason_code = tok.partition("=")[2].strip('"')[:64]
                break

    retryable = status in (outcome.FAILED, outcome.UNVERIFIED) and not failed_exc
    return ToolOutcome(
        status=status,
        raw_result=text,
        duration_ms=round(duration_ms, 2),
        correlation_id=correlation_id,
        reason_code=reason_code,
        retryable=retryable,
        scheduling=scheduling,
        audit_line=audit_line,
    )


@dataclass(frozen=True)
class TelemetryEvent:
    """Redacted per-call telemetry record (never holds raw args or secrets)."""

    correlation_id: str
    tool: str
    source: str
    status: str
    duration_ms: float


class ToolGateway:
    """Single dispatch gateway unifying inline, MCP, action, and plugin tools."""

    def __init__(self, *, max_telemetry: int = 100,
                 auth_validator: Callable[..., Any] | None = None) -> None:
        self._inline: dict[str, tuple[Callable[..., Any], str | None]] = {}
        self._telemetry: deque[TelemetryEvent] = deque(maxlen=max_telemetry)
        # Issue #164: when injected, a presented AuthorizationContext is
        # re-validated at dispatch (capability + exact args + registry
        # membership + revocation + expiry) BEFORE any handler runs.
        # Presenting a context with no validator configured fails closed.
        self._auth_validator = auth_validator

    def register_inline(
        self,
        name: str,
        handler: Callable[..., Any],
        *,
        scheduling: str | None = None,
    ) -> None:
        """Register a session-bound or builtin inline tool handler."""
        self._inline[name] = (handler, scheduling)

    def has_inline(self, name: str) -> bool:
        return name in self._inline

    def inline_names(self) -> tuple[str, ...]:
        return tuple(sorted(self._inline))

    def recent_events(self) -> list[TelemetryEvent]:
        return list(self._telemetry)

    async def _run_handler(
        self,
        fn: Callable[[], Any],
        timeout_s: float,
    ) -> Any:
        res = fn()
        if inspect.isawaitable(res):
            if timeout_s > 0:
                return await asyncio.wait_for(res, timeout=timeout_s)
            return await res
        return res

    async def _run_sync(self, loop, fn: Callable[[], Any], timeout_s: float) -> Any:
        coro = loop.run_in_executor(None, fn)
        return (await asyncio.wait_for(coro, timeout=timeout_s) if timeout_s > 0 else await coro) or "Done."

    async def _invoke(
        self,
        name: str,
        args: dict[str, Any],
        ctx: ExecutionContext,
        mcp_tools: dict[str, dict[str, Any]] | None,
        action_registry: Any,
        plugin_registry: Any,
        action_ctx: dict[str, Any] | None,
        plugin_player: Any,
    ) -> tuple[str, str | None, Any]:
        loop = asyncio.get_running_loop()
        if name in self._inline:
            handler, sched = self._inline[name]
            return "inline", sched, await self._run_handler(lambda: handler(args, ctx), ctx.timeout_s)
        if mcp_tools and name in mcp_tools:
            return "mcp", None, await self._run_sync(loop, lambda: mcp_tools[name]["handler"](args), ctx.timeout_s)
        if action_registry is not None and action_registry.has(name):
            sched = action_registry.scheduling(name)
            return "action", sched, await self._run_sync(
                loop, lambda: action_registry.run(name, args, action_ctx or {}), ctx.timeout_s
            )
        if plugin_registry is not None and plugin_registry.has(name):
            sched = plugin_registry.scheduling(name)
            return "plugin", sched, await self._run_sync(
                loop, lambda: plugin_registry.run(name, args, player=plugin_player, session_memory=None), ctx.timeout_s
            )
        return "unknown", None, f"Unknown tool: {name}"

    def _authorization_refusal(self, name, args, ctx) -> ToolOutcome | None:
        """Issue #164: re-validate a presented envelope at dispatch.

        A presented AuthorizationContext must validate for THIS
        capability and THESE exact args (registry membership,
        revocation, expiry, digest) before any handler runs. No
        validator configured -> fail closed: an envelope nobody can
        check is not authorization. No envelope -> None (routine path,
        unchanged: the gate mints envelopes only for approved calls).
        """
        presented = getattr(ctx, "authorization_context", None)
        if presented is None:
            return None
        if self._auth_validator is None:
            ok, why = False, "no authorization validator configured"
        else:
            try:
                ok, why = self._auth_validator(
                    presented, capability_id=name, args=args)
            except Exception as exc:  # noqa: BLE001 - a broken validator refuses
                ok, why = False, f"validator failed: {exc}"
        if ok:
            return None
        msg = outcome.failed(
            name, f"authorization refused: {why}",
            correlation_id=ctx.correlation_id)
        audit_line = action_audit.after_action(name, args, msg)
        self._telemetry.append(TelemetryEvent(
            ctx.correlation_id, name, "gateway", outcome.FAILED, 0.0))
        return parse_outcome(
            msg, duration_ms=0.0, correlation_id=ctx.correlation_id,
            audit_line=audit_line)

    async def dispatch(
        self,
        name: str,
        raw_args: dict[str, Any] | None,
        *,
        context: ExecutionContext | None = None,
        mcp_tools: dict[str, dict[str, Any]] | None = None,
        action_registry: Any = None,
        plugin_registry: Any = None,
        action_ctx: dict[str, Any] | None = None,
        plugin_player: Any = None,
        on_error: Callable[[str, Exception], None] | None = None,
        track_usage: bool = True,
    ) -> ToolOutcome:
        """Execute one approved tool call with context, timing, and redacted audit."""
        args = strip_null_args(raw_args)
        ctx = context or ExecutionContext.create(name, args)
        if track_usage:
            tool_usage.note(name)

        if ctx.is_cancelled:
            msg = outcome.failed(name, "cancelled", correlation_id=ctx.correlation_id)
            audit_line = action_audit.after_action(name, args, msg)
            self._telemetry.append(TelemetryEvent(ctx.correlation_id, name, "gateway", outcome.FAILED, 0.0))
            return parse_outcome(msg, duration_ms=0.0, correlation_id=ctx.correlation_id, audit_line=audit_line)

        # Issue #164: task-bound authorization, re-validated HERE at the
        # dispatch point — the last gate before a handler runs.
        refusal = self._authorization_refusal(name, args, ctx)
        if refusal is not None:
            return refusal

        t0 = time.monotonic()
        source, sched, failed_exc, raw_result = "unknown", None, False, "Done."
        try:
            source, sched, raw_result = await self._invoke(
                name, args, ctx, mcp_tools, action_registry, plugin_registry, action_ctx, plugin_player
            )
        except asyncio.TimeoutError as exc:
            failed_exc = True
            failures.note(f"tool.{name}", exc)
            raw_result = f"Tool '{name}' timed out after {ctx.timeout_s:.0f}s"
            if on_error is not None:
                on_error(name, exc)
        except Exception as exc:
            failed_exc = True
            failures.note(f"tool.{name}", exc)
            raw_result = f"Tool '{name}' failed: {exc}"
            if on_error is not None:
                on_error(name, exc)

        elapsed_ms = (time.monotonic() - t0) * 1000.0
        result_str = str(raw_result)
        audit_line = action_audit.after_action(name, args, result_str)
        parsed = parse_outcome(
            result_str,
            duration_ms=elapsed_ms,
            correlation_id=ctx.correlation_id,
            scheduling=sched,
            audit_line=audit_line,
            failed_exc=failed_exc,
        )
        self._telemetry.append(
            TelemetryEvent(
                ctx.correlation_id,
                name,
                source,
                parsed.status,
                parsed.duration_ms,
            )
        )
        return parsed
