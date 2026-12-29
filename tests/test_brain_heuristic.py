"""Issue #149: the planner brain is heuristic-only; the Groq path is gone.

Reachability proof behind the retirement: the only production
construction was JarvisBrain(api_key="") in custom_jarvis/service.py,
the groq package is absent from requirements.txt, and no caller outside
brain.py referenced the live path. These tests lock the retirement in:
even a caller handing the brain a key and a live-looking client gets
deterministic heuristics, and the fake client is never touched.
"""

from __future__ import annotations

import unittest

from custom_jarvis import settings
from custom_jarvis.brain import IntentType, JarvisBrain


class _ExplodingFakeClient:
    """Records any use; the retired brain must never call it."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        self.calls.append(name)
        raise AssertionError(f"retired Groq client was touched: {name}")


class BrainRetirementTests(unittest.TestCase):
    def _brain(self, fake):
        return JarvisBrain(api_key="sk-not-real-but-live-looking",
                           groq_client=fake)

    def test_fake_client_is_never_touched(self):
        fake = _ExplodingFakeClient()
        brain = self._brain(fake)
        brain.classify_intent("create a text file analysis.txt")
        brain.classify_intent("hello")
        brain.chat_with_tools([{"role": "user", "content": "hi"}],
                              tools=[{"type": "function"}])
        self.assertEqual(fake.calls, [])

    def test_live_surface_is_gone(self):
        brain = JarvisBrain()
        self.assertFalse(hasattr(brain, "_call_groq_with_retry"))
        self.assertFalse(hasattr(brain, "is_live"))
        self.assertFalse(hasattr(brain, "client"))

    def test_settings_have_no_groq_entries(self):
        self.assertFalse(hasattr(settings, "get_groq_api_key"))
        self.assertFalse(hasattr(settings, "DEFAULT_GROQ_MODEL"))
        self.assertFalse(hasattr(settings, "GROQ_TEMPERATURE"))

    def test_chat_with_tools_reports_offline(self):
        brain = JarvisBrain(api_key="anything")
        out = brain.chat_with_tools([{"role": "user", "content": "hi"}])
        self.assertEqual(out["tool_calls"], [])
        self.assertIn("offline", out["content"])


class BrainHeuristicBehaviourTests(unittest.TestCase):
    def setUp(self):
        self.brain = JarvisBrain(api_key="")

    def test_empty_input_is_general_conversation(self):
        result = self.brain.classify_intent("  ")
        self.assertIs(result.intent, IntentType.GENERAL_CONVERSATION)
        self.assertEqual(result.confidence, 1.0)

    def test_inspection_question_routes_to_system_command(self):
        result = self.brain.classify_intent("what is the active window")
        self.assertIs(result.intent, IntentType.SYSTEM_COMMAND)
        self.assertEqual(result.confidence, 0.92)

    def test_greeting_classifies_conversationally(self):
        result = self.brain.classify_intent("hello")
        self.assertIs(result.intent, IntentType.GENERAL_CONVERSATION)

    def test_decompose_returns_steps(self):
        intent = self.brain.classify_intent("create a text file analysis.txt")
        steps = self.brain.decompose_goal(
            "create a text file analysis.txt", intent, [])
        self.assertIsInstance(steps, list)
        self.assertTrue(steps)

    def test_reflection_returns_a_decision(self):
        decision = self.brain.reflect_and_correct(
            "demo goal",
            {"tool_name": "write_file", "tool_args": {"path": "x"}},
            "boom", "some error", [], 1)
        self.assertIn(decision.action,
                      {"RETRY_WITH_NEW_ARGS", "TRY_ALTERNATIVE_TOOL",
                       "SKIP_STEP", "ABORT"})

    def test_conversation_greeting_and_summary_are_deterministic(self):
        self.assertIn("At your service", self.brain.respond_conversation("hello"))
        self.assertEqual(
            self.brain.generate_companion_summary("open calculator", ["ok"]),
            "Calculator is ready on your display, Sir.")
        self.assertEqual(
            self.brain.generate_companion_summary("mystery task", ["ok"]),
            "All tasks have been executed to your parameters, Sir.")


if __name__ == "__main__":
    unittest.main()
