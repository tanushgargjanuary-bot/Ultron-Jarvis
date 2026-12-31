"""#164: ToolGateway re-validates presented AuthorizationContexts at dispatch.

A context minted at human approval must still validate — capability,
exact args, registry membership, revocation, expiry — at the moment
the gateway would run the handler. Anything else is refused before
the handler runs; no context at all keeps the routine path unchanged.
"""

import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import outcome
from core.auth_context import AuthRegistry, mint
from core.custom_gate import validate_auth_context
from core.tool_gateway import ExecutionContext, ToolGateway

try:
    from tempconfig import redirect_config
except ImportError:  # imported as tests.<module>
    from tests.tempconfig import redirect_config

ARGS = {"path": "note.txt", "limit": 4}


def _gateway(calls, *, validator):
    gateway = ToolGateway(auth_validator=validator)

    def handler(args, ctx):
        calls.append(dict(args))
        return "done"

    gateway.register_inline("read_file", handler)
    return gateway


def _validator(registry):
    """Adapt AuthRegistry.validate to the gateway's validator protocol."""
    return lambda ctx, *, capability_id, args: registry.validate(
        ctx, capability_id=capability_id,
        action=getattr(ctx, "action", ""), args=args)


def _issued(registry, *, args=None, task_id="voice:1"):
    return registry.issue(mint(
        task_id=task_id, principal="owner", capability_id="read_file",
        action="guarded", args=dict(ARGS if args is None else args),
        approval_receipt="rcpt-1"))


def _dispatch(gateway, presented=None, args=None):
    ctx = ExecutionContext.create(
        "read_file", dict(ARGS if args is None else args),
        authorization_context=presented)
    return asyncio.run(gateway.dispatch(
        "read_file", dict(ARGS if args is None else args), context=ctx))


class GatewayAuthEnforcementTests(unittest.TestCase):

    def setUp(self):
        # Gateway dispatch notes usage async-persisted to the real
        # config; redirect it (see tests/tempconfig.py).
        redirect_config(self)

    def test_valid_context_executes(self):
        registry = AuthRegistry()
        presented = _issued(registry)
        calls = []
        gateway = _gateway(calls, validator=_validator(registry))
        result = _dispatch(gateway, presented)
        self.assertEqual(calls, [ARGS])
        self.assertNotEqual(result.status, outcome.FAILED)

    def test_never_issued_context_is_refused(self):
        registry = AuthRegistry()
        other = AuthRegistry()
        presented = _issued(other)  # issued elsewhere, never here
        calls = []
        gateway = _gateway(calls, validator=_validator(registry))
        result = _dispatch(gateway, presented)
        self.assertEqual(calls, [])
        self.assertEqual(result.status, outcome.FAILED)
        self.assertIn("authorization refused", result.raw_result)

    def test_changed_args_are_refused(self):
        registry = AuthRegistry()
        presented = _issued(registry)
        calls = []
        gateway = _gateway(calls, validator=_validator(registry))
        result = _dispatch(gateway, presented, args={"path": "evil.txt"})
        self.assertEqual(calls, [])
        self.assertEqual(result.status, outcome.FAILED)

    def test_revoked_context_is_refused(self):
        registry = AuthRegistry()
        presented = _issued(registry)
        registry.revoke("voice:1", presented.operation_id)
        calls = []
        gateway = _gateway(calls, validator=_validator(registry))
        result = _dispatch(gateway, presented)
        self.assertEqual(calls, [])
        self.assertEqual(result.status, outcome.FAILED)

    def test_presented_context_without_validator_fails_closed(self):
        registry = AuthRegistry()
        presented = _issued(registry)
        calls = []
        gateway = _gateway(calls, validator=None)
        result = _dispatch(gateway, presented)
        self.assertEqual(calls, [])
        self.assertEqual(result.status, outcome.FAILED)
        self.assertIn("no authorization validator", result.raw_result)

    def test_no_context_routine_path_unchanged(self):
        calls = []
        gateway = _gateway(calls, validator=None)
        result = _dispatch(gateway, None)
        self.assertEqual(calls, [ARGS])
        self.assertNotEqual(result.status, outcome.FAILED)

    def test_gate_validator_shape(self):
        # custom_gate.validate_auth_context validates against the gate's
        # own registry with the (ctx, capability_id, args) protocol the
        # gateway uses.
        from core import custom_gate

        registry = custom_gate._AUTH_REGISTRY
        ctx = registry.issue(mint(
            task_id="voice:gate-test", principal="owner",
            capability_id="read_file", action="guarded", args=dict(ARGS),
            approval_receipt="rcpt"))
        ok, _why = validate_auth_context(
            ctx, capability_id="read_file", args=dict(ARGS))
        self.assertTrue(ok)
        ok, _why = validate_auth_context(
            ctx, capability_id="read_file", args={"path": "other"})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
