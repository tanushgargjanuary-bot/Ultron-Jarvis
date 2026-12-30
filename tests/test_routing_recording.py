"""Issue #167: live route outcomes are recorded per attempt.

RoutedLLM.chat must report exactly one RouteOutcome per route tried —
completed with latency/tokens on success, not-completed on failure,
empty answer, or mid-answer drop — and a broken recorder must never
break the conversation. "Verified" is never claimed by the chat path;
RouteRecorder.mark_verified is the only way in.
"""

from __future__ import annotations

import asyncio
import unittest

from core.route_scorecard import RouteRecorder
from core.routing import Fallback, Provider, Purpose, Route, RoutingTable
from core.routing_runtime import RoutedLLM


async def _collect(runtime):
    return [event async for event in runtime.chat([{"role": "user", "content": "hi"}])]


class _Ok:
    def __init__(self, model, usage=None):
        self.model = model
        self.caps = {"tools": True, "tool_format": "openai", "vision": False,
                     "max_tools": 4, "max_tool_chars": 8000}
        self._usage = usage

    async def chat(self, messages, tools=None, **kwargs):
        yield {"text": f"from {self.model}"}
        if self._usage:
            yield {"usage": self._usage}


class _FailBefore:
    model = "bad"

    async def chat(self, messages, tools=None, **kwargs):
        raise RuntimeError("503 unavailable")
        yield  # pragma: no cover


class _FailMid:
    model = "mid"

    async def chat(self, messages, tools=None, **kwargs):
        yield {"text": "first words"}
        raise RuntimeError("504 deadline exceeded")


class _Empty:
    model = "empty"

    async def chat(self, messages, tools=None, **kwargs):
        if False:
            yield  # pragma: no cover
        return


def _runtime(primary, fallbacks, recorder):
    table = RoutingTable()
    table.add_provider(Provider("Primary", quota_group="primary", paid=True))
    table.add_provider(Provider("Fallback", local=True))
    table.add_provider(Provider("Third", quota_group="third", paid=True))
    for purpose in (Purpose.CONVERSATION, Purpose.EVOLUTION, Purpose.CRITIC):
        table.set_route(purpose, "Primary", "m1")
    table.fallbacks = [Fallback(Route("Fallback", "m2")),
                       Fallback(Route("Third", "m3"))]
    table.allow_local_fallback = True    # consent the candidates() ladder requires
    table.allow_paid_fallback = True
    clients = {"primary": primary,
               "fallback": fallbacks.get("fallback", _Ok("m2")),
               "third": fallbacks.get("third", _Ok("m3"))}
    return RoutedLLM(table, clients, {}, on_outcome=recorder)


class RoutingRecordingTests(unittest.TestCase):
    def test_success_records_one_completed_outcome_with_tokens(self):
        recorder = RouteRecorder()
        usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        runtime = _runtime(_Ok("m1", usage=usage), {}, recorder)
        out = asyncio.run(_collect(runtime))
        self.assertEqual(len(out), 1)  # usage event is not yielded
        outcomes = recorder.outcomes()
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0].completed)
        self.assertFalse(outcomes[0].verified)  # chat never claims verified
        self.assertEqual(outcomes[0].tokens, 18)
        self.assertEqual(outcomes[0].provider, "Primary")
        self.assertEqual(outcomes[0].model, "m1")
        self.assertGreaterEqual(outcomes[0].latency_s, 0.0)

    def test_failed_primary_records_both_attempts_then_falls_back(self):
        for primary in (_FailBefore(), _Empty()):
            with self.subTest(primary=type(primary).__name__):
                recorder = RouteRecorder()
                runtime = _runtime(primary, {}, recorder)
                asyncio.run(_collect(runtime))
                self.assertEqual(
                    [(o.provider, o.completed) for o in recorder.outcomes()],
                    [("Primary", False), ("Fallback", True)])

    def test_mid_answer_failure_records_and_raises(self):
        recorder = RouteRecorder()
        runtime = _runtime(_FailMid(), {}, recorder)
        with self.assertRaises(RuntimeError):
            asyncio.run(_collect(runtime))
        outcomes = recorder.outcomes()
        self.assertEqual(len(outcomes), 1)
        self.assertFalse(outcomes[0].completed)

    def test_broken_recorder_never_breaks_chat(self):
        def broken(_outcome):
            raise RuntimeError("recorder down")

        runtime = _runtime(_Ok("m1"), {}, broken)
        out = asyncio.run(_collect(runtime))
        self.assertEqual(out, [{"text": "from m1"}])

    def test_mark_verified_is_the_only_way_to_verified(self):
        recorder = RouteRecorder()
        runtime = _runtime(_Ok("m1"), {}, recorder)
        asyncio.run(_collect(runtime))
        self.assertEqual(recorder.summarise()[0].verified, 0)
        recorder.mark_verified()
        stats = recorder.summarise()[0]
        self.assertEqual((stats.verified, stats.completed), (1, 1))
        self.assertIn("m1", recorder.render())

    def test_recorder_is_bounded(self):
        recorder = RouteRecorder(max_outcomes=3)
        runtime = _runtime(_Ok("m1"), {}, recorder)
        for _ in range(5):
            asyncio.run(_collect(runtime))
        self.assertEqual(len(recorder.outcomes()), 3)


if __name__ == "__main__":
    unittest.main()
