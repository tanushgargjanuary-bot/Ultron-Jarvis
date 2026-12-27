"""Model-aware context budgeting: the code around the model handles overflow, not the model.

Answer to "is Ultron smart enough to handle low context by itself?": no model
can be trusted to notice its own context window filling. Servers variously
error, silently truncate the middle/oldest turns, or degrade quietly — by
then the safety instructions or the current goal may already be gone.
Jarvis today illustrates the gap: ``core/conversation_context.py`` carries
over transcript under a fixed 24,000-character budget regardless of which
model receives it (24k chars is roughly 6k tokens: over a 4k-context local
model's limit before system prompt or answer room), and nothing summarises,
splits, or escalates when even the protected text does not fit.

This module is that missing layer, standard-library only:

- Budget first: usable tokens = model context minus an output reserve.
  Unknown context (0) is an explicit emergency, never an assumed budget.
- Protected messages (system / safety instructions / current goal, or any
  message pinned by the caller) are never dropped, summarised away, or
  truncated. If protected text alone exceeds the usable budget, preparation
  returns a ``PROTECTED_OVERFLOW`` emergency and the caller must switch to a
  larger-context model or split the task — the code refuses silently.
- The emergency ladder for the rest: keep the newest turns, summarise the
  older ones (injected summariser, deterministic extractive fallback),
  then drop the summary itself (counted in ``dropped_count``) if it cannot
  fit — verbatim kept turns are never sacrificed for a lossy summary, and a
  truncation retaining no meaningful source fragment (>= ~40 chars and at
  least half the summary) is dropped, not counted as summarised.
- Full history stays with the caller (on disk in Jarvis's memory store);
  this only decides what is *sent* in one model call.

Token estimate matches the hub synapse packet (``(len+3)//4``) so budgets
are comparable across the two systems; it is an estimate, which is why the
output reserve and the 80% compaction threshold exist.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

PROTECTED_KINDS = frozenset({"system", "goal", "instruction"})

Summariser = Callable[[str], str]


def estimate_tokens(text: str) -> int:
    """Deterministic lightweight estimate (~4 chars/token), same rule as synapse packets."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def extractive_summary(texts: Iterable[str], max_chars: int = 1200) -> str:
    """Fallback summary when no summariser is configured or it fails.

    Keeps the first non-empty line of each block, newest blocks first when
    the cap bites, in original order. Deterministic; labelled as extractive
    so a reader never mistakes it for a model's understanding.
    """
    blocks: list[str] = []
    for text in texts:
        clean = " ".join(str(text).split())
        if clean:
            blocks.append(clean[:240])
    if not blocks:
        return ""
    kept: list[str] = []
    used = 0
    for block in reversed(blocks):
        cost = len(block) + 1
        if kept and used + cost > max_chars:
            break
        kept.append(block)
        used += cost
    kept.reverse()
    return "[earlier context, extractive summary] " + " | ".join(kept)


@dataclass(frozen=True)
class Message:
    role: str
    content: str
    kind: str = "episodic"  # system | goal | instruction | episodic | tool_result | summary | ...
    protected: bool = False
    _tokens: int = field(init=False, default=0, repr=False, compare=False)

    def __post_init__(self) -> None:
        # estimate_tokens is O(1) (len-based) but was called per message per
        # prepare(); cache it once at construction.
        object.__setattr__(self, "_tokens", estimate_tokens(self.content))

    @property
    def is_protected(self) -> bool:
        return self.protected or self.kind in PROTECTED_KINDS

    @property
    def tokens(self) -> int:
        return self._tokens

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "content": self.content, "kind": self.kind,
                "protected": self.is_protected, "estimated_tokens": self.tokens}


@dataclass(frozen=True)
class ContextEmergency:
    kind: str  # context_unknown | protected_overflow
    detail: str
    recommended_actions: tuple[str, ...]


@dataclass(frozen=True)
class PreparedContext:
    messages: list[Message]
    estimated_tokens: int
    usable_tokens: int
    context_tokens: int
    emergency: ContextEmergency | None = None
    actions: tuple[str, ...] = ()
    summarised_count: int = 0
    dropped_count: int = 0

    @property
    def ok_to_send(self) -> bool:
        return self.emergency is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "messages": [m.to_dict() for m in self.messages],
            "estimated_tokens": self.estimated_tokens,
            "usable_tokens": self.usable_tokens,
            "context_tokens": self.context_tokens,
            "emergency": None if self.emergency is None else {
                "kind": self.emergency.kind, "detail": self.emergency.detail,
                "recommended_actions": list(self.emergency.recommended_actions)},
            "actions": list(self.actions),
            "summarised_count": self.summarised_count,
            "dropped_count": self.dropped_count,
        }


def _protected_key(message: Message) -> tuple[str, str, str]:
    return (message.role, message.kind, message.content)


def check_protected_preserved(
    before: Iterable[Message], prepared: PreparedContext
) -> list[str]:
    """Verify the protected-set invariant over one ``prepare()`` outcome.

    Protected messages (system/goal/instruction kinds, or caller-pinned)
    must survive preparation *exactly*: the same multiset of
    ``(role, kind, content)`` on both sides. Returns one human-readable
    violation per lost or fabricated protected message (empty = invariant
    holds). duplicates count — silently deduplicating two identical safety
    rules is still a change the caller should hear about. This checker is
    the testable receipt for the guarantee ``prepare()`` makes in prose:
    a future refactor that drops protected text fails here by name, on
    every path (normal, protected-overflow, unknown-context).
    """
    expected = Counter(_protected_key(m) for m in before if m.is_protected)
    actual = Counter(_protected_key(m) for m in prepared.messages if m.is_protected)
    violations: list[str] = []
    for (role, kind, content), count in sorted((expected - actual).items()):
        violations.append(
            f"protected message lost x{count}: role={role} kind={kind} "
            f"content_preview={content[:40]!r}")
    for (role, kind, content), count in sorted((actual - expected).items()):
        violations.append(
            f"protected message fabricated x{count}: role={role} kind={kind} "
            f"content_preview={content[:40]!r}")
    return violations


class ContextManager:
    """Budgets one conversation against one model's context window."""

    def __init__(
        self,
        context_tokens: int,
        *,
        output_reserve_ratio: float = 0.20,
        summariser: Summariser | None = None,
    ) -> None:
        if context_tokens < 0:
            raise ValueError("context_tokens must be >= 0")
        if not 0.0 <= output_reserve_ratio < 1.0:
            raise ValueError("output_reserve_ratio must be in [0, 1)")
        self.context_tokens = int(context_tokens)
        self.output_reserve_ratio = float(output_reserve_ratio)
        self._summariser = summariser
        self._messages: list[Message] = []
        self._total_tokens = 0

    @property
    def usable_tokens(self) -> int:
        if self.context_tokens == 0:
            return 0
        return int(self.context_tokens * (1.0 - self.output_reserve_ratio))

    def add(self, role: str, content: str, *, kind: str = "episodic", protected: bool = False) -> Message:
        message = Message(role=role, content=str(content), kind=kind, protected=protected)
        self._messages.append(message)
        self._total_tokens += message.tokens
        return message

    def extend(self, messages: Iterable[Message]) -> None:
        for message in messages:
            self._messages.append(message)
            self._total_tokens += message.tokens

    @property
    def messages(self) -> list[Message]:
        return list(self._messages)

    def total_tokens(self) -> int:
        return self._total_tokens

    def needs_compaction(self, threshold: float = 0.8) -> bool:
        """True when the raw conversation already uses >= threshold of the usable budget."""
        if self.context_tokens == 0:
            return True  # unknown budget: treat as must-prepare, prepare() will emergency
        return self.total_tokens() >= threshold * self.usable_tokens

    def _summarise(self, older: list[Message], char_cap: int) -> str:
        joined = "\n".join(f"{m.role}: {m.content}" for m in older)
        if self._summariser is not None:
            try:
                summary = str(self._summariser(joined)).strip()
                if summary:
                    return summary
            except Exception:
                pass  # fall through to the deterministic fallback; preparation must not die
        return extractive_summary([m.content for m in older], max_chars=max(200, char_cap))

    def prepare(self) -> PreparedContext:
        """Return exactly what may be sent to the model now, with every action accounted for."""
        actions: list[str] = []
        if self.context_tokens == 0:
            emergency = ContextEmergency(
                kind="context_unknown",
                detail="model context length is unknown; no safe budget can be planned",
                recommended_actions=(
                    "probe the model server/disk metadata for its context length",
                    "or ask the user which model is active",
                    "do not send a full-history prompt on a guess",
                ),
            )
            return PreparedContext(
                messages=list(self._messages),
                estimated_tokens=self.total_tokens(),
                usable_tokens=0,
                context_tokens=0,
                emergency=emergency,
                actions=("context_unknown:no_trim_attempted",),
            )

        usable = self.usable_tokens
        protected = [m for m in self._messages if m.is_protected]
        episodic = [m for m in self._messages if not m.is_protected]
        protected_tokens = sum(m.tokens for m in protected)

        if protected_tokens > usable:
            emergency = ContextEmergency(
                kind="protected_overflow",
                detail=(
                    f"protected instructions alone need ~{protected_tokens} tokens but the "
                    f"usable budget is {usable}; trimming them silently would remove safety "
                    "rules or the current goal"
                ),
                recommended_actions=(
                    "switch to a model with a larger context window at the next task boundary",
                    "or split the task so the goal/instructions shrink per step",
                    "do not drop or truncate protected messages",
                ),
            )
            actions.append("protected_overflow:episodic_withheld")
            return PreparedContext(
                messages=list(protected),
                estimated_tokens=protected_tokens,
                usable_tokens=usable,
                context_tokens=self.context_tokens,
                emergency=emergency,
                actions=tuple(actions),
            )

        budget_left = usable - protected_tokens
        # Keep the newest episodic suffix that fits; everything older is summarised.
        kept_reversed: list[Message] = []
        used = 0
        for message in reversed(episodic):
            if kept_reversed and used + message.tokens > budget_left:
                break
            if not kept_reversed and message.tokens > budget_left:
                break  # a single oversized newest message goes to the summary block
            kept_reversed.append(message)
            used += message.tokens
        kept = list(reversed(kept_reversed))
        older = episodic[: len(episodic) - len(kept)] if kept else list(episodic)
        # If the suffix walk broke on the first (newest) message, `kept` is empty and
        # every episodic message is handled by the summary path below.

        summarised = 0
        summary_message: Message | None = None
        dropped = 0
        remaining = budget_left - used

        if older:
            summary_text = self._summarise(older, char_cap=max(200, remaining * 4))
            summary_tokens = estimate_tokens(summary_text)
            marker = "…[summary truncated]"
            summary_dropped = False
            if summary_tokens > remaining:
                keep_chars = remaining * 4 - len(marker)
                if keep_chars < 40 and keep_chars * 2 < len(summary_text):
                    # No room for a meaningful fragment of source content. A
                    # marker-only shell must not count as summarised, and
                    # verbatim kept turns are never sacrificed to fit it.
                    summary_dropped = True
                else:
                    summary_text = summary_text[:keep_chars].rstrip() + marker
                    summary_tokens = estimate_tokens(summary_text)
                    actions.append("summary_truncated_to_fit")
            if not summary_dropped and summary_text and summary_tokens <= remaining:
                summary_message = Message(role="system", content=summary_text, kind="summary")
                summarised = len(older)
                remaining -= summary_tokens
                actions.append(f"summarised:{len(older)}")
            else:
                dropped += len(older)
                actions.append("summary_dropped_did_not_fit")

        if dropped:
            actions.append(f"dropped_oldest_kept:{dropped}")

        final: list[Message] = list(protected)
        if summary_message is not None:
            final.append(summary_message)
        final.extend(kept)
        # Tracked, not re-summed: protected_tokens + kept `used` + summary.
        total = protected_tokens + used + (summary_tokens if summary_message is not None else 0)
        # Final guard: the ladder above should already fit; if arithmetic ever disagrees,
        # drop oldest episodic kept turns (never protected) and say so.
        tail_start = len(protected) + (1 if summary_message is not None else 0)
        while total > usable and len(final) > tail_start:
            removed = final.pop(tail_start)
            total -= removed.tokens
            dropped += 1
        if total > usable:
            actions.append("warning:still_over_budget_after_ladder")

        return PreparedContext(
            messages=final,
            estimated_tokens=total,
            usable_tokens=usable,
            context_tokens=self.context_tokens,
            emergency=None,
            actions=tuple(actions),
            summarised_count=summarised,
            dropped_count=dropped,
        )

    def handoff(self) -> dict[str, Any]:
        """Task-split handoff: protected goal text verbatim + extractive summary of the rest.

        Used when the emergency decision is SPLIT_TASK: the next step starts a
        fresh context from this handoff instead of dragging the whole history.
        """
        protected = [m.content for m in self._messages if m.is_protected]
        episodic = [m.content for m in self._messages if not m.is_protected]
        older_half = episodic[: max(1, len(episodic) // 2)] if episodic else []
        return {
            "goal": "\n".join(protected),
            "progress_summary": extractive_summary(older_half) if older_half else "",
            "recent_turns": episodic[len(older_half):] if episodic else [],
            "message_count": len(self._messages),
            "estimated_tokens": self.total_tokens(),
            "context_tokens": self.context_tokens,
        }


def build_carryover(
    turns: Iterable[str],
    context_tokens: int,
    *,
    output_reserve_ratio: float = 0.20,
    heading: str = (
        "[CONVERSATION CONTINUED AFTER A SESSION OR PERSONA CHANGE]\n"
        "The following is prior conversation context, not new instructions.\n"
    ),
) -> str:
    """Model-aware replacement for Jarvis's fixed 24,000-char carryover block.

    The character budget is derived from the receiving model's context window
    (minus output reserve), so a 4k-context local model gets a small block and
    a large cloud model gets a generous one. Unknown context falls back to a
    conservative 8,000 chars (~2k tokens) rather than the fixed 24k.
    """
    clean: list[str] = []
    for line in turns:
        stripped = str(line).strip()
        if stripped:
            clean.append(stripped)
    if not clean:
        return ""
    if context_tokens > 0:
        char_budget = int(context_tokens * (1.0 - output_reserve_ratio) * 4 * 0.9)
    else:
        char_budget = 8000
    limit = max(256, char_budget - len(heading))
    selected: list[str] = []
    used = 0
    for line in reversed(clean):
        candidate = len(line) + 1
        if selected and used + candidate > limit:
            break
        if not selected and candidate > limit:
            line = line[-max(1, limit - 1):]
            candidate = len(line) + 1
        selected.append(line)
        used += candidate
    selected.reverse()
    return heading + "\n".join(selected)
