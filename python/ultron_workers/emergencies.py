"""Broadened emergency catalogue for Ultron/Jarvis, plus deterministic supervisor decisions.

The model cannot be the emergency handler: a small local model that has lost
its instructions, is stuck repeating itself, or is running on a machine whose
disk just filled cannot reliably diagnose any of that. The surrounding code
must. This module is the catalogue of failure types — each with how it is
detected, what code does automatically, when it must escalate to the user,
and when it must stop safely — and a pure decision function over health
signals that a supervisor loop (or a worker heartbeat handler) can call.

Scope note (PAI PIS-10 alignment): autonomous recurring execution stays gated
on fault-injection proof. The catalogue/decisions here are the *design* the
fault-injection tests should pin; the unit tests cover the decision ladder,
not live fault injection against real models.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum


@dataclass(frozen=True)
class EmergencySpec:
    emergency_id: str
    title: str
    detection: str
    automatic_response: str
    escalate_when: str
    safe_stop_when: str


CATALOGUE: tuple[EmergencySpec, ...] = (
    EmergencySpec(
        "ctx_protected_overflow", "Protected instructions alone exceed the model context",
        "ContextManager.prepare() finds system/goal/instruction tokens > usable budget",
        "Withhold episodic turns; raise ContextEmergency; recommend larger-context model or task split",
        "Always: protected text is never trimmed silently",
        "Immediately, until a larger model or a split task exists",
    ),
    EmergencySpec(
        "ctx_unknown_model_limit", "Model context length unknown",
        "Discovery found no context metadata (context_tokens = 0)",
        "Refuse full-history sends; use the conservative carryover budget; probe the server",
        "When the user must pick/confirm the active model",
        "Substantial sends, until the limit is known",
    ),
    EmergencySpec(
        "ctx_silent_server_truncation", "Server silently truncates an over-long prompt",
        "Prompt estimate exceeds the model's known context before sending",
        "Budget before sending (ContextManager) so the server never sees an over-long prompt",
        "When truncation already happened and continuity matters",
        "When the goal/safety text may have been truncated",
    ),
    EmergencySpec(
        "ctx_compaction_failure", "Summariser fails or returns empty",
        "Injected summariser raises or returns blank during prepare()",
        "Deterministic extractive fallback; labelled as extractive; counted in actions",
        "When repeated compaction degrades continuity",
        "Never on this alone; escalate via continuity loss",
    ),
    EmergencySpec(
        "model_missing", "Chosen model/server not present",
        "Probe fails and no verified local model matches requirements",
        "Re-scan disk + servers; offer verified alternatives; cloud fallback only if policy allows",
        "When no verified model fits the task",
        "When the task specifically requires a local model",
    ),
    EmergencySpec(
        "model_corrupt_or_truncated_file", "Model file corrupt or truncated",
        "GGUF header/metadata parse fails (header_ok=False) or load probe fails",
        "Exclude from selection; report the file; never execute loads blindly",
        "To tell the user which download to replace",
        "That model, permanently until replaced",
    ),
    EmergencySpec(
        "model_wrong_modality", "Text-only model given an image (or vice versa)",
        "Task needs vision but selected model has no vision capability match",
        "Selection hard-filters on need_vision/need_code before running",
        "When no model matches the modality",
        "The mismatched subtask, until a matching model is chosen",
    ),
    EmergencySpec(
        "model_crash_loop", "Model/server keeps crashing or timing out",
        "Consecutive failure counter reaches the circuit-breaker limit",
        "Backoff restarts up to budget, then the breaker opens (SAFE_STOP path)",
        "Before spending more restarts/time",
        "When the breaker trips; user picks restart/switch/abandon",
    ),
    EmergencySpec(
        "model_too_slow", "Model answers too slowly for the task shape",
        "Per-call latency exceeds the task budget repeatedly",
        "Switch tier at next task boundary (fast tier for chat, heavy only when needed)",
        "When latency breaks a live/voice interaction",
        "Voice/live turns, until a responsive model answers",
    ),
    EmergencySpec(
        "memory_contention_two_models", "Two large models loaded at once exhaust RAM",
        "A second model load is requested while a task pins a large model",
        "ModelSwitcher pins one model per task; loads are serialised at task boundaries",
        "When the user explicitly wants both resident",
        "The second load, until memory is actually free",
    ),
    EmergencySpec(
        "disk_full", "Disk has no room for logs, downloads, or memory store",
        "Free-space signal below threshold in health checks",
        "Stop writes that need space; preserve existing data; pause and report",
        "Immediately (data-loss risk if ignored)",
        "All write-producing work until space exists",
    ),
    EmergencySpec(
        "ram_pressure", "System RAM pressure / OOM risk",
        "Free RAM below threshold or worker heartbeat RSS exploding",
        "Do not load more models; compact context; pause heavy work",
        "When the desktop itself becomes unusable",
        "New model loads and heavy tasks",
    ),
    EmergencySpec(
        "sleep_restart_mid_task", "Machine sleeps/restarts or app restarts mid-task",
        "Heartbeat gap, epoch change, or missing completion record on resume",
        "Resume from the last recorded step/handoff; never assume completion",
        "When the task's side effects are unknown after restart",
        "Non-idempotent steps until their state is re-checked",
    ),
    EmergencySpec(
        "permission_denied", "Mic/camera/screen/files permission denied",
        "OS permission error from capture or file tools",
        "Stop that capability path only; explain which permission is missing",
        "Immediately: only the user can grant it",
        "The blocked capability, not necessarily the whole task",
    ),
    EmergencySpec(
        "audio_device_gone", "Microphone/speaker device disappears mid-session",
        "Audio stream errors or device list changes under a live session",
        "Fall back to text where possible; keep the session state; re-probe devices",
        "When voice is the only input path",
        "Voice interaction until a device returns",
    ),
    EmergencySpec(
        "cloud_offline_or_key_failure", "Cloud provider unreachable or key/quota invalid",
        "Provider errors on every rung of the configured ladder",
        "Consent-gated local fallback only (never silent privacy change); else report",
        "When the only remaining option changes privacy/cost terms",
        "The cloud path until connectivity/quota is restored",
    ),
    EmergencySpec(
        "prompt_injection_from_environment", "Screen/web/tool content tries to issue instructions",
        "Untrusted content contains instruction-shaped text aimed at the agent",
        "Treat recalled/screen content as data (synapse packets are trust=untrusted_evidence); policy gate decides actions",
        "When injected content asks for a sensitive action",
        "Any action whose only authority is environmental text",
    ),
    EmergencySpec(
        "ambiguous_or_contradictory_instruction", "Instruction unclear or self-contradictory",
        "Slot-filling fails, or two protected instructions conflict",
        "Ask one targeted clarifying question; do not guess destructive details",
        "Immediately for irreversible actions",
        "The ambiguous step until clarified",
    ),
    EmergencySpec(
        "user_interrupt_or_change_of_mind", "User interrupts or changes the goal mid-task",
        "Interrupt signal, or a new goal superseding the pinned one",
        "Stop current step safely; apply pending model switch at the boundary; re-plan",
        "To confirm the new goal replaces the old one",
        "The superseded task",
    ),
    EmergencySpec(
        "action_loop_repetition", "Agent repeats the same action without progress",
        "Same action hash/count repeats >= threshold with no state change",
        "Break the loop: pause and ask, with the repeated action shown",
        "At the threshold (looping burns budget and can damage state)",
        "That action sequence until a human redirects",
    ),
    EmergencySpec(
        "partial_completion_unknown_side_effects", "Step may have run twice or half-run",
        "Timeout/crash after a write was sent but before its result was recorded",
        "Idempotency keys + state re-check before any retry; never blind-retry writes",
        "Whenever side effects cannot be verified",
        "Retries of that write until verified",
    ),
    EmergencySpec(
        "ui_shifted_or_popup", "App UI moved, updated, or a modal stole focus",
        "Screenshot/element evidence no longer matches the expected target",
        "Re-ground visually before acting; read-only reconfirmation; undo journal where available",
        "Before any destructive click on a shifted UI",
        "Acting on stale coordinates",
    ),
    EmergencySpec(
        "stale_memory_contradiction", "Saved memory contradicts current evidence",
        "Recalled facts conflict with fresh tool/screen evidence",
        "Fresh evidence wins for this task; flag the stale record for review (no silent rewrite)",
        "When the contradiction changes an action",
        "Trusting the stale record",
    ),
    EmergencySpec(
        "clock_timezone_ambiguity", "Dates/times ambiguous across timezones",
        "Instructions or memory lack timezone/expiry information",
        "State the assumed timezone explicitly (UTC storage, local display); ask when it matters",
        "For scheduled/deadline actions",
        "Scheduling writes until the timezone is pinned",
    ),
)


def emergency_by_id(emergency_id: str) -> EmergencySpec | None:
    for spec in CATALOGUE:
        if spec.emergency_id == emergency_id:
            return spec
    return None


class DecisionKind(str, Enum):
    CONTINUE = "continue"
    COMPACT_CONTEXT = "compact_context"
    SPLIT_TASK = "split_task"
    SWITCH_MODEL_AT_TASK_END = "switch_model_at_task_end"
    RESTART_MODEL = "restart_model"
    PAUSE_AND_ASK_USER = "pause_and_ask_user"
    SAFE_STOP = "safe_stop"


@dataclass(frozen=True)
class Decision:
    kind: DecisionKind
    reasons: tuple[str, ...]
    emergency_ids: tuple[str, ...] = ()


@dataclass
class HealthSignals:
    """What a supervisor loop can observe without asking the model anything."""

    user_interrupted: bool = False
    repeated_actions: int = 0
    consecutive_failures: int = 0
    protected_overflow: bool = False
    context_known: bool = True
    context_ratio: float = 0.0  # estimated prompt tokens / usable budget
    side_effect_unknown: bool = False
    permission_denied: bool = False
    modality_ok: bool = True
    model_alive: bool = True
    model_responsive: bool = True
    free_disk_gb: float = 99.0
    free_ram_gb: float = 99.0


def _finite_measurements(signals: HealthSignals) -> tuple[float, float, float]:
    """(context_ratio, free_disk_gb, free_ram_gb) with NaN treated as worst-case.

    A NaN measurement is a broken sensor, not a nominal one: it must never
    read as "all clear" through false comparisons. Known-context NaN ratio
    counts as full (split); unknown-context NaN keeps its own ladder rung
    (pause and probe); NaN disk/RAM counts as empty."""
    context_ratio = signals.context_ratio
    if isinstance(context_ratio, float) and math.isnan(context_ratio):
        context_ratio = 1.0 if signals.context_known else 0.0
    free_disk_gb = signals.free_disk_gb
    if isinstance(free_disk_gb, float) and math.isnan(free_disk_gb):
        free_disk_gb = 0.0
    free_ram_gb = signals.free_ram_gb
    if isinstance(free_ram_gb, float) and math.isnan(free_ram_gb):
        free_ram_gb = 0.0
    return context_ratio, free_disk_gb, free_ram_gb


def evaluate(signals: HealthSignals, *, loop_threshold: int = 3, failure_limit: int = 3) -> Decision:
    """Deterministic decision ladder. Precedence is part of the contract and pinned by tests:

    user interrupt > action loop > circuit-breaker failures > protected
    overflow / full context > unknown context > near-full context >
    unknown side effects > permission/modality > dead model > retry budget >
    disk/RAM pressure > continue.
    """
    context_ratio, free_disk_gb, free_ram_gb = _finite_measurements(signals)
    if signals.user_interrupted:
        return Decision(DecisionKind.SAFE_STOP,
                        ("user interrupted; stop safely and keep state for resume",),
                        ("user_interrupt_or_change_of_mind",))
    if signals.repeated_actions >= loop_threshold:
        return Decision(DecisionKind.PAUSE_AND_ASK_USER,
                        (f"same action repeated {signals.repeated_actions}x without progress; loop broken",),
                        ("action_loop_repetition",))
    if signals.consecutive_failures >= failure_limit:
        return Decision(DecisionKind.SAFE_STOP,
                        (f"{signals.consecutive_failures} consecutive failures; circuit breaker open",),
                        ("model_crash_loop",))
    if signals.protected_overflow or context_ratio >= 1.0:
        return Decision(DecisionKind.SPLIT_TASK,
                        ("protected instructions do not fit this context; split the task or use a larger-context model at the next boundary",),
                        ("ctx_protected_overflow", "ctx_silent_server_truncation"))
    if not signals.context_known:
        return Decision(DecisionKind.PAUSE_AND_ASK_USER,
                        ("model context length unknown; probe it before substantial sends",),
                        ("ctx_unknown_model_limit",))
    if context_ratio >= 0.8:
        return Decision(DecisionKind.COMPACT_CONTEXT,
                        ("context at or above 80% of usable budget; summarise older turns",),
                        ("ctx_silent_server_truncation",))
    if signals.side_effect_unknown:
        return Decision(DecisionKind.PAUSE_AND_ASK_USER,
                        ("a previous write may have half-run; verify state before any retry",),
                        ("partial_completion_unknown_side_effects",))
    if signals.permission_denied:
        return Decision(DecisionKind.PAUSE_AND_ASK_USER,
                        ("a required permission is denied; only the user can grant it",),
                        ("permission_denied",))
    if not signals.modality_ok:
        return Decision(DecisionKind.PAUSE_AND_ASK_USER,
                        ("selected model cannot handle this input modality",),
                        ("model_wrong_modality",))
    if not signals.model_alive or not signals.model_responsive:
        return Decision(DecisionKind.RESTART_MODEL,
                        ("model/server is not answering; restart within the failure budget",),
                        ("model_crash_loop",))
    if signals.consecutive_failures >= 2:
        return Decision(DecisionKind.RESTART_MODEL,
                        ("repeated failures but one restart remains in budget",),
                        ("model_crash_loop",))
    if free_disk_gb < 1.0:
        return Decision(DecisionKind.PAUSE_AND_ASK_USER,
                        ("disk nearly full; stop write-producing work",),
                        ("disk_full",))
    if free_ram_gb < 0.5:
        return Decision(DecisionKind.PAUSE_AND_ASK_USER,
                        ("RAM pressure critical; do not load more models",),
                        ("ram_pressure", "memory_contention_two_models"))
    return Decision(DecisionKind.CONTINUE, ("all signals nominal",))


class CircuitBreaker:
    """Consecutive-failure breaker: opens after ``limit`` failures in a row; success resets."""

    def __init__(self, limit: int = 3) -> None:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self.limit = limit
        self.consecutive_failures = 0

    @property
    def tripped(self) -> bool:
        return self.consecutive_failures >= self.limit

    def allow_attempt(self) -> bool:
        return not self.tripped

    def record_failure(self) -> bool:
        self.consecutive_failures += 1
        return self.tripped

    def record_success(self) -> None:
        self.consecutive_failures = 0

    def reset(self) -> None:
        self.consecutive_failures = 0
