"""Voice turn controller: generation-bound interruption state (#168).

The voice loop's failure mode is stale audio: TTS chunks from the
answer being interrupted keep playing over the new turn, or a
cancelled generation's tool work completes anyway. This controller is
the transport-agnostic core that prevents it:

* every turn owns a generation id; every audio chunk is stamped with
  the generation that produced it, and chunks from any other
  generation are dropped and counted — never played;
* interrupt() is a state transition, not a hope: it stops playback,
  cancels the in-flight generation (callbacks carry the OLD
  generation so the canceller knows exactly what to tear down),
  supersedes the generation, and lands in INTERRUPTED;
* panic_stop() works from any state, independent of model completion,
  so stop/mute is always reachable (push-to-talk path);
* explicit states (idle/listening/transcribing/thinking/speaking/
  interrupted/reconnecting/failed) replace implicit "probably fine";
* transition timestamps are kept so interruption-stop latency is
  measurable instead of anecdotal. Latency on real hardware is
  measured by the engine adapters and labelled separately — this
  module measures its own transition latency only.

Engines that cannot detect speech over playback keep reporting
barge_in=False (core/orchestrator.py, providers/base.py) until their
adapter wires detection to interrupt(); this controller does not
claim barge-in it cannot detect. No Qt, no audio I/O: callbacks run
on the caller's thread, and the controller is lock-guarded so audio
threads and the UI bridge can share it safely.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from enum import Enum


class VoiceState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    THINKING = "thinking"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"
    RECONNECTING = "reconnecting"
    FAILED = "failed"


@dataclass(frozen=True)
class AudioChunk:
    """One audio unit, stamped with the generation that produced it."""

    generation: int
    kind: str            # "tts" (assistant playback) or "stt" (captured speech)
    seq: int = 0
    payload: object = None


class VoiceTurnController:
    """One conversation loop's generation/state authority."""

    def __init__(self, *, on_stop_playback=None, on_cancel_generation=None,
                 clock=time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._on_stop = on_stop_playback or (lambda generation: None)
        self._on_cancel = on_cancel_generation or (lambda generation: None)
        self._state = VoiceState.IDLE
        self._generation = 0
        self._dropped_stale = 0
        self._interruptions = 0
        self._transitions: list[tuple[str, float]] = []
        self._last_interrupt_at: float | None = None
        self._last_stop_at: float | None = None

    # -- introspection ------------------------------------------------------

    @property
    def state(self) -> VoiceState:
        with self._lock:
            return self._state

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @property
    def stats(self) -> dict:
        with self._lock:
            return {
                "state": self._state.value,
                "generation": self._generation,
                "dropped_stale_chunks": self._dropped_stale,
                "interruptions": self._interruptions,
                "last_interrupt_stop_latency_s": (
                    None if self._last_interrupt_at is None
                    or self._last_stop_at is None
                    else max(0.0, self._last_stop_at - self._last_interrupt_at)),
            }

    # -- transitions ----------------------------------------------------------

    def _enter(self, state: VoiceState) -> None:
        self._state = state
        self._transitions.append((state.value, self._clock()))

    def begin_turn(self) -> int:
        """Start a user turn under a fresh generation. Returns its id."""
        with self._lock:
            self._generation += 1
            self._enter(VoiceState.LISTENING)
            return self._generation

    def set_state(self, state: VoiceState) -> None:
        with self._lock:
            self._enter(VoiceState(state))

    def start_speaking(self) -> None:
        with self._lock:
            self._enter(VoiceState.SPEAKING)

    def accept_chunk(self, chunk: AudioChunk) -> bool:
        """True when the chunk belongs to the live generation and may play.

        Stale chunks (old generation) are dropped and counted. TTS
        chunks are only playable while SPEAKING; STT chunks only make
        sense while capture is live (LISTENING/TRANSCRIBING).
        """
        with self._lock:
            if chunk.generation != self._generation:
                self._dropped_stale += 1
                return False
            if chunk.kind == "tts" and self._state is not VoiceState.SPEAKING:
                self._dropped_stale += 1
                return False
            if chunk.kind == "stt" and self._state not in (
                    VoiceState.LISTENING, VoiceState.TRANSCRIBING):
                self._dropped_stale += 1
                return False
            return True

    def interrupt(self) -> int:
        """Barge-in: stop playback, cancel the live generation, supersede it.

        Fires on_stop_playback(old) and on_cancel_generation(old) exactly
        once per interruption, bumps the generation so any in-flight
        chunks are stale on arrival, and lands in INTERRUPTED. Calling
        it when nothing is speaking is a no-op that still supersedes —
        a late user turn must invalidate earlier output either way.
        Returns the new (live) generation id.
        """
        with self._lock:
            old = self._generation
            had_live_work = self._state in (VoiceState.SPEAKING, VoiceState.THINKING)
            self._last_interrupt_at = self._clock()
            self._enter(VoiceState.INTERRUPTED)
            self._generation += 1
            self._interruptions += 1
        if had_live_work:
            self._on_stop(old)
            self._last_stop_at = self._clock()
            self._on_cancel(old)
        return self._generation

    def panic_stop(self) -> None:
        """Always-reachable stop: halt playback and cancel, from any state."""
        with self._lock:
            old = self._generation
            self._enter(VoiceState.IDLE)
            self._generation += 1
        self._on_stop(old)
        self._on_cancel(old)

    def fail(self) -> None:
        with self._lock:
            self._enter(VoiceState.FAILED)

    def reconnecting(self) -> None:
        with self._lock:
            self._enter(VoiceState.RECONNECTING)
