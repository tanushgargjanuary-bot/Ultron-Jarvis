"""Task-bound authorization envelope (issue #164 foundation).

A side effect is authorized only by an app-issued context that binds,
immutably: task + operation, principal, capability + action, resource
scope, the exact approved-argument digest, the approval receipt, and
an expiry — with revocation checked at use time. Model text, tool
arguments, and planner state loaded from disk can *present* a context;
they can never mint one, because minting requires this module's
registry and the digest is recomputed over the actual arguments.

This is the canonical envelope #162 (capability contract) and #163
(durable executor) consume. It is deliberately not a second authority
database: PAI/Hub remains the global owner of grants and audit; this
registry is the in-process, per-task enforcement point (the same
shape core.custom_gate's task-bound sensor grants use for sensors).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

from core.tool_gateway import compute_args_digest

POLICY_VERSION = "1"


@dataclass(frozen=True)
class AuthorizationContext:
    """Immutable authorization for exactly one operation."""

    task_id: str
    operation_id: str
    principal: str                 # who approved ("owner", "policy", ...)
    capability_id: str             # contract name (capability_contract)
    action: str                    # the concrete action/verb
    resource_scope: tuple = ()     # e.g. ("workspace",) or ("file", path)
    args_digest: str = ""          # compute_args_digest(capability, args)
    approval_receipt: str = ""     # evidence the approval really happened
    issued_at: float = 0.0
    expires_at: float = 0.0        # epoch seconds; 0 = already expired
    policy_version: str = POLICY_VERSION

    def bind(self, capability_id: str, args: dict) -> bool:
        """True when these exact arguments are the ones approved."""
        return self.args_digest == compute_args_digest(capability_id, args)


def mint(*, task_id: str, principal: str, capability_id: str, action: str,
         args: dict, resource_scope=(), approval_receipt: str = "",
         ttl_s: float = 600.0, now: float | None = None,
         operation_id: str | None = None,
         policy_version: str = POLICY_VERSION) -> AuthorizationContext:
    """Issue a context bound to (capability, args) for ttl_s seconds."""
    stamp = time.time() if now is None else float(now)
    return AuthorizationContext(
        task_id=str(task_id),
        operation_id=operation_id or ("op_" + uuid.uuid4().hex[:16]),
        principal=str(principal),
        capability_id=str(capability_id),
        action=str(action),
        resource_scope=tuple(resource_scope),
        args_digest=compute_args_digest(str(capability_id), args or {}),
        approval_receipt=str(approval_receipt),
        issued_at=stamp,
        expires_at=stamp + max(0.0, float(ttl_s)),
        policy_version=str(policy_version),
    )


@dataclass
class AuthRegistry:
    """In-process issued/revoked set; validate() is the only way in."""

    _issued: dict = field(default_factory=dict)      # operation_id -> ctx
    _revoked: set = field(default_factory=set)

    def issue(self, ctx: AuthorizationContext) -> AuthorizationContext:
        self._issued[ctx.operation_id] = ctx
        return ctx

    def revoke(self, task_id: str, operation_id: str | None = None) -> int:
        """Revoke one operation, or every operation of a task. Returns count."""
        targets = [op for op, ctx in self._issued.items()
                   if ctx.task_id == task_id
                   and (operation_id is None or op == operation_id)]
        for op in targets:
            self._revoked.add(op)
        return len(targets)

    def validate(self, ctx: AuthorizationContext | None, *,
                 capability_id: str, action: str, args: dict,
                 now: float | None = None) -> tuple[bool, str]:
        """(ok, reason). Fail-closed on every mismatch, in check order."""
        if ctx is None:
            return False, "no authorization context presented"
        stamp = time.time() if now is None else float(now)
        if ctx.operation_id not in self._issued:
            return False, "context was never issued here"
        if ctx.operation_id in self._revoked:
            return False, "context has been revoked"
        if self._issued[ctx.operation_id] is not ctx:
            return False, "context object does not match the issued one"
        if stamp >= ctx.expires_at:
            return False, "authorization expired"
        if ctx.capability_id != capability_id or ctx.action != action:
            return False, "context is for a different capability/action"
        if not ctx.bind(capability_id, args or {}):
            return False, "arguments differ from the approved digest"
        return True, "authorized"
