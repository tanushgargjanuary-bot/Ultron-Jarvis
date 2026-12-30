"""Issue #164 foundation: authorization binds task+capability+args+expiry.

Approval is an app-issued, immutable envelope. Model arguments cannot
forge one (an unissued object never validates), changed arguments
break the digest, expiry and revocation fail closed, and the context
object itself cannot be edited after minting.
"""

from __future__ import annotations

import dataclasses
import unittest

from core.auth_context import AuthRegistry, mint

ARGS = {"path": "report.txt", "mode": "w"}


def _minted(registry, **over):
    kw = dict(task_id="task-1", principal="owner",
              capability_id="file_controller", action="write",
              args=dict(ARGS), resource_scope=("workspace",),
              approval_receipt="rcpt-1", ttl_s=600.0, now=1000.0)
    kw.update(over)
    return registry.issue(mint(**kw))


class AuthContextTests(unittest.TestCase):
    def test_happy_path_validates(self):
        reg = AuthRegistry()
        ctx = _minted(reg)
        ok, why = reg.validate(ctx, capability_id="file_controller",
                               action="write", args=dict(ARGS), now=1100.0)
        self.assertTrue(ok, why)

    def test_changed_arguments_break_the_digest(self):
        reg = AuthRegistry()
        ctx = _minted(reg)
        ok, why = reg.validate(ctx, capability_id="file_controller",
                               action="write",
                               args={"path": "other.txt", "mode": "w"},
                               now=1100.0)
        self.assertFalse(ok)
        self.assertIn("digest", why)

    def test_expired_context_is_refused(self):
        reg = AuthRegistry()
        ctx = _minted(reg)
        ok, why = reg.validate(ctx, capability_id="file_controller",
                               action="write", args=dict(ARGS), now=9999.0)
        self.assertFalse(ok)
        self.assertIn("expired", why)

    def test_revoked_context_is_refused(self):
        reg = AuthRegistry()
        ctx = _minted(reg)
        self.assertEqual(reg.revoke("task-1"), 1)
        ok, why = reg.validate(ctx, capability_id="file_controller",
                               action="write", args=dict(ARGS), now=1100.0)
        self.assertFalse(ok)
        self.assertIn("revoked", why)

    def test_revoking_one_task_leaves_others(self):
        reg = AuthRegistry()
        _minted(reg)
        other = _minted(reg, task_id="task-2")
        reg.revoke("task-1")
        ok, _ = reg.validate(other, capability_id="file_controller",
                             action="write", args=dict(ARGS), now=1100.0)
        self.assertTrue(ok)

    def test_unissued_context_never_validates(self):
        reg = AuthRegistry()
        forged = mint(task_id="task-1", principal="owner",
                      capability_id="file_controller", action="write",
                      args=dict(ARGS), ttl_s=600.0, now=1000.0)
        ok, why = reg.validate(forged, capability_id="file_controller",
                               action="write", args=dict(ARGS), now=1100.0)
        self.assertFalse(ok)
        self.assertIn("never issued", why)

    def test_wrong_capability_or_action_is_refused(self):
        reg = AuthRegistry()
        ctx = _minted(reg)
        ok, _ = reg.validate(ctx, capability_id="other_tool",
                             action="write", args=dict(ARGS), now=1100.0)
        self.assertFalse(ok)
        ok, _ = reg.validate(ctx, capability_id="file_controller",
                             action="delete", args=dict(ARGS), now=1100.0)
        self.assertFalse(ok)

    def test_context_is_immutable(self):
        reg = AuthRegistry()
        ctx = _minted(reg)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            ctx.task_id = "task-2"  # type: ignore[misc]

    def test_none_context_is_refused(self):
        reg = AuthRegistry()
        ok, _ = reg.validate(None, capability_id="x", action="y",
                             args={}, now=0.0)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
