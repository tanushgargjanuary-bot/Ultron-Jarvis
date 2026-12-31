"""
The second way to hold the conversation: speech in, a model, speech out.

WHAT IT IS
    Gemini Live is one socket carrying audio in, audio out, transcripts and tool
    calls together, with the turn boundary decided by the server. This is the
    same conversation assembled from three separate pieces — an STT, an LLM and
    a TTS — behind an object that emits the events main.py already reads.

    Everything upstream of `receive()` is unchanged: the avatar, the lip-sync,
    the self-echo guard, push-to-talk, the wake word, undo, the confirmation
    gate, memory, and every action and plugin. They cannot tell which engine is
    running, and that is the whole design.

WHAT IT HONESTLY COSTS
    Live answers in roughly 0.3-0.6s because there is no separate recognition
    step, no separate synthesis step and no round trip to find the end of a
    turn. Here there are all three, in series. On ordinary hardware expect
    1.5-4s, and a turn that calls a tool costs TWO model round trips rather than
    one, because a stateless chat API has to be asked again with the result.

    So this is not a faster assistant. It is the assistant continuing to work
    when the quota is gone, the network is down, or the microphone is not
    allowed to leave the building.

THE DEADLOCK THIS FILE IS SHAPED AROUND
    main.py calls `send_tool_response()` from INSIDE its `async for` over
    `receive()` — see the tool_call branch of `_receive_audio`. If that call
    waited for the generation it triggers, it would be waiting for events that
    only the loop it is blocking can consume. The whole turn would stop, once,
    on the first tool call, and look exactly like a model that hung.

    So every send method here does the same thing: record what happened, kick
    off work as a task, return. Nothing that main.py awaits ever waits for the
    model.

NO LANGUAGE LOGIC ANYWHERE IN THIS FILE
    Not a keyword, not a greeting, not a locale check. What language the
    assistant speaks is decided by the system prompt and the model, exactly as
    it is on Gemini. The STT is asked to detect rather than told what to expect,
    and the transcript is passed through without being inspected.
"""
from __future__ import annotations
from core import failures

import asyncio
import json
import re
import sys
import time
from typing import Any, AsyncIterator, Optional

from core import voice_style
from core.voice_turns import AudioChunk, VoiceState, VoiceTurnController

from providers import schema
from providers.base import DEFAULT_CAPS, FunctionCall, Msg

# How much conversation to carry. Gemini Live compresses its own context with a
# sliding window server-side; a stateless chat API has no such thing, so the
# window is kept here.
#
# Counted in characters rather than tokens on purpose: a real tokenizer would
# mean a dependency and a model-specific vocabulary, and the number it produces
# would still be an estimate for every model but one. Four characters per token
# is close enough for a budget whose only job is to stay well inside a context
# window.
_DEFAULT_HISTORY_CHARS = 24_000

# ── Finding the end of a turn ────────────────────────────────────────────────
# Gemini Live decides this on the server: it hears the user stop and closes the
# turn. Nothing here does that for us, so it is decided from the audio.
#
# Deliberately energy and silence, not a model. A neural voice-activity detector
# would be better at it and would also mean a second download, a second thing to
# warm up and a second thing that behaves differently per platform. Push-to-talk
# remains the exact answer for anybody who wants one; this is what makes the
# engine usable without it.
#
# The threshold is not a constant. A fixed one is wrong in both directions — it
# never triggers in a noisy room and never stops in a silent one — so the noise
# floor is measured continuously from the quietest recent frames and speech is
# whatever stands well above it.
_VAD_SILENCE_MS = 700      # quiet for this long after speech = the turn ended
_VAD_MIN_SPEECH_MS = 250   # shorter than this is a cough, a click, a door
_VAD_MAX_TURN_S = 30.0     # a runaway stream is flushed rather than kept for ever
_VAD_FLOOR_MARGIN = 3.5    # speech is this many times the measured noise floor
_VAD_ABSOLUTE_MIN = 0.006  # ...and never below this, so a silent room's own
                           # floor of near-zero cannot make hiss into speech

# ── Stopping a model that will not stop ──────────────────────────────────────
# Gemini Live ends a turn itself. A chat API does not: every tool result is a
# fresh request, and if the model answers it with the same tool call again, the
# loop has no floor.
#
# It happened on the first real attempt. "open whatsapp" opened WhatsApp four
# times — the tool worked, returned "Opened WhatsApp", and a small model asked
# for it again rather than replying. Every repeat launched the application
# again, on top of the copy already running.
#
# Two limits, because they catch different faults. A REPEATED call is a model
# that did not understand the result it got, and re-running the tool is
# actively harmful — so it is answered from what the tool already returned and
# never reaches the app twice. A long chain of DIFFERENT calls is a model
# wandering, which is not harmful but is not converging either, so it is capped
# and told to answer with what it has.
_MAX_TOOL_ROUNDS = 4

# How long to wait for the remaining results when a turn made several calls and
# one of them never answers.
#
# The model is only asked again once every call it made has a result, which is
# right — two calls made in one breath should be answered together. But "never"
# is a real outcome: a tool denied by the consent gate, a tool that raised before
# main.py could report anything, a result lost to an interrupt. Measured here:
# two calls, one answered → the turn stayed open for ever, the UI sat in THINKING,
# and only the stall watchdog got it out. A second and a half is enough for a
# parallel batch to land, and after that the missing result is recorded as missing
# and the model is told to carry on without it.
_PARTIAL_TOOL_GRACE = 1.5


class PipelineEngine:
    """STT -> LLM -> TTS, wearing the Live session's interface."""

    def __init__(self, llm, stt=None, tts=None, *, config=None,
                 log=None, history_chars: int = _DEFAULT_HISTORY_CHARS,
                 barge_in: bool = True):
        self._llm = llm
        self._stt = stt
        self._tts = tts
        # Generation-bound turn authority (issue #168): interrupt() stops
        # playback AND cancels the generation through this controller, and
        # _speak drops chunks from superseded generations. Speech-over-
        # playback DETECTION is _check_barge_in below: while SPEAKING,
        # sustained mic level above an adaptive floor interrupts. It needs
        # numpy for the level math; without it, honestly unavailable.
        try:
            import numpy  # noqa: F401
            self._barge_available = bool(barge_in)
        except Exception:  # noqa: BLE001 - no numpy, no detection, no claim
            self._barge_available = False
        self._barge_floor = _VAD_ABSOLUTE_MIN
        self._barge_speech_ms = 0.0
        self._voice_turns = VoiceTurnController(
            on_stop_playback=self._stop_playback_now,
            on_cancel_generation=self._cancel_generation_now)
        self._log = log or (lambda m: None)
        self._history_chars = history_chars
        self._release_task: Optional[asyncio.Task] = None

        self.caps = dict(DEFAULT_CAPS)
        llm_caps = getattr(llm, "caps", {}) or {}
        self.caps.update({
            "tools": bool(llm_caps.get("tools")),
            "tool_format": llm_caps.get("tool_format"),
            "max_tools": llm_caps.get("max_tools"),
            "max_tool_chars": llm_caps.get("max_tool_chars"),
            "vision": bool(llm_caps.get("vision")),
            "audio_out": tts is not None,
            # A local pipeline has no server deciding when the user has started
            # talking over it. The turn controller makes interruption stop
            # playback and drop stale audio; _check_barge_in (issue #168)
            # detects sustained speech over playback and interrupts. The
            # claim is true only when detection can actually run (numpy
            # present and barge_in not disabled).
            "barge_in": self._barge_available,
            "non_blocking": False,
            "resumption": False,
        })

        # The system prompt and the tool declarations come from the config
        # main.py already built for the Live session — same prompt, same tools,
        # same identity, same memory. Nothing is composed twice.
        self._system = ""
        self._tools: Optional[list] = None
        self._declarations: list = []
        if config is not None:
            self._read_config(config)

        self._history: list[dict] = []
        self._queue: asyncio.Queue = asyncio.Queue()
        self._gen: Optional[asyncio.Task] = None
        self._closed = False
        # Tool calls handed out and not yet answered. A model that emits two
        # calls in one turn must have BOTH answered before the next generation,
        # or the second result arrives with no call to attach to and several
        # servers reject the whole request for it.
        self._awaiting: dict[str, str] = {}
        # What has already been run this turn: signature -> the result the tool
        # gave. Cleared when the user speaks again.
        self._done_calls: dict[str, str] = {}
        self._pending_sigs: dict[str, str] = {}
        self._rounds = 0
        # Something arrived while a generation was running and still needs an
        # answer once that one is finished.
        self._followup = False
        self._mic: list[bytes] = []
        self._mic_bytes = 0
        # Turn detection state. `auto_turn` is off unless something switches it
        # on, so push-to-talk keeps behaving exactly as it does today.
        self.auto_turn = False
        self._on_turn_end = None          # set by main.py: what to do on a flush
        # None = not built yet, False = unavailable on this machine.
        self._detector = None
        self._vad_floor = _VAD_ABSOLUTE_MIN
        self._vad_speech_ms = 0.0
        self._vad_quiet_ms = 0.0
        self._vad_started = False
        # Per-turn stage timings, printed to the console when the turn ends.
        self._timing: dict = {}

    def _sync_llm_caps(self) -> None:
        """Keep dynamic route capabilities (such as vision) aligned with the active route."""
        llm_caps = getattr(self._llm, "caps", None)
        if isinstance(llm_caps, dict) and "vision" in llm_caps:
            self.caps["vision"] = bool(llm_caps["vision"])

    async def _try_route_switch(self, text: str, *, emit_heard: bool) -> bool:
        """Intercept a local route-control phrase before spending an LLM turn."""
        switch = getattr(self._llm, "handle_switch", None)
        response = switch(text) if callable(switch) else None
        if response is None:
            return False
        self._sync_llm_caps()
        self._history.append({"role": "user", "content": text})
        self._history.append({"role": "assistant", "content": response})
        self._done_calls.clear()
        self._rounds = 0
        if emit_heard:
            await self._emit(Msg.heard(text))
        await self._emit(Msg.said(response))
        # A route-switch answer is spoken outside _generate; give it its own
        # generation (issue #168) so the gate admits it and interrupt() can
        # still supersede it like any other turn.
        generation = self._voice_turns.begin_turn()
        try:
            await self._speak(response, generation)
        finally:
            if self._voice_turns.generation == generation:
                self._voice_turns.set_state(VoiceState.IDLE)
        await self._emit(Msg.turn_end())
        return True

    # ── configuration ────────────────────────────────────────────────────────
    def _read_config(self, config) -> None:
        si = getattr(config, "system_instruction", None)
        if si:
            self._system = si if isinstance(si, str) else str(si)

        decls: list = []
        for group in (getattr(config, "tools", None) or []):
            fd = (group.get("function_declarations") if isinstance(group, dict)
                  else getattr(group, "function_declarations", None))
            if fd:
                decls.extend(fd)

        self._declarations = schema.budget(
            decls,
            max_tools=self.caps.get("max_tools"),
            max_chars=self.caps.get("max_tool_chars"),
        )
        fmt = self.caps.get("tool_format")
        if not self.caps.get("tools") or not self._declarations:
            self._tools = None
        elif fmt == "prompt":
            # No native tool calling: the declarations become part of the
            # instructions and the reply is parsed. Less reliable than a real
            # tool API, and the engine says so through caps rather than
            # pretending the difference is not there.
            self._system = (self._system + "\n\n"
                            + schema.to_prompt(self._declarations)).strip()
            self._tools = None
        else:
            self._tools = schema.convert(self._declarations, fmt)

        kept, total = len(self._declarations), len(decls)
        if kept < total:
            self._log(f"SYS: {kept} of {total} tools declared "
                      f"({schema.payload_size(self._declarations):,} chars) — "
                      f"this model's budget.")

    def tool_names(self) -> list[str]:
        """What the model was actually offered. main.py uses this to decide what
        the assistant should be told it cannot do."""
        out = []
        for d in self._declarations:
            n = d.get("name") if isinstance(d, dict) else getattr(d, "name", "")
            if n:
                out.append(n)
        return out

    # ── history ──────────────────────────────────────────────────────────────
    def _messages(self) -> list[dict]:
        msgs = [{"role": "system", "content": self._system}] if self._system else []
        return msgs + self._trimmed()

    def _trimmed(self) -> list[dict]:
        """The tail of the conversation that fits the budget.

        Trimmed from the front, and never through the middle of an exchange: a
        tool result whose call has been trimmed away is an orphan that several
        servers reject outright, and a model that keeps the result without the
        request reads it as something the user said.
        """
        total, cut = 0, 0
        for i in range(len(self._history) - 1, -1, -1):
            total += len(json.dumps(self._history[i], ensure_ascii=False))
            if total > self._history_chars:
                cut = i + 1
                break
        while cut < len(self._history) and self._history[cut].get("role") == "tool":
            cut += 1
        return self._history[cut:]

    # ── the four methods main.py calls ───────────────────────────────────────
    async def send_realtime_input(self, *, audio) -> None:
        """Microphone PCM. Buffered until the turn ends; recognised then.

        Nothing is sent anywhere while the user is still speaking. With no STT
        configured the bytes are dropped rather than accumulated, so text-only
        operation does not grow a buffer nobody will ever read.
        """
        if self._stt is None or self._closed:
            return
        data = _pcm_of(audio)
        if not data:
            return
        self._mic.append(data)
        self._mic_bytes += len(data)
        self._check_barge_in(data)
        if self.auto_turn:
            await self._watch_for_turn_end(data)

    def _check_barge_in(self, frame: bytes) -> None:
        """Speech over playback -> interrupt (issue #168).

        While the assistant is SPEAKING, sustained mic level above an
        adaptive floor for at least _VAD_MIN_SPEECH_MS interrupts the
        turn through the controller (playback stops, the generation is
        superseded). The floor is learned only while NOT speaking —
        playback echo must never raise the bar — tracks downward fast
        and upward slowly, mirroring the turn-end VAD. A single loud
        frame (a cough, a click) never interrupts: the sustain bar is
        the same 250ms the turn detector requires for speech to count.

        Honest limits: this is level-based detection, not echo
        cancellation. Loud speakers in a quiet room can false-trigger;
        threshold tuning on real hardware remains the owner's proof
        run. Failure anywhere here is silent no-barge — detection must
        never break the audio path.
        """
        if not self._barge_available:
            return
        try:
            from providers import audio as _a

            samples = _a.to_float32(frame)
            if samples.size == 0:
                return
            import numpy as np

            rms = float(np.sqrt(np.mean(samples * samples)))
        except Exception:  # noqa: BLE001 - detection must never break audio
            return
        ms = samples.size / _a.MIC_RATE * 1000.0
        if self._voice_turns.state is not VoiceState.SPEAKING:
            if rms < self._barge_floor:
                self._barge_floor = rms
            else:
                self._barge_floor += (rms - self._barge_floor) * 0.002
            self._barge_speech_ms = 0.0
            return
        threshold = max(self._barge_floor * _VAD_FLOOR_MARGIN,
                        _VAD_ABSOLUTE_MIN)
        if rms >= threshold:
            self._barge_speech_ms += ms
            if self._barge_speech_ms >= _VAD_MIN_SPEECH_MS:
                self._barge_speech_ms = 0.0
                self.interrupt()
        else:
            self._barge_speech_ms = 0.0

    def _turn_detector(self):
        """The spectral turn detector, built once, or None where it cannot work.

        `core/audio_features.py` decides from spectral flatness and zero-crossing
        rate whether a frame is speech at all, which loudness alone cannot do —
        the reason a keyboard, a fan or a television used to hold a turn open.
        It is optional on purpose: a machine without numpy still gets a working
        assistant through the RMS path below, just a less discriminating one.
        """
        if self._detector is False:
            return None
        if self._detector is None:
            try:
                from core.audio_features import TurnEndDetector
                from providers import audio as _a

                self._detector = TurnEndDetector(
                    _a.MIC_RATE,
                    silence_ms=_VAD_SILENCE_MS,
                    min_speech_ms=_VAD_MIN_SPEECH_MS,
                    max_turn_s=_VAD_MAX_TURN_S,
                )
            except Exception as exc:                 # noqa: BLE001 - never fatal
                self._log(f"[turn-end] spectral detector unavailable ({exc}); using levels")
                self._detector = False
                return None
        return self._detector

    async def _watch_for_turn_end(self, frame: bytes) -> None:
        """Decide from the audio whether the user has finished speaking."""
        from providers import audio as _a

        samples = _a.to_float32(frame)
        if samples.size == 0:
            return
        import numpy as np

        detector = self._turn_detector()
        if detector is not None:
            state = detector.push(samples)
            if state == "end":
                self._reset_vad()
                await self.flush_microphone()
                return
            if state == "idle" and not detector.started:
                # Same pre-roll trimming as the level path: keep just enough to
                # carry a leading consonant into whatever is said next.
                self._trim_pre_roll(_a)
            return

        rms = float(np.sqrt(np.mean(samples * samples)))
        ms = samples.size / _a.MIC_RATE * 1000.0

        # The floor tracks downward quickly and upward slowly: a room that goes
        # quiet should be recognised at once, while one loud moment must not
        # raise the bar so far that the next sentence is inaudible to it.
        if rms < self._vad_floor:
            self._vad_floor = rms
        else:
            self._vad_floor += (rms - self._vad_floor) * 0.002

        threshold = max(self._vad_floor * _VAD_FLOOR_MARGIN, _VAD_ABSOLUTE_MIN)

        if rms >= threshold:
            self._vad_speech_ms += ms
            self._vad_quiet_ms = 0.0
            if self._vad_speech_ms >= _VAD_MIN_SPEECH_MS:
                self._vad_started = True
            return

        if not self._vad_started:
            # Nothing said yet. Do not let a long quiet stretch accumulate into
            # a buffer that will be transcribed as silence — keep only enough to
            # carry the leading consonant of whatever comes next.
            self._trim_pre_roll(_a)
            self._vad_speech_ms = 0.0
            return

        self._vad_quiet_ms += ms
        max_bytes = int(_a.MIC_RATE * _VAD_MAX_TURN_S) * _a.SAMPLE_WIDTH
        if self._vad_quiet_ms >= _VAD_SILENCE_MS or self._mic_bytes >= max_bytes:
            self._reset_vad()
            await self.flush_microphone()

    def _trim_pre_roll(self, audio_module) -> None:
        """Keep only the last 0.3 s of a turn that has not started yet."""
        keep = int(audio_module.MIC_RATE * 0.3) * audio_module.SAMPLE_WIDTH
        while self._mic_bytes > keep and len(self._mic) > 1:
            self._mic_bytes -= len(self._mic.pop(0))

    def _reset_vad(self) -> None:
        self._vad_speech_ms = 0.0
        self._vad_quiet_ms = 0.0
        self._vad_started = False
        detector = self._detector
        if detector not in (None, False):
            detector.reset()

    async def send_client_content(self, *, turns, turn_complete: bool = True) -> None:
        """A user turn: text, an image, or both. Starts a generation."""
        if self._closed:
            return
        parts = (turns or {}).get("parts") if isinstance(turns, dict) else None
        content = self._to_content(parts or [])
        if content in ("", []):
            return
        if isinstance(content, str) and await self._try_route_switch(content, emit_heard=False):
            return

        # NOT emitted as "what the user said" — see `heard_speech`.
        #
        # `send_client_content` is how main.py injects everything: a system
        # alert about GPU load, a captured screenshot, the morning briefing, a
        # proactive check-in. All of them are `role: user`, because that is the
        # only way to put text into a conversation.
        #
        # Emitting an input transcript for each of them put them in the activity
        # log as though the person had said them. A real one read:
        #
        #     You: heyyy open whatsapp [SYSTEM_ALERT] GPU load is at 96%. ...
        #
        # Gemini Live does not do that: its `input_transcription` reports what
        # the MICROPHONE heard and nothing else, so injected text never appears
        # there. The engine matches it — the transcript is emitted where speech
        # is actually recognised, in `flush_microphone`.
        self._history.append({"role": "user", "content": content})
        self._done_calls.clear()
        self._rounds = 0
        self._queue_generation()

    async def send_tool_response(self, *, function_responses) -> None:
        """Tool results. Returns immediately — see the module docstring."""
        if self._closed:
            return
        started = self._timing.get("tool_at")
        if started:
            self._tick("tools", time.monotonic() - started)
            self._timing["tool_names"] = ", ".join(
                sorted(set(self._awaiting.values()))) or ""
        for fr in function_responses or []:
            call_id = str(getattr(fr, "id", "") or "")
            name = str(getattr(fr, "name", "") or self._awaiting.get(call_id, ""))
            payload = getattr(fr, "response", None)
            if isinstance(payload, dict) and "result" in payload:
                payload = payload["result"]
            sig = getattr(self, "_pending_sigs", {}).pop(call_id, "")
            if sig:
                self._done_calls[sig] = _stringify(payload)
            self._history.append({
                "role": "tool",
                "tool_call_id": call_id or name,
                "name": name,
                "content": _stringify(payload),
            })
            self._awaiting.pop(call_id, None)

        # Ask the model again once every call it made has an answer — or once the
        # ones that are never going to answer have had their moment.
        if not self._awaiting:
            self._cancel_release()
            self._start_generation()
        else:
            self._arm_release()

    def _arm_release(self) -> None:
        """(Re)start the wait for missing results — measured from the last one in."""
        self._cancel_release()
        self._release_task = asyncio.create_task(self._release_partial())

    def _cancel_release(self) -> None:
        task = getattr(self, "_release_task", None)
        if task is not None and not task.done():
            task.cancel()
        self._release_task = None

    async def _release_partial(self) -> None:
        """Let the stragglers go and let the turn finish.

        A call with no result is written into the history as having no result
        rather than being dropped: an assistant turn that announced two calls and
        answered one is a transcript the vendor's API will reject on the next
        request, which would turn a missing tool result into a dead session.
        """
        try:
            await asyncio.sleep(_PARTIAL_TOOL_GRACE)
        except asyncio.CancelledError:
            return
        if self._closed or not self._awaiting:
            return
        missing = dict(self._awaiting)
        for call_id, name in missing.items():
            self._awaiting.pop(call_id, None)
            self._pending_sigs.pop(call_id, None)
            self._history.append({
                "role": "tool", "tool_call_id": call_id, "name": name,
                "content": f"No result came back from {name}.",
            })
        self._log(f"SYS: no result from {', '.join(sorted(missing.values()))} - "
                  f"carrying on without it.")
        self._start_generation()

    async def receive(self) -> AsyncIterator[Msg]:
        """Yield the engine's messages (text, audio, tool calls, turn ends) as they are produced, until
        the engine is closed.
        """
        while True:
            msg = await self._queue.get()
            if msg is None:
                return
            yield msg

    async def close(self) -> None:
        """Close the engine: mark it closed, stop releasing audio, cancel a generation that is running,
        and end `receive` by queuing the stop marker.
        """
        self._closed = True
        self._cancel_release()
        if self._gen and not self._gen.done():
            self._gen.cancel()
        await self._queue.put(None)

    async def warmup(self) -> None:
        """Get every part ready before the user speaks.

        Measured on the speech model: without this the FIRST thing anybody says
        is answered after 8.9 seconds and everything after it after 1.2. The
        eight seconds are a one-off cost of bringing the recogniser up, and the
        worst possible moment to spend them is the first sentence — a person who
        waits that long assumes it is broken and says it again, which produces
        two overlapping turns.
        """
        # Both ends, concurrently: the speech model and the voice each have a
        # one-off cost, and they do not need each other.
        jobs = []
        for part in (self._stt, self._tts):
            warm = getattr(part, "warmup", None)
            if warm is not None:
                jobs.append(warm(self._log))
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)

    # ── interruption ─────────────────────────────────────────────────────────
    def _stop_playback_now(self, _generation: int) -> None:
        """Halt TTS playback at once (issue #168); absence of stop() is tolerated."""
        stop = getattr(self._tts, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception as error:  # a stop failure must not mask the interrupt
                failures.note("orchestrator.tts_stop", error)

    def _cancel_generation_now(self, _generation: int) -> None:
        """Cancel the in-flight generation task, if one is running."""
        if self._gen and not self._gen.done():
            self._gen.cancel()

    def _spawn_generation(self):
        """Start a generation under a fresh turn-controller generation."""
        self._voice_turns.begin_turn()
        self._voice_turns.set_state(VoiceState.THINKING)
        return asyncio.create_task(self._generate())

    def interrupt(self) -> None:
        """Stop the current generation. Called when the user talks over it.

        The generation is cancelled but the history is left as it is: whatever
        was already said was heard, and deleting it would make the assistant
        deny having said something the user is replying to.

        Delegated to the turn controller (issue #168): playback stops
        (cancelling the asyncio task alone never stopped the audio
        thread), the generation is superseded so late chunks are
        dropped, and the task is cancelled.
        """
        self._voice_turns.interrupt()

    # ── generation ───────────────────────────────────────────────────────────
    def _queue_generation(self) -> None:
        """Answer this, after whatever is already being answered.

        The first version cancelled the generation in flight. That is right for
        a person talking over the assistant — and `interrupt()` is what does
        that — but `send_client_content` is ALSO how a background monitor drops
        a GPU alert into the conversation, and it fired while the assistant was
        halfway through answering something else. The answer in progress was
        cancelled and replaced by a reply about the graphics card.

        Nothing that arrives this way is urgent enough to destroy an answer the
        user is waiting for. It waits its turn.
        """
        if self._gen and not self._gen.done():
            self._followup = True
            return
        self._gen = self._spawn_generation()

    def _start_generation(self) -> None:
        """Generate now, replacing anything running. Only used where the
        conversation genuinely moved on — a tool result completing the turn."""
        if self._gen and not self._gen.done():
            self._gen.cancel()
        self._gen = self._spawn_generation()

    async def _generate(self) -> None:
        """Run one turn: stream the language model's reply, speak it a sentence at a time, and run the
        tool calls it makes.

        The visible text goes through a reasoning filter that hides the model's thinking. A whole
        sentence is emitted and spoken at a time, never a fragment. A chat API sends tokens, and
        emitting them as they came made an activity log of "Hel lo !". Sentences join back correctly
        and are also what the voice synthesises, so speech starts at the first full stop and not at
        the end of the reply. A failure of the language model is reported (`_report`), said aloud,
        and the turn is ended.
        """
        generation = self._voice_turns.generation  # turn authority (issue #168)
        said: list[str] = []
        calls: list[FunctionCall] = []
        t0 = time.monotonic()
        first_word = None
        thinking = _ReasoningFilter()
        pending = ""            # visible text not yet a whole sentence
        try:
            async for ev in self._llm.chat(self._messages(), self._tools):
                if ev.get("text"):
                    visible = thinking.feed(ev["text"])
                    if visible and first_word is None:
                        first_word = time.monotonic() - t0
                    pending += visible
                    # Emit and speak a SENTENCE at a time — never a fragment.
                    #
                    # main.py joins transcript pieces with a space, because
                    # Gemini Live sends whole phrases. A chat API sends tokens,
                    # so emitting them as they arrive produced
                    # "Hel lo ! How c an I assis t y ou today?" in the activity
                    # log. Sentences join back together correctly, and they are
                    # also the unit the voice synthesises, so speech now starts
                    # at the first full stop instead of at the end of the reply.
                    ready, pending = _take_sentences(pending)
                    for sentence in ready:
                        said.append(sentence)
                        await self._emit(Msg.said(sentence))
                        await self._speak(sentence, generation)
                if ev.get("tool_calls"):
                    calls.extend(ev["tool_calls"])

            pending += thinking.flush()
            if pending.strip():
                said.append(pending.strip())
                if first_word is None:
                    first_word = time.monotonic() - t0
                await self._emit(Msg.said(pending.strip()))
                await self._speak(pending.strip(), generation)
            if thinking.hid:
                self._timing["thought"] = thinking.hid

            text = "".join(said)

            # A prompt-mode model answers with JSON instead of a tool-call field.
            if not calls and self.caps.get("tool_format") == "prompt":
                parsed = _parse_prompt_call(text, set(self.tool_names()))
                if parsed:
                    calls, text = [parsed], ""

            if calls:
                self._rounds += 1

                # A call this turn has already made is answered from what it
                # returned the first time. It never reaches main.py, so the
                # application is never launched twice — which is the difference
                # between a wasted round trip and four copies of WhatsApp.
                fresh, repeats = [], []
                for c in calls:
                    if _signature(c) in self._done_calls:
                        repeats.append(c)
                    else:
                        fresh.append(c)

                if repeats:
                    names = ", ".join(sorted({c.name for c in repeats}))
                    self._log(f"SYS: {names} was already done this turn - "
                              f"reusing the result instead of running it again.")
                    for c in repeats:
                        self._history.append({
                            "role": "assistant", "content": None,
                            "tool_calls": [{"id": c.id, "type": "function",
                                            "function": {"name": c.name,
                                                         "arguments": json.dumps(c.args)}}]})
                        self._history.append({
                            "role": "tool", "tool_call_id": c.id, "name": c.name,
                            "content": self._done_calls[_signature(c)]})

                if self._rounds > _MAX_TOOL_ROUNDS:
                    # Wandering rather than converging. Stop asking for tools
                    # and make it answer with what it has.
                    self._log(f"SYS: stopping after {_MAX_TOOL_ROUNDS} tool "
                              f"rounds - answering with what it has.")
                    self._history.append({
                        "role": "user",
                        "content": ("Do not call any more tools. Answer now, "
                                    "briefly, using what the tools already "
                                    "returned.")})
                    fresh = []

                if not fresh:
                    # Everything was a repeat, or the cap was reached: go
                    # straight back to the model rather than emitting nothing
                    # and leaving the turn open for ever.
                    self._start_generation()
                    return

                calls = fresh
                for c in calls:
                    self._done_calls.setdefault(_signature(c), "")

                entry: dict[str, Any] = {"role": "assistant", "content": text or None,
                                         "tool_calls": [
                                             {"id": c.id, "type": "function",
                                              "function": {"name": c.name,
                                                           "arguments": json.dumps(c.args)}}
                                             for c in calls]}
                self._history.append(entry)
                self._awaiting = {c.id: c.name for c in calls}
                self._pending_sigs = {c.id: _signature(c) for c in calls}
                # Say the acknowledgement before running the tool.
                #
                # A model that is about to use a tool usually says something
                # first — "one moment", "opening it now" — and this used to
                # return without speaking it. The words reached the log and the
                # avatar's mouth and never reached the speakers, so the
                # assistant appeared to mouth a sentence in silence and then go
                # quiet for however long the tool took. That short reply is the
                # whole point of the instant-acknowledgement behaviour; it is
                # worth more here than anywhere else, because a tool call is
                # exactly when the wait is long enough to need one.
                self._tick("llm", time.monotonic() - t0, first_word, text)
                # Already spoken, sentence by sentence, as it arrived.
                self._timing["tool_at"] = time.monotonic()
                await self._emit(Msg.calls(calls))
                # Armed here, not only when a result arrives, so the guarantee
                # does not depend on the caller remembering to answer: a call
                # that is never answered at all (consent refused, tool raised
                # before it could report) still ends the turn.
                self._arm_release()
                # No turn_end here: the turn continues once the results arrive.
                # Emitting one would make main.py log a half-finished answer as
                # if it were the whole reply.
                return

            self._tick("llm", time.monotonic() - t0, first_word, text)
            if text:
                self._history.append({"role": "assistant", "content": text})

            self._log(f"SYS: replied in {time.monotonic() - t0:.1f}s")
            self._print_timing()
            await self._emit(Msg.turn_end())
            if self._followup:
                # Something was injected while this answer was being produced.
                self._followup = False
                self._gen = self._spawn_generation()

        except asyncio.CancelledError:
            raise
        except Exception as e:
            # A failed generation must still end the turn. Without this the UI
            # sits in THINKING for ever and the stall watchdog reconnects an
            # engine whose only problem was one bad request.
            self._report("the language model", self._llm, e)
            await self._emit(Msg.said(_failure_line("the language model", e)))
            await self._emit(Msg.turn_end())
        finally:
            # Back to idle only if this generation is still the live one — a
            # followup spawned above owns the controller state now.
            if self._voice_turns.generation == generation:
                self._voice_turns.set_state(VoiceState.IDLE)
            if callable(getattr(self._llm, "handle_switch", None)):
                self._sync_llm_caps()

    async def _emit_audio_gated(self, pcm: bytes, generation: int) -> bool:
        """Emit one chunk only while *generation* is the live one (issue #168).

        Chunks are stamped with the generation that produced them, so a
        superseded turn's audio is dropped (and counted by the controller)
        even if a new turn has already begun. Returns True when emitted;
        False tells the caller to stop speaking for the dead turn. The
        first live chunk of a listening/thinking turn moves it to SPEAKING.
        """
        if (self._voice_turns.state in (VoiceState.LISTENING, VoiceState.THINKING)
                and generation == self._voice_turns.generation):
            self._voice_turns.start_speaking()
        chunk = AudioChunk(generation=generation, kind="tts", payload=pcm)
        if not self._voice_turns.accept_chunk(chunk):
            return False
        await self._emit(Msg.audio(pcm))
        return True

    async def _speak(self, text: str, generation: int) -> None:
        """Synthesise one sentence with the voice and emit its audio.

        The text is cleaned for speech first. The language the user was heard speaking is passed on
        only to a voice that takes one. The time to the first sound and the seconds of audio are
        recorded for the turn's timing summary.
        """
        if self._tts is None:
            return
        text = _speakable(text)
        if not text.strip():
            return
        from providers import audio as _a

        t0 = time.monotonic()
        first = None
        total = 0
        # The language the user was heard speaking, handed to a voice that has
        # one per language. A voice that does not take the argument never sees
        # it — this is the only place that knows both halves.
        kwargs = {}
        language = getattr(self._stt, "detected_language", "")
        if language and _accepts_language(self._tts):
            kwargs["language"] = language
        try:
            async for pcm in self._tts.speak(text, **kwargs):
                if pcm:
                    if first is None:
                        first = time.monotonic() - t0
                    total += len(pcm)
                    ack = await self._emit_audio_gated(pcm, generation)
                    if not ack:
                        return
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Speech failing is NOT the model failing, and saying so was wrong
            # in a way that cost real time: with a broken voice the assistant
            # reported "I could not reach the model", which sent the search to
            # the language model — the one part that was working.
            self._report("the voice", self._tts, e)
            return

        # Accumulated rather than assigned: a turn that calls a tool speaks
        # twice, and the report should show what the voice cost for the whole
        # turn rather than for whichever half finished last.
        t = self._timing
        t["tts"] = t.get("tts", 0.0) + (time.monotonic() - t0)
        if t.get("tts_first") is None:
            t["tts_first"] = first
        # Seconds of sound produced, from the byte count: 16-bit mono at the
        # speaker's rate. Worth printing next to the time it took, because
        # "1.5s to make 2.1s of speech" and "1.5s to make 0.2s" are opposite
        # situations that a duration on its own cannot tell apart.
        t["spoke_s"] = t.get("spoke_s", 0.0) + (
            total / float(_a.SPEAKER_RATE * _a.SAMPLE_WIDTH))

    # ── where the seconds went ───────────────────────────────────────────────
    # A local pipeline is three services in series, and when a turn takes
    # nineteen seconds the only useful question is which of them took them. From
    # the outside all three look identical: silence.
    #
    # Printed to the console, never to the activity log — it is diagnostic
    # output, and the log is something the user reads. Set MARK_NO_TIMING=1 to
    # silence it.
    def _tick(self, key: str, value, first=None, text: str = "") -> None:
        t = self._timing
        t[key] = t.get(key, 0.0) + float(value or 0.0)
        if first is not None and t.get(f"{key}_first") is None:
            t[f"{key}_first"] = first
        if text:
            t["chars"] = t.get("chars", 0) + len(text)

    def _print_timing(self) -> None:
        """Print a timing table for the turn (hear, think, tools, speak and the total, each with its
        time and a detail) and reset the timings. Skipped when `MARK_NO_TIMING` is set.
        """
        import os

        if os.environ.get("MARK_NO_TIMING"):
            self._timing = {}
            return
        t, self._timing = self._timing, {}
        if not t:
            return

        def row(label: str, secs, detail: str) -> str:
            bar = "#" * min(30, int((secs or 0) * 2))
            return f"[Pipeline]   {label:<7}{(secs or 0):>7.2f}s  {bar:<30}  {detail}"

        lines = ["[Pipeline] -- turn " + "-" * 52]
        total = 0.0
        if "stt" in t:
            total += t["stt"]
            lines.append(row("hear", t["stt"],
                             f"{t.get('heard_s', 0):.1f}s of speech"
                             f"  |  {_name_of(self._stt)}"))
        if "llm" in t:
            total += t["llm"]
            first = t.get("llm_first")
            detail = (f"first word {first:.2f}s  |  " if first else "")
            hidden = t.get("thought", 0)
            lines.append(row("think", t["llm"],
                             f"{detail}{t.get('chars', 0)} chars"
                             + (f"  |  {hidden} thought (hidden)" if hidden else "")
                             + f"  |  {_name_of(self._llm)}"))
        if "tools" in t:
            total += t["tools"]
            lines.append(row("tools", t["tools"], t.get("tool_names", "")))
        if "tts" in t:
            total += t["tts"]
            first = t.get("tts_first")
            detail = (f"first sound {first:.2f}s  |  " if first else "")
            lines.append(row("speak", t["tts"],
                             f"{detail}{t.get('spoke_s', 0):.1f}s of audio"
                             f"  |  {_name_of(self._tts)}"))
        lines.append("[Pipeline]   " + "-" * 68)
        lines.append(f"[Pipeline]   {'total':<7}{total:>7.2f}s")
        _console("\n".join(lines))

    # ── saying what actually broke ───────────────────────────────────────────
    def _report(self, what: str, provider, exc: Exception) -> None:
        """Name the part, name the address, and put the traceback on the console.

        Two faults are being fixed here at once, both found by trying to debug a
        real failure from the activity log alone:

        THE LOG DID NOT SAY WHICH PART. Three services can fail in a local
        pipeline — recognition, the model, the voice — and every one of them
        produced the same "ConnectError: All connection attempts failed". That
        sentence names no host, so it cannot be acted on: it is equally
        consistent with Ollama being down and with ElevenLabs being unreachable.

        THE CONSOLE SAID NOTHING AT ALL. Everything here went to the activity
        log and nowhere else, so the terminal — where a person debugging this
        actually looks, and where main.py prints every other failure with a
        traceback — stayed empty.
        """
        import traceback

        where = _target_of(provider)
        detail = " ".join(str(exc).split())[:160] or exc.__class__.__name__
        self._log(f"SYS: {what} failed{f' ({where})' if where else ''} - "
                  f"{type(exc).__name__}: {detail}")
        _console(f"[Pipeline] {what} failed"
                 f"{f' at {where}' if where else ''}: "
                 f"{type(exc).__name__}: {detail}")
        traceback.print_exception(type(exc), exc, exc.__traceback__)

    async def _emit(self, msg: Msg) -> None:
        if not self._closed:
            await self._queue.put(msg)

    # ── conversion ───────────────────────────────────────────────────────────
    def _to_content(self, parts: list) -> Any:
        from providers.llm_openai import parts_to_openai
        content = parts_to_openai(parts)
        if isinstance(content, list) and not self.caps.get("vision"):
            # The model cannot see. Keep the words rather than sending an image
            # the endpoint will reject, and say what was dropped — silently
            # losing a screenshot makes the assistant look like it ignored the
            # question.
            kept = [p["text"] for p in content if p.get("type") == "text"]
            dropped = len(content) - len(kept)
            if dropped:
                kept.append("[an image was attached; this model cannot see "
                            "images, so it was not included]")
            return "\n".join(kept)
        return content

    # ── speech recognition, at the end of a turn ─────────────────────────────
    async def flush_microphone(self, sample_rate: int = 16000) -> str:
        """Recognise what has been buffered and start a turn with it.

        Called by whatever decides a turn has ended — push-to-talk releasing,
        or voice activity detection. Kept separate from `send_realtime_input`
        because those two decisions belong to different parts of the app, and
        the engine should not be the thing guessing when someone stopped
        talking.
        """
        if self._stt is None or not self._mic:
            return ""
        pcm, self._mic, self._mic_bytes = b"".join(self._mic), [], 0
        from providers import audio as _a

        self._timing = {"heard_s": _a.duration_s(pcm, sample_rate)}
        t0 = time.monotonic()
        try:
            text = (await self._stt.transcribe(pcm, sample_rate)).strip()
        except Exception as e:
            self._report("speech recognition", self._stt, e)
            return ""
        self._timing["stt"] = time.monotonic() - t0
        if text:
            # Route-control phrases are parsed locally before generation. They
            # are recorded as a user/assistant exchange, so switching models
            # does not discard the conversation held by this engine.
            if await self._try_route_switch(text, emit_heard=True):
                return text

            # THIS is what the user said, and the only thing that should reach
            # the activity log as "You:". Emitted here rather than in
            # `send_client_content`, which is also how the app injects system
            # alerts and screenshots — see the comment there.
            #
            # It also clears main.py's stall watchdog immediately, so a local
            # model taking its time never looks like a dead connection.
            await self._emit(Msg.heard(text))
            await self.send_client_content(
                turns={"role": "user", "parts": [{"text": text}]})
        return text


# ─────────────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────────────
class _ReasoningFilter:
    """Removes a reasoning model's private thinking from what gets said.

    WHY THIS IS NOT OPTIONAL FOR LOCAL MODELS
        The models people actually run at home — qwen3, deepseek-r1, and every
        distill of them — think out loud before answering, inside
        `<think>...</think>`. Several servers pass that straight through as
        ordinary content.

        Without this the assistant reads its own reasoning aloud: half a minute
        of "the user is greeting me, I should respond warmly, let me consider..."
        spoken in full, before the greeting. It also lands in the activity log,
        the session summary and the avatar's mouth, and it is stored in the
        conversation history where it costs context on every later turn.

    WHY IT IS A FILTER AND NOT A REGEX
        The text arrives in stream chunks, and a tag is regularly split across
        two of them — "<thi" then "nk>". A pattern applied per chunk sees
        neither. So the tail of each chunk is held back until it is long enough
        to be sure it is not the beginning of a tag.
    """

    _OPEN = ("<think>", "<thinking>", "<reasoning>")
    _CLOSE = ("</think>", "</thinking>", "</reasoning>")
    _HOLD = max(len(t) for t in _OPEN + _CLOSE)

    def __init__(self) -> None:
        self._buf = ""
        self._inside = False
        self.hid = 0            # characters removed, for the timing report

    def feed(self, chunk: str) -> str:
        """Whatever of `chunk` is safe to say out loud."""
        self._buf += chunk
        out = []
        while True:
            if self._inside:
                idx, tag = _first_of(self._buf, self._CLOSE)
                if idx < 0:
                    break
                self.hid += idx + len(tag)
                self._buf = self._buf[idx + len(tag):]
                self._inside = False
                continue
            idx, tag = _first_of(self._buf, self._OPEN)
            if idx < 0:
                break
            out.append(self._buf[:idx])
            self._buf = self._buf[idx + len(tag):]
            self._inside = True

        # Hold back enough characters to recognise a tag that is still arriving,
        # WHETHER OR NOT we are inside a block.
        #
        # The first version cleared the buffer outright while inside, on the
        # reasoning that all of it was hidden anyway. It is — but the tail of it
        # may be the first half of the CLOSING tag, and dropping that means the
        # block never ends and the entire rest of the answer is swallowed.
        # Measured against a stream split character by character, the whole reply
        # disappeared.
        keep = self._HOLD - 1
        if self._inside:
            if len(self._buf) > keep:
                self.hid += len(self._buf) - keep
                self._buf = self._buf[-keep:]
            return "".join(out)

        if len(self._buf) > keep:
            out.append(self._buf[:-keep])
            self._buf = self._buf[-keep:]
        return "".join(out)

    def flush(self) -> str:
        """The tail, once the stream has ended."""
        if self._inside:
            # An unterminated block. Dropping it is right: it is reasoning that
            # never reached a conclusion, and saying it is worse than silence.
            self.hid += len(self._buf)
            self._buf = ""
            return ""
        tail, self._buf = self._buf, ""
        return tail


def _first_of(text: str, tags) -> tuple:
    """The earliest of several tags in `text`, as (index, tag)."""
    best, found = -1, ""
    for tag in tags:
        i = text.find(tag)
        if i >= 0 and (best < 0 or i < best):
            best, found = i, tag
    return best, found


# The same two rules the voice uses to split — a space is required after `.!?`
# so version numbers survive, and not after the CJK, Arabic and Devanagari
# stops, which are not written with one.
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|(?<=[。！？؟۔।])\s*")


# Characters that belong in writing but not in speech.
#
# A model ends a friendly sentence with an emoji, and espeak — which is what
# Piper and every system voice phonemise with — has a NAME for each one. So
# "How can I help? 😊" is read out as "How can I help? smiling face with
# smiling eyes", which is both absurd and, at three seconds, longer than the
# sentence it decorates.
#
# Removed on the way to the voice ONLY. The emoji stays in the activity log and
# in the conversation history, because the model did write it and the person
# reading the log should see what was written.
#
# Ranges, not a list: a list of emoji is out of date the year it is written, and
# this has to work for whatever the model reaches for.
# EVERY RANGE HERE IS NARROW ON PURPOSE, AND THAT IS THE WHOLE LESSON.
#
# The first version ended with the range U+24C2-U+1F251, which is what most
# "strip emoji" snippets use. It spans a hundred and twenty thousand code
# points - including all of CJK. Tested with one Japanese sentence, it removed
# the sentence:
#
#     '日本語も大丈夫です。'  ->  ''
#
# An assistant that falls silent in Japanese, Chinese and Korean, in the name of
# not reading an emoji aloud. Nothing but a multilingual test would have caught
# it, and a range copied without checking is exactly how a project written in
# one language quietly breaks in every other.
_UNSPEAKABLE = re.compile(
    "["
    "🀀-🫿"     # emoji, pictographs, flags, skin tones
    "☀-➿"     # misc symbols and dingbats
    "←-⇿"     # arrows
    "⬀-⯿"     # shapes and more arrows
    "︀-️"     # variation selectors
    "‍"                 # zero-width joiner, which welds them together
    "™ℹ⁉‼"   # tm, info, !?, !!
    "]+", flags=re.UNICODE)


def _signature(call) -> str:
    """What makes two tool calls the same request.

    Name plus arguments, with the arguments sorted so key order cannot make an
    identical call look new. The call id is deliberately NOT part of it — the
    model issues a fresh id every time it repeats itself, which is exactly the
    case this exists to catch."""
    try:
        args = json.dumps(call.args or {}, sort_keys=True, ensure_ascii=False)
    except Exception:
        args = str(getattr(call, "args", ""))
    return f"{call.name}({args})"


def _speakable(text: str) -> str:
    """What is left of a reply once the parts a voice cannot say are gone.

    Emoji and symbols were already removed here. Formatting is removed too now,
    because a bulleted answer read aloud is the single clearest sign that a
    machine wrote it: `core/voice_style.py` flattens lists into sentences and
    drops openers like "Certainly!" before the voice ever sees the text.
    """
    cleaned = voice_style.spoken(_UNSPEAKABLE.sub(" ", text or ""))
    # Collapse the gaps the removal leaves, without touching line structure.
    return re.sub(r"[ 	]{2,}", " ", cleaned).strip()


def _take_sentences(buf: str) -> tuple:
    """(complete sentences, whatever is left over).

    Only complete ones are returned, so a sentence is never emitted twice and a
    half-formed one is never spoken. A buffer that has grown long without any
    punctuation at all — which happens, in several languages — is released at
    the last space rather than held for ever."""
    out = []
    while True:
        m = _SENTENCE_END.search(buf)
        if not m:
            break
        piece = buf[:m.end()].strip()
        if piece:
            out.append(piece)
        buf = buf[m.end():]
    if len(buf) > 320:
        cut = buf.rfind(" ", 0, 320)
        if cut > 0:
            out.append(buf[:cut].strip())
            buf = buf[cut:].lstrip()
    return out, buf


def _accepts_language(tts) -> bool:
    """Whether this voice can be told what language to speak.

    Asked rather than assumed, because the three voices differ and all three are
    valid: ElevenLabs detects it from the text itself, the system voice cannot
    change language at all, and Piper has one model per language and needs to be
    told. Introspection keeps that a property of each provider rather than a
    list kept here that goes stale."""
    import inspect
    try:
        return "language" in inspect.signature(tts.speak).parameters
    except Exception:
        return False


def _console(text: str) -> None:
    """Print, on a console that may not be able to spell.

    THIS PROJECT HAS ALREADY BEEN KILLED BY THIS ONCE. A status line carrying an
    emoji raised UnicodeEncodeError on a non-UTF-8 console - cp1254 on a Turkish
    Windows, cp1251 on a Russian one, cp932 on a Japanese one - and because the
    print sat outside the tool's own try/except it escaped into the receive loop
    and took the session down. Mark LV fixed that occurrence.

    The first version of the timing report brought it straight back, with
    box-drawing characters, and made it worse: this print sits INSIDE
    `_generate`'s try, so the failure was caught and reported as "the language
    model failed". A diagnostic that blames the wrong component is worse than no
    diagnostic, and it was the tests that noticed rather than a user.

    So the report is ASCII, and this is the second line of defence - an
    exception's own text can contain any character at all.
    """
    try:
        print(text)
    except Exception:
        try:
            enc = getattr(sys.stdout, "encoding", None) or "ascii"
            print(text.encode(enc, "replace").decode(enc, "replace"))
        except Exception as error:
            failures.note("engine_pipeline._console", error)


def _name_of(provider) -> str:
    """What to call a provider in a timing line — the model or voice actually in
    use, because "think 16.2s" is only actionable once you know which model."""
    if provider is None:
        return "none"
    # `last_voice` first: a language-following voice picks per turn, and the
    # report has to name what actually spoke rather than what was configured.
    for attr in ("last_voice", "model", "model_name", "voice"):
        value = getattr(provider, attr, "")
        if value:
            extra = ""
            if getattr(provider, "device", ""):
                extra = f"/{provider.device}"
            return f"{value}{extra}"
    engine = getattr(provider, "_engine", "")
    return str(engine) if engine else provider.__class__.__name__


def _target_of(provider) -> str:
    """Where a provider was pointed, for an error message that can be acted on.

    "All connection attempts failed" is httpx's wording and it names no host, so
    on its own it cannot tell anybody whether their local server is down or a
    hosted one is unreachable. The provider knows; it just was not being asked.
    """
    for attr in ("base", "base_url", "endpoint"):
        value = getattr(provider, attr, "")
        if value:
            return str(value)
    for attr in ("voice_id", "model", "model_name"):
        value = getattr(provider, attr, "")
        if value:
            return str(value)
    return provider.__class__.__name__ if provider is not None else ""


def _failure_line(what: str, exc: Exception) -> str:
    """What the assistant SAYS when a part of itself is broken.

    Spoken out loud, so it is a sentence rather than a stack trace — but it says
    which part, because "please try again" on a server that is not running is
    advice that cannot work and wastes the listener's time."""
    from core.routing import Refusal

    if isinstance(exc, Refusal):
        detail = str(exc).strip()
        if detail:
            sentence = detail[0].upper() + detail[1:]
            return sentence if sentence[-1] in ".!?" else sentence + "."
    name = type(exc).__name__.lower()
    if "connect" in name or "timeout" in name:
        return (f"I could not reach {what}. It looks like the server is not "
                f"running or the address is wrong — the details are in the log.")
    return f"Something went wrong with {what}. The details are in the log."


def _pcm_of(audio: Any) -> bytes:
    """The raw samples out of whatever `send_realtime_input` was handed.

    THIS IS WHERE THE ENGINE FIRST MET THE REAL CALLER AND LOST.
        main.py sends `audio=types.Blob(data=..., mime_type=...)` — an SDK
        object, because that is what the Live API wants. Every test here had
        passed a plain dict, so the engine read a dict, got a Blob, took `len()`
        of it, and raised.

        That exception is not survivable where it happens: `_send_realtime` is a
        member of the session's TaskGroup, so one TypeError cancels the receive
        loop, the microphone, playback and every monitor with it, and the connect
        loop starts over. The symptom is an assistant that reconnects every few
        seconds, reloads its speech model each time, and comes back asleep — with
        nothing in the log to say why.

        The lesson is not "handle Blob". It is that a contract written against
        the caller has to be tested against the caller.
    """
    if audio is None:
        return b""
    if isinstance(audio, (bytes, bytearray, memoryview)):
        return bytes(audio)
    if isinstance(audio, dict):
        return bytes(audio.get("data") or b"")
    data = getattr(audio, "data", None)          # types.Blob and anything like it
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    if isinstance(data, str):
        # Some SDK paths carry base64 rather than raw bytes.
        import base64
        try:
            return base64.b64decode(data)
        except Exception:
            return b""
    return b""


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content
                         if isinstance(p, dict) and p.get("type") == "text").strip()
    return ""


def _stringify(value: Any) -> str:
    """A tool's result, as the string a chat API expects."""
    if isinstance(value, str):
        return value
    if value is None:
        return "ok"
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def _parse_prompt_call(text: str, known: set[str]) -> Optional[FunctionCall]:
    """A tool call out of a prompt-mode model's reply.

    The model was asked for {"tool": ..., "args": {...}} and nothing else, and
    it will often wrap it in a code fence or a sentence anyway. The name is
    checked against the tools actually declared: a model that invents one is
    answering, not calling, and the reply should reach the user as words.
    """
    if not text or "{" not in text:
        return None
    chunk = text[text.find("{"):text.rfind("}") + 1]
    try:
        obj = json.loads(chunk)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    name = str(obj.get("tool") or obj.get("name") or "").strip()
    if name not in known:
        return None
    args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
    return FunctionCall(id=f"call_{name}", name=name, args=args)


def _make(cfg: dict) -> PipelineEngine:
    """Built from the ids stored in the panel, resolved through the registry."""
    from memory.config_manager import get_provider_config
    from providers import registry

    def part(slot: str):
        pid = str(cfg.get(slot) or "").strip()
        return registry.build(pid, get_provider_config(pid)) if pid else None

    llm = part("llm")
    if llm is None:
        raise RuntimeError("the pipeline engine needs a language model")
    return PipelineEngine(llm, part("stt"), part("tts"),
                          config=cfg.get("live_config"), log=cfg.get("log"))


PROVIDER = {
    "id": "pipeline",
    "kind": "engine",
    "label": "Local pipeline",
    "hint": "Speech recognition, a language model and speech synthesis, assembled",
    "requires": (),
    "needs": (),        # its parts are chosen in the panel, not typed in
    "caps": {},         # taken from whatever fills its slots
    "factory": _make,
}
