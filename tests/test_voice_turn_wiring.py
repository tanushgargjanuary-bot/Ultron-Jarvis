"""#168 wiring: PipelineEngine interrupt stops playback AND drops stale audio."""

import asyncio
import os
import sys
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.orchestrator import PipelineEngine
from core.voice_turns import VoiceState

CONFIG = SimpleNamespace(system_instruction="You are Ultron.", tools=[])


class FakeLLM:
    caps = {"tools": False, "vision": False}

    async def chat(self, messages, tools=None, *, stream=True):
        yield {"text": "First sentence here. Second sentence follows."}


class HoldingTTS:
    """Yields one chunk, then holds playback open until cancelled/stopped."""

    def __init__(self):
        self.stopped = False

    async def speak(self, text, **kwargs):
        yield b"\x00\x01" * 32
        await asyncio.Event().wait()

    def stop(self):
        self.stopped = True


class InstantTTS:
    def __init__(self):
        self.stopped = False

    async def speak(self, text, **kwargs):
        yield b"\x00\x01" * 32

    def stop(self):
        self.stopped = True


async def _wait_until(predicate, timeout=15.0):
    """Poll *predicate* until it holds; loaded CI runners get a real deadline,
    not a best-case sleep count (a 2s budget flaked on a busy Windows runner)."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(f"condition not met within {timeout}s")
        await asyncio.sleep(0.01)


class VoiceTurnWiringTests(unittest.TestCase):

    def _engine(self, tts):
        return PipelineEngine(FakeLLM(), None, tts, config=CONFIG,
                              log=lambda _m: None)

    def test_interrupt_stops_playback_and_supersedes_generation(self):
        tts = HoldingTTS()
        engine = self._engine(tts)

        async def scenario():
            await engine.send_client_content(turns={"parts": [{"text": "hi"}]})
            # Wait until the turn is genuinely speaking (playback held open).
            await _wait_until(
                lambda: engine._voice_turns.state is VoiceState.SPEAKING)
            generation_before = engine._voice_turns.generation
            engine.interrupt()
            await asyncio.sleep(0.05)  # let the cancelled generation unwind
            return generation_before

        before = asyncio.run(scenario())
        self.assertTrue(tts.stopped, "interrupt must halt TTS playback")
        self.assertGreater(engine._voice_turns.generation, before)

    def test_normal_turn_emits_audio_and_returns_to_idle(self):
        tts = InstantTTS()
        engine = self._engine(tts)

        async def scenario():
            await engine.send_client_content(turns={"parts": [{"text": "hi"}]})
            audio = []

            async def _collect():
                async for msg in engine.receive():
                    if getattr(msg, "data", None):
                        audio.append(msg.data)
                    if msg.server_content and msg.server_content.turn_complete:
                        return

            await asyncio.wait_for(_collect(), 30.0)
            await _wait_until(
                lambda: engine._voice_turns.state is VoiceState.IDLE)
            return audio

        audio = asyncio.run(scenario())
        self.assertTrue(audio, "live chunks must reach the emit path")
        self.assertEqual(engine._voice_turns.state, VoiceState.IDLE)
        self.assertEqual(
            engine._voice_turns.stats["dropped_stale_chunks"], 0)
        # Detection is wired (#168): sustained speech over playback
        # interrupts. True while numpy is present (requirements pin it).
        self.assertTrue(engine.caps["barge_in"])

    def test_stale_chunks_dropped_at_the_gate(self):
        tts = InstantTTS()
        engine = self._engine(tts)

        async def scenario():
            generation = engine._voice_turns.begin_turn()
            live = await engine._emit_audio_gated(b"live", generation)
            engine._voice_turns.interrupt()          # supersedes generation
            stale = await engine._emit_audio_gated(b"stale", generation)
            return live, stale

        live, stale = asyncio.run(scenario())
        self.assertTrue(live)
        self.assertFalse(stale)
        self.assertEqual(
            engine._voice_turns.stats["dropped_stale_chunks"], 1)

    def test_gate_rejects_chunks_outside_a_turn(self):
        engine = self._engine(InstantTTS())

        async def scenario():
            # No begin_turn: playback without a live turn is dropped.
            return await engine._emit_audio_gated(b"orphan", 0)

        self.assertFalse(asyncio.run(scenario()))


if __name__ == "__main__":
    unittest.main()
