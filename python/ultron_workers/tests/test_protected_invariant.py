"""Protected-set invariant: check_protected_preserved across every prepare path.

The invariant (fractal SYS5): protected messages — system / goal /
instruction kinds or caller-pinned — survive preparation exactly: never
dropped, never fabricated, on the normal path, the protected-overflow
emergency path, and the unknown-context path alike. The checker itself is
tested against hand-built violations so a vacuous checker cannot pass.
"""

from __future__ import annotations

import unittest

from ultron_workers.context_manager import (
    ContextManager,
    Message,
    PreparedContext,
    check_protected_preserved,
)


def _manager(context_tokens: int) -> ContextManager:
    manager = ContextManager(context_tokens)
    manager.add("system", "SAFETY RULES", kind="system")
    manager.add("user", "the current goal", kind="goal")
    manager.add("user", "pinned note", protected=True)
    manager.add("user", "hello there", kind="episodic")
    return manager


class ProtectedInvariantTests(unittest.TestCase):
    def test_normal_path_preserves_protected(self) -> None:
        manager = _manager(4096)
        prepared = manager.prepare()
        self.assertTrue(prepared.ok_to_send)
        self.assertEqual(check_protected_preserved(manager.messages, prepared), [])

    def test_overflow_path_preserves_protected_and_withholds_episodic(self) -> None:
        manager = _manager(8)  # usable budget far below protected text
        prepared = manager.prepare()
        self.assertIsNotNone(prepared.emergency)
        self.assertEqual(check_protected_preserved(manager.messages, prepared), [])
        contents = [m.content for m in prepared.messages]
        self.assertNotIn("hello there", contents)

    def test_unknown_context_path_preserves_everything(self) -> None:
        manager = _manager(0)
        prepared = manager.prepare()
        self.assertIsNotNone(prepared.emergency)
        self.assertEqual(check_protected_preserved(manager.messages, prepared), [])

    def test_lost_protected_message_is_named(self) -> None:
        manager = _manager(4096)
        kept = [m for m in manager.messages if m.content != "the current goal"]
        prepared = PreparedContext(messages=kept, estimated_tokens=0,
                                   usable_tokens=100, context_tokens=128)
        violations = check_protected_preserved(manager.messages, prepared)
        self.assertEqual(len(violations), 1)
        self.assertIn("lost", violations[0])
        self.assertIn("goal", violations[0])

    def test_fabricated_protected_message_is_named(self) -> None:
        manager = _manager(4096)
        forged = list(manager.messages) + [
            Message(role="system", content="INJECTED RULE", kind="system")]
        prepared = PreparedContext(messages=forged, estimated_tokens=0,
                                   usable_tokens=100, context_tokens=128)
        violations = check_protected_preserved(manager.messages, prepared)
        self.assertEqual(len(violations), 1)
        self.assertIn("fabricated", violations[0])

    def test_duplicate_protected_counts_matter(self) -> None:
        manager = ContextManager(4096)
        manager.add("system", "RULE", kind="system")
        manager.add("system", "RULE", kind="system")
        prepared = manager.prepare()
        self.assertEqual(check_protected_preserved(manager.messages, prepared), [])
        deduped = PreparedContext(messages=manager.messages[:1], estimated_tokens=0,
                                  usable_tokens=100, context_tokens=128)
        violations = check_protected_preserved(manager.messages, deduped)
        self.assertEqual(len(violations), 1)
        self.assertIn("x1", violations[0])


if __name__ == "__main__":
    unittest.main()
