"""Context budgeting: protected text is never dropped, overflow escalates instead
of silently truncating, and the summarise/drop ladder is fully accounted for."""

from __future__ import annotations

import dataclasses
import unittest

from ultron_workers.context_manager import (
    ContextManager,
    Message,
    build_carryover,
    estimate_tokens,
    extractive_summary,
)


class EstimateTests(unittest.TestCase):
    def test_matches_synapse_rule(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertEqual(estimate_tokens("abcde"), 2)


    def test_message_tokens_cached_and_replace_recomputes(self):
        msg = Message(role="user", content="hello world")
        self.assertEqual(msg.tokens, estimate_tokens("hello world"))
        self.assertEqual(dataclasses.replace(msg, content="hi").tokens, estimate_tokens("hi"))


class PrepareTests(unittest.TestCase):
    def test_small_conversation_passes_through(self):
        cm = ContextManager(8192)
        cm.add("system", "Be safe.", kind="system")
        cm.add("user", "hello", kind="episodic")
        prepared = cm.prepare()
        self.assertTrue(prepared.ok_to_send)
        self.assertEqual(prepared.estimated_tokens,
                         estimate_tokens("Be safe.") + estimate_tokens("hello"))
        self.assertEqual(prepared.dropped_count, 0)

    def test_unknown_context_is_emergency_not_guess(self):
        cm = ContextManager(0)
        cm.add("system", "rules", kind="system")
        cm.add("user", "hi")
        prepared = cm.prepare()
        self.assertFalse(prepared.ok_to_send)
        self.assertIsNotNone(prepared.emergency)
        assert prepared.emergency is not None
        self.assertEqual(prepared.emergency.kind, "context_unknown")
        self.assertEqual(len(prepared.messages), 2)  # nothing trimmed on a guess

    def test_protected_overflow_never_trims_protected(self):
        cm = ContextManager(256)  # usable = 204 tokens after 20% reserve
        huge_rules = "r" * 4000  # ~1000 tokens, alone over budget
        cm.add("system", huge_rules, kind="system")
        cm.add("user", "a harmless chat turn")
        prepared = cm.prepare()
        self.assertFalse(prepared.ok_to_send)
        assert prepared.emergency is not None
        self.assertEqual(prepared.emergency.kind, "protected_overflow")
        contents = [m.content for m in prepared.messages]
        self.assertIn(huge_rules, contents)  # verbatim, not truncated
        self.assertNotIn("a harmless chat turn", contents)

    def test_pinned_goal_survives_heavy_episodic_pressure(self):
        cm = ContextManager(1024)  # usable ~819
        cm.add("system", "Safety rules here.", kind="system")
        cm.add("user", "GOAL: organise downloads folder", kind="goal")
        for i in range(60):
            cm.add("user", f"turn {i} " + ("x " * 40))
        cm.add("assistant", "latest answer")
        prepared = cm.prepare()
        self.assertTrue(prepared.ok_to_send)
        contents = [m.content for m in prepared.messages]
        self.assertIn("GOAL: organise downloads folder", contents)
        self.assertIn("Safety rules here.", contents)
        self.assertIn("latest answer", contents)
        self.assertLessEqual(prepared.estimated_tokens, prepared.usable_tokens)

    def test_older_turns_summarised_with_injected_summariser(self):
        calls: list[str] = []

        def summariser(text: str) -> str:
            calls.append(text)
            return "SUMMARY of the past"

        cm = ContextManager(1024, summariser=summariser)
        cm.add("system", "rules", kind="system")
        for i in range(30):
            cm.add("user", f"old turn {i} " + ("y " * 200))
        cm.add("assistant", "recent reply")
        prepared = cm.prepare()
        self.assertTrue(prepared.ok_to_send)
        self.assertGreaterEqual(prepared.summarised_count, 1)
        self.assertTrue(any("SUMMARY of the past" == m.content for m in prepared.messages))
        self.assertTrue(calls)

    def test_summariser_failure_falls_back_to_extractive(self):
        def boom(text: str) -> str:
            raise RuntimeError("summariser down")

        cm = ContextManager(1024, summariser=boom)
        cm.add("system", "rules", kind="system")
        for i in range(30):
            cm.add("user", f"old turn {i} " + ("z " * 200))
        prepared = cm.prepare()
        self.assertTrue(prepared.ok_to_send)
        summaries = [m for m in prepared.messages if m.kind == "summary"]
        self.assertEqual(len(summaries), 1)
        self.assertIn("extractive summary", summaries[0].content)

    def test_everything_accounted_when_dropping(self):
        cm = ContextManager(512, summariser=lambda t: "s" * 20000)  # absurd summary
        cm.add("system", "rules", kind="system")
        for i in range(20):
            cm.add("user", f"turn {i} " + ("w " * 50))
        prepared = cm.prepare()
        # 1 protected + 20 episodic went in. Every episodic turn must be accounted
        # for exactly once: kept as a message, summarised, or dropped (counted).
        kept_episodic = len([m for m in prepared.messages if m.kind == "episodic"])
        self.assertEqual(kept_episodic + prepared.summarised_count + prepared.dropped_count, 20)
        self.assertIn("rules", [m.content for m in prepared.messages])
        self.assertLessEqual(prepared.estimated_tokens, prepared.usable_tokens)
        self.assertTrue(prepared.ok_to_send)

    def test_handoff_keeps_goal_verbatim(self):
        cm = ContextManager(4096)
        cm.add("system", "RULES", kind="system")
        cm.add("user", "GOAL XYZ", kind="goal")
        for i in range(10):
            cm.add("user", f"turn {i}")
        handoff = cm.handoff()
        self.assertIn("RULES", handoff["goal"])
        self.assertIn("GOAL XYZ", handoff["goal"])
        self.assertEqual(handoff["message_count"], 12)


class CarryoverTests(unittest.TestCase):
    def test_budget_scales_with_model_context(self):
        turns = [f"line {i} " + ("a " * 100) for i in range(200)]
        small = build_carryover(turns, 4096)
        large = build_carryover(turns, 128000)
        self.assertLess(len(small), len(large))
        self.assertIn("line 199", small)  # newest lines kept
        self.assertIn("line 0 ", large)  # large model keeps everything

    def test_unknown_context_uses_conservative_budget(self):
        turns = [f"line {i} " + ("a " * 20) for i in range(200)]
        block = build_carryover(turns, 0)
        self.assertLessEqual(len(block), 9000)
        self.assertIn("line 199", block)

    def test_empty_turns(self):
        self.assertEqual(build_carryover([], 8192), "")


class ExtractiveTests(unittest.TestCase):
    def test_caps_and_keeps_newest(self):
        texts = [f"block {i} " + ("q " * 100) for i in range(20)]
        summary = extractive_summary(texts, max_chars=300)
        self.assertLessEqual(len(summary), 340)
        self.assertIn("block 19", summary)


if __name__ == "__main__":
    unittest.main()
