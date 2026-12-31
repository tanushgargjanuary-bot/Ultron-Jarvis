"""#168: sustained speech over playback interrupts the turn (barge-in).

While SPEAKING, mic level above the adaptive floor for >=250ms calls
interrupt() through the VoiceTurnController. Short bursts and quiet
rooms never interrupt; barge_in=False disables detection entirely.
All audio here is synthetic PCM — hardware latency/echo tuning stays
an owner-machine proof, not claimed from these timings.
"""

import asyncio
import os
import struct
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.orchestrator import PipelineEngine
from core.voice_turns import VoiceState

CONFIG = SimpleNamespace(system_instruction="You are Ultron.", tools=[])
RATE = 16000


class FakeLLM:

    def __init__(self):
        self.caps = {"tools": False, "vision": False}


class FakeSTT:
    pass


def _pcm(amplitude, ms):
    """Constant-amplitude PCM16 frame of `ms` milliseconds at 16kHz."""
    count = int(RATE * ms / 1000)
    return struct.pack(f"<{count}h", *([int(amplitude * 32767)] * count))


def _engine(**kwargs):
    return PipelineEngine(FakeLLM(), FakeSTT(), None, config=CONFIG,
                          log=lambda _m: None, **kwargs)


async def _feed(engine, frame, times):
    for _ in range(times):
        await engine.send_realtime_input(audio=frame)


class BargeInTests(unittest.TestCase):

    def test_caps_reflect_availability(self):
        self.assertTrue(_engine().caps["barge_in"])
        self.assertFalse(_engine(barge_in=False).caps["barge_in"])

    def test_sustained_loud_speech_interrupts_and_supersedes(self):
        engine = _engine()
        loud = _pcm(0.5, 50)

        async def scenario():
            # Learn the quiet room first (floor tracks down while idle).
            await _feed(engine, _pcm(0.001, 50), 4)
            generation = engine._voice_turns.begin_turn()
            engine._voice_turns.start_speaking()
            await _feed(engine, loud, 8)  # 400ms of speech over playback
            return generation

        before = asyncio.run(scenario())
        self.assertGreater(engine._voice_turns.generation, before)
        self.assertEqual(
            engine._voice_turns.stats["interruptions"], 1)

    def test_short_burst_below_sustain_bar_does_not_interrupt(self):
        engine = _engine()

        async def scenario():
            await _feed(engine, _pcm(0.001, 50), 4)
            engine._voice_turns.begin_turn()
            engine._voice_turns.start_speaking()
            await _feed(engine, _pcm(0.5, 50), 4)  # 200ms < 250ms bar
            return engine._voice_turns.state

        state = asyncio.run(scenario())
        self.assertIs(state, VoiceState.SPEAKING)
        self.assertEqual(engine._voice_turns.stats["interruptions"], 0)

    def test_quiet_room_during_speech_does_not_interrupt(self):
        engine = _engine()

        async def scenario():
            await _feed(engine, _pcm(0.001, 50), 4)
            engine._voice_turns.begin_turn()
            engine._voice_turns.start_speaking()
            await _feed(engine, _pcm(0.002, 50), 12)  # 600ms, still quiet
            return engine._voice_turns.state

        state = asyncio.run(scenario())
        self.assertIs(state, VoiceState.SPEAKING)
        self.assertEqual(engine._voice_turns.stats["interruptions"], 0)

    def test_disabled_never_interrupts(self):
        engine = _engine(barge_in=False)

        async def scenario():
            engine._voice_turns.begin_turn()
            engine._voice_turns.start_speaking()
            await _feed(engine, _pcm(0.5, 50), 12)
            return engine._voice_turns.state

        state = asyncio.run(scenario())
        self.assertIs(state, VoiceState.SPEAKING)
        self.assertEqual(engine._voice_turns.stats["interruptions"], 0)

    def test_loud_audio_while_not_speaking_never_interrupts(self):
        engine = _engine()

        async def scenario():
            engine._voice_turns.begin_turn()  # LISTENING, not SPEAKING
            await _feed(engine, _pcm(0.5, 50), 12)
            return engine._voice_turns.state

        state = asyncio.run(scenario())
        self.assertIs(state, VoiceState.LISTENING)
        self.assertEqual(engine._voice_turns.stats["interruptions"], 0)


if __name__ == "__main__":
    unittest.main()
