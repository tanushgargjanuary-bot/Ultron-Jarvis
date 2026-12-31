"""Issue #168: generation-bound voice interruption state machine.

Stale chunks from a superseded generation are dropped and counted;
interrupt() stops playback and cancels exactly the old generation;
panic_stop works from any state; chunk acceptance respects both
generation and state.
"""

from __future__ import annotations

import unittest

from core.voice_turns import AudioChunk, VoiceState, VoiceTurnController


class VoiceTurnControllerTests(unittest.TestCase):
    def _controller(self):
        calls = {"stop": [], "cancel": []}
        controller = VoiceTurnController(
            on_stop_playback=calls["stop"].append,
            on_cancel_generation=calls["cancel"].append)
        return controller, calls

    def test_begin_turn_starts_listening_with_fresh_generation(self):
        controller, _ = self._controller()
        gen = controller.begin_turn()
        self.assertEqual(gen, 1)
        self.assertEqual(controller.state, VoiceState.LISTENING)
        self.assertEqual(controller.begin_turn(), 2)

    def test_tts_chunk_accepted_only_while_speaking(self):
        controller, _ = self._controller()
        gen = controller.begin_turn()
        self.assertFalse(controller.accept_chunk(AudioChunk(gen, "tts")))
        controller.start_speaking()
        self.assertTrue(controller.accept_chunk(AudioChunk(gen, "tts")))
        self.assertEqual(controller.stats["dropped_stale_chunks"], 1)

    def test_stale_generation_chunks_are_dropped_after_interrupt(self):
        controller, _ = self._controller()
        gen = controller.begin_turn()
        controller.start_speaking()
        live = controller.interrupt()
        self.assertNotEqual(live, gen)
        self.assertFalse(controller.accept_chunk(AudioChunk(gen, "tts")))
        self.assertEqual(controller.stats["dropped_stale_chunks"], 1)

    def test_interrupt_fires_stop_and_cancel_once_for_old_generation(self):
        controller, calls = self._controller()
        gen = controller.begin_turn()
        controller.start_speaking()
        controller.interrupt()
        self.assertEqual(calls["stop"], [gen])
        self.assertEqual(calls["cancel"], [gen])
        self.assertEqual(controller.state, VoiceState.INTERRUPTED)
        self.assertEqual(controller.stats["interruptions"], 1)

    def test_interrupt_without_live_work_supersedes_quietly(self):
        controller, calls = self._controller()
        controller.begin_turn()  # listening, nothing spoken yet
        controller.interrupt()
        self.assertEqual(calls["stop"], [])
        self.assertEqual(calls["cancel"], [])
        self.assertEqual(controller.stats["interruptions"], 1)

    def test_panic_stop_works_from_idle(self):
        controller, calls = self._controller()
        controller.panic_stop()
        self.assertEqual(controller.state, VoiceState.IDLE)
        self.assertEqual(len(calls["stop"]), 1)
        self.assertEqual(len(calls["cancel"]), 1)

    def test_stt_chunk_accepted_while_listening_only(self):
        controller, _ = self._controller()
        gen = controller.begin_turn()
        self.assertTrue(controller.accept_chunk(AudioChunk(gen, "stt")))
        controller.start_speaking()
        self.assertFalse(controller.accept_chunk(AudioChunk(gen, "stt")))

    def test_fail_and_reconnect_states(self):
        controller, _ = self._controller()
        controller.fail()
        self.assertEqual(controller.state, VoiceState.FAILED)
        controller.reconnecting()
        self.assertEqual(controller.state, VoiceState.RECONNECTING)

    def test_interrupt_latency_is_measured(self):
        ticks = iter([0.0, 1.0, 1.25, 2.0, 2.5])
        controller = VoiceTurnController(
            clock=lambda: next(ticks),
            on_stop_playback=lambda gen: None,
            on_cancel_generation=lambda gen: None)
        controller.begin_turn()
        controller.start_speaking()
        controller.interrupt()
        latency = controller.stats["last_interrupt_stop_latency_s"]
        self.assertIsNotNone(latency)
        self.assertGreaterEqual(latency, 0.0)


if __name__ == "__main__":
    unittest.main()
