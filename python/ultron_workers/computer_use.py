"""Skydive-inspired computer use for Ultron, personal-Jarvis edition.

One deliberate slice, following `docs/RUST_PORT_PLAN.md`'s rules and the
safety posture of `docs/COMPUTER_USE.md`:

- The *model proposes* exactly one small JSON action per screenshot.
  Nothing it says touches the operating system directly; this module
  validates, gates, and only then executes.
- **Read-only by default.** The gate blocks every mutating action until a
  human switches the session to `supervised` mode, and even then blocks
  sensitive categories (delete/send/pay/auth/system) unless an approver
  explicitly approves that one action. No approver means block: fail closed.
- **The human always wins.** An interrupt event is checked before every
  capture and every execution, and the PyAutoGUI executor polls it between
  chunks of a long `type` and slices of a long `wait`, so takeover takes
  effect mid-action instead of after it. `FAILSAFE` also stays on, so
  shoving the mouse into a screen corner aborts it.
- **Nothing visual is retained.** Screenshots live only in memory for one
  propose call. Audit records carry a SHA-256 of the frame and of any
  typed text — never the image, never the raw text.
- **Screen content is untrusted.** Text seen on screen can contain
  instructions planted by web pages or documents. A category like `"send"`
  is only the model's own claim; the gate treats it as a hint to *add*
  friction, never as proof of safety. The supervised approver is the
  control, which is why read-only remains the default for a personal Jarvis.

The platform executors are constructed explicitly by the caller and import
`pyautogui` lazily. Nothing in this module captures the screen, opens a
network connection, or moves the mouse merely by being imported.
"""

from __future__ import annotations

import hashlib
import io
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol


class ComputerUseError(ValueError):
    """The model proposed something this module refuses to act on."""


class ExecutionInterrupted(RuntimeError):
    """The executor stopped mid-action because the human took over."""


ACTION_KINDS = {"click", "move", "type", "key", "scroll", "wait", "done"}
MUTATING_KINDS = {"click", "type", "key", "scroll"}
CATEGORIES = {"general", "delete", "send", "pay", "auth", "system"}
SENSITIVE_CATEGORIES = {"delete", "send", "pay", "auth", "system"}
_ALLOWED_KEYS = {"type", "x", "y", "text", "keys", "dx", "dy", "duration_ms", "category", "reason"}


@dataclass(frozen=True, slots=True)
class ScreenFrame:
    image_bytes: bytes
    width: int
    height: int
    captured_at_ns: int


@dataclass(frozen=True, slots=True)
class Action:
    kind: str
    x: Optional[int] = None
    y: Optional[int] = None
    text: Optional[str] = None
    keys: tuple[str, ...] = ()
    dx: int = 0
    dy: int = 0
    duration_ms: int = 500
    category: str = "general"
    reason: str = ""


@dataclass(frozen=True, slots=True)
class GateDecision:
    verdict: str  # "allow" | "review" | "block"
    reason: str


@dataclass(frozen=True, slots=True)
class SessionResult:
    outcome: str
    steps: int
    history: tuple[dict[str, Any], ...]
    audit: tuple[dict[str, Any], ...]


class ScreenProvider(Protocol):
    def capture(self) -> ScreenFrame: ...


class ModelProvider(Protocol):
    def propose(self, frame: ScreenFrame, goal: str,
                history: tuple[dict[str, Any], ...]) -> Mapping[str, Any]: ...


class Executor(Protocol):
    def execute(self, action: Action, width: int, height: int) -> None: ...


def _require_int(doc: Mapping[str, Any], name: str, *, minimum: int, maximum: int) -> int:
    value = doc.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ComputerUseError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise ComputerUseError(f"{name} must be between {minimum} and {maximum}")
    return value


def parse_action(raw: Any) -> Action:
    """Validate one model-proposed action. Raises `ComputerUseError`."""
    if not isinstance(raw, Mapping):
        raise ComputerUseError("action must be a JSON object")
    unknown = set(raw) - _ALLOWED_KEYS
    if unknown:
        raise ComputerUseError(f"unknown action fields: {', '.join(sorted(unknown))}")
    kind = raw.get("type")
    if not isinstance(kind, str) or kind not in ACTION_KINDS:
        raise ComputerUseError(f"unknown action type: {kind!r}")
    category = raw.get("category", "general")
    if not isinstance(category, str) or category not in CATEGORIES:
        raise ComputerUseError(f"unknown action category: {category!r}")
    reason = raw.get("reason", "")
    if not isinstance(reason, str) or len(reason) > 500:
        raise ComputerUseError("reason must be a short string")

    if kind in {"click", "move"}:
        return Action(kind=kind, category=category, reason=reason,
                      x=_require_int(raw, "x", minimum=0, maximum=1000),
                      y=_require_int(raw, "y", minimum=0, maximum=1000))
    if kind == "type":
        text = raw.get("text")
        if not isinstance(text, str) or not text or len(text) > 2000:
            raise ComputerUseError("type action needs text of 1..2000 characters")
        return Action(kind=kind, category=category, reason=reason, text=text)
    if kind == "key":
        keys = raw.get("keys")
        if not isinstance(keys, list) or not 1 <= len(keys) <= 4:
            raise ComputerUseError("key action needs a list of 1..4 keys")
        cleaned = []
        for key in keys:
            if not isinstance(key, str) or not key.strip() or len(key.strip()) > 32:
                raise ComputerUseError("each key must be a short non-empty string")
            cleaned.append(key.strip())
        return Action(kind=kind, category=category, reason=reason, keys=tuple(cleaned))
    if kind == "scroll":
        dx = raw.get("dx", 0)
        dy = raw.get("dy", 0)
        for name, value in (("dx", dx), ("dy", dy)):
            if isinstance(value, bool) or not isinstance(value, int) or not -1000 <= value <= 1000:
                raise ComputerUseError(f"{name} must be an integer in -1000..1000")
        if dx == 0 and dy == 0:
            raise ComputerUseError("scroll needs a non-zero dx or dy")
        return Action(kind=kind, category=category, reason=reason, dx=dx, dy=dy)
    if kind == "wait":
        duration = raw.get("duration_ms", 500)
        if isinstance(duration, bool) or not isinstance(duration, int) or not 0 <= duration <= 5000:
            raise ComputerUseError("duration_ms must be an integer in 0..5000")
        return Action(kind=kind, category=category, reason=reason, duration_ms=duration)
    return Action(kind=kind, category=category, reason=reason)


def to_pixels(action: Action, width: int, height: int) -> tuple[int, int]:
    """Map normalized 0..1000 coordinates onto a concrete frame size."""
    if action.x is None or action.y is None:
        raise ComputerUseError("coordinate action has no coordinates")
    if width <= 0 or height <= 0:
        raise ComputerUseError("frame size must be positive")
    x = round(action.x * (width - 1) / 1000)
    y = round(action.y * (height - 1) / 1000)
    return x, y


class PolicyGate:
    """Fail-closed permission gate between proposal and execution.

    `read_only` (the default) allows only non-mutating actions. `supervised`
    allows ordinary mutations but routes sensitive ones to `approver`;
    with no approver configured, sensitive actions are blocked.
    """

    def __init__(self, mode: str = "read_only",
                 approver: Optional[Callable[[Action, str], bool]] = None) -> None:
        if mode not in {"read_only", "supervised"}:
            raise ComputerUseError(f"unknown gate mode: {mode!r}")
        self.mode = mode
        self.approver = approver

    def decide(self, action: Action) -> GateDecision:
        if not isinstance(action.kind, str) or action.kind not in ACTION_KINDS:
            return GateDecision("block", "unknown_action_kind")
        if action.kind not in MUTATING_KINDS:
            return GateDecision("allow", f"non_mutating_{action.kind}")
        if self.mode == "read_only":
            return GateDecision("block", "read_only_mode")
        lowered_keys = {key.strip().casefold() for key in action.keys if isinstance(key, str)}
        sensitive = (
            not isinstance(action.category, str)
            or action.category in SENSITIVE_CATEGORIES
            or bool(lowered_keys & {"delete", "backspace"})
            or len(lowered_keys) != len(action.keys))
        if sensitive:
            return GateDecision("review", "sensitive_action_requires_approval")
        return GateDecision("allow", "supervised_allowed")


def _hash_text(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _audit_record(step: int, frame: Optional[ScreenFrame], action: Optional[Action],
                  decision: GateDecision, outcome: str,
                  frame_sha256: Optional[str] = None) -> dict[str, Any]:
    record: dict[str, Any] = {"step": step, "outcome": outcome,
                              "decision": decision.verdict, "reason": decision.reason}
    if frame is not None:
        record["frame_sha256"] = (
            frame_sha256 if frame_sha256 is not None
            else hashlib.sha256(frame.image_bytes).hexdigest())
        record["frame_width"] = frame.width
        record["frame_height"] = frame.height
    if action is not None:
        record["action"] = {
            "kind": action.kind, "x": action.x, "y": action.y,
            "category": action.category, "keys": list(action.keys),
            "dx": action.dx, "dy": action.dy,
            "text_sha256": _hash_text(action.text),
            "text_len": len(action.text) if action.text is not None else None,
        }
    return record


@dataclass
class ComputerUseSession:
    screen: ScreenProvider
    model: ModelProvider
    executor: Executor
    gate: PolicyGate = field(default_factory=lambda: PolicyGate())
    audit_sink: Optional[Callable[[dict[str, Any]], None]] = None
    interrupt: Optional[threading.Event] = None
    max_steps: int = 10

    def __post_init__(self) -> None:
        if isinstance(self.max_steps, bool) or not isinstance(self.max_steps, int) \
                or not 1 <= self.max_steps <= 50:
            raise ComputerUseError("max_steps must be an integer in 1..50")
        # Executors that can stop mid-action (the PyAutoGUI one does) get the
        # session's interrupt predicate, so a human takeover lands between
        # chunks of a long type/wait instead of after the whole action.
        setter = getattr(self.executor, "set_should_stop", None)
        if callable(setter):
            setter(self._interrupted)

    def _interrupted(self) -> bool:
        return self.interrupt is not None and self.interrupt.is_set()

    def _finish(self, outcome: str, step: int, history: list, audit: list) -> SessionResult:
        return SessionResult(outcome, step, tuple(history), tuple(audit))

    def run(self, goal: str) -> SessionResult:
        if not isinstance(goal, str) or not goal.strip():
            raise ComputerUseError("a non-empty goal is required")
        history: list[dict[str, Any]] = []
        audit: list[dict[str, Any]] = []

        clock = {"step_started_at": time.monotonic()}

        def record(step: int, frame: Optional[ScreenFrame], action: Optional[Action],
                   decision: GateDecision, outcome: str,
                   frame_sha256: Optional[str] = None) -> None:
            entry = _audit_record(step, frame, action, decision, outcome,
                                  frame_sha256=frame_sha256)
            entry["step_ms"] = max(
                0, int((time.monotonic() - clock["step_started_at"]) * 1000))
            audit.append(entry)
            if self.audit_sink is not None:
                self.audit_sink(entry)

        previous_digest: Optional[str] = None
        for step in range(1, self.max_steps + 1):
            clock["step_started_at"] = time.monotonic()
            if self._interrupted():
                record(step, None, None, GateDecision("block", "human_interrupted"), "interrupted")
                return self._finish("interrupted", step - 1, history, audit)
            try:
                frame = self.screen.capture()
                if frame.width <= 0 or frame.height <= 0 or not frame.image_bytes:
                    raise ComputerUseError("screen provider returned an empty frame")
            except Exception:  # noqa: BLE001 - a dead screen ends the session, never guesses
                record(step, None, None, GateDecision("block", "screen_unavailable"), "screen_failed")
                return self._finish("screen_failed", step - 1, history, audit)
            digest = hashlib.sha256(frame.image_bytes).hexdigest()
            frame_changed = digest != previous_digest
            previous_digest = digest
            try:
                raw_action = self.model.propose(frame, goal, tuple(history))
            except Exception:  # noqa: BLE001 - provider faults and outages end the session
                record(step, frame, None, GateDecision("block", "model_error"), "model_failed",
                       frame_sha256=digest)
                return self._finish("model_failed", step - 1, history, audit)
            try:
                action = parse_action(raw_action)
            except ComputerUseError:
                record(step, frame, None, GateDecision("block", "invalid_action"), "invalid_action",
                       frame_sha256=digest)
                return self._finish("invalid_action", step - 1, history, audit)

            decision = self.gate.decide(action)
            if decision.verdict == "review":
                if self.gate.approver is None:
                    approved, reason = False, "approval_unavailable"
                else:
                    try:
                        approved = bool(self.gate.approver(action, decision.reason))
                        reason = "approval_declined"
                    except Exception:  # a dead approver is a declined approval, never a crash
                        approved, reason = False, "approval_failed"
                if not approved:
                    decision = GateDecision("block", reason)
                    record(step, frame, action, decision, "blocked", frame_sha256=digest)
                    return self._finish("blocked", step - 1, history, audit)
                decision = GateDecision("allow", "sensitive_action_approved")
            elif decision.verdict == "block":
                record(step, frame, action, decision, "blocked", frame_sha256=digest)
                return self._finish("blocked", step - 1, history, audit)

            if self._interrupted():
                record(step, frame, action, GateDecision("block", "human_interrupted"), "interrupted",
                       frame_sha256=digest)
                return self._finish("interrupted", step - 1, history, audit)
            try:
                self.executor.execute(action, frame.width, frame.height)
            except ExecutionInterrupted:
                record(step, frame, action, GateDecision("block", "human_interrupted"),
                       "interrupted", frame_sha256=digest)
                return self._finish("interrupted", step - 1, history, audit)
            except Exception:  # noqa: BLE001 - execution faults stop the loop, no blind retries
                record(step, frame, action, GateDecision("block", "execution_failed"),
                       "execution_failed", frame_sha256=digest)
                return self._finish("execution_failed", step - 1, history, audit)

            history.append({
                "kind": action.kind, "x": action.x, "y": action.y,
                "text": action.text, "keys": list(action.keys),
                "dx": action.dx, "dy": action.dy, "decision": decision.reason,
                "frame_changed": frame_changed,
            })
            record(step, frame, action, decision, "executed", frame_sha256=digest)
            if action.kind == "done":
                return self._finish("completed", step, history, audit)
        return self._finish("step_limit", self.max_steps, history, audit)


def _load_pyautogui():
    try:
        import pyautogui
    except ImportError as exc:
        raise RuntimeError(
            "pyautogui is not installed; the real screen/executor adapters "
            "are opt-in — see docs/COMPUTER_USE.md") from exc
    pyautogui.FAILSAFE = True  # mouse to any screen corner aborts instantly
    pyautogui.PAUSE = 0.05
    return pyautogui


class PyAutoGuiScreen:
    """Real screen capture. Construct explicitly; importing this module
    never captures anything. Returns PNG bytes held only in memory."""

    def capture(self) -> ScreenFrame:
        module = _load_pyautogui()
        shot = module.screenshot()
        buffer = io.BytesIO()
        shot.save(buffer, format="PNG")
        width, height = shot.size
        return ScreenFrame(buffer.getvalue(), int(width), int(height), time.time_ns())


class PyAutoGuiExecutor:
    """Real mouse/keyboard execution via pyautogui, FAILSAFE on.

    Coordinates arrive normalized (0..1000) and are converted per frame, so
    a resolution change mid-session cannot retarget a stale pixel click.

    Long actions are chunked (`type` in 25-character writes, `wait` in
    25 ms slices) and poll `should_stop` between chunks, so a human
    takeover lands mid-action within one chunk instead of after a
    2,000-character (multi-second) type or a 5-second wait finishes.
    `ComputerUseSession` wires its interrupt predicate via
    `set_should_stop` automatically; standalone callers may pass
    `should_stop` to the constructor instead.
    """

    _TYPE_CHUNK_CHARS = 25
    _WAIT_SLICE_MS = 25

    def __init__(self, should_stop: Optional[Callable[[], bool]] = None) -> None:
        self._should_stop = should_stop

    def set_should_stop(self, should_stop: Optional[Callable[[], bool]]) -> None:
        self._should_stop = should_stop

    def _stop_requested(self) -> bool:
        return self._should_stop is not None and bool(self._should_stop())

    def execute(self, action: Action, width: int, height: int) -> None:
        module = _load_pyautogui()
        if action.kind == "click":
            x, y = to_pixels(action, width, height)
            module.click(x, y)
        elif action.kind == "move":
            x, y = to_pixels(action, width, height)
            module.moveTo(x, y)
        elif action.kind == "type":
            text = action.text or ""
            for start in range(0, len(text), self._TYPE_CHUNK_CHARS):
                if self._stop_requested():
                    raise ExecutionInterrupted("type action interrupted")
                module.write(text[start:start + self._TYPE_CHUNK_CHARS], interval=0.02)
        elif action.kind == "key":
            if len(action.keys) == 1:
                module.press(action.keys[0])
            else:
                module.hotkey(*action.keys)
        elif action.kind == "scroll":
            if action.dy:
                module.scroll(action.dy)
            if action.dx:
                module.hscroll(action.dx)
        elif action.kind == "wait":
            remaining_ms = action.duration_ms
            while remaining_ms > 0:
                if self._stop_requested():
                    raise ExecutionInterrupted("wait interrupted")
                slice_ms = min(remaining_ms, self._WAIT_SLICE_MS)
                time.sleep(slice_ms / 1000)
                remaining_ms -= slice_ms
        elif action.kind == "done":
            return
        else:  # pragma: no cover - parse_action already rejects other kinds
            raise ComputerUseError(f"cannot execute kind: {action.kind!r}")
