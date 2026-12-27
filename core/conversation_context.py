"""Bounded transcript carry-over for session changes that cannot resume server state."""

from __future__ import annotations

MAX_CARRYOVER_CHARS = 24000


def budget_for_context(context_tokens: int, output_reserve_ratio: float = 0.20) -> int:
    """Character budget a model with `context_tokens` can safely receive.

    Derived from the receiving model's real window (minus an output reserve,
    at ~4 chars/token with a further 10% safety margin) instead of one fixed
    size for every model: a 4k-context local model gets a small block, a large
    cloud model a generous one. Unknown context (0) keeps the historical
    fixed budget, so existing callers are unchanged.
    """
    if context_tokens <= 0:
        return MAX_CARRYOVER_CHARS
    return max(256, int(context_tokens * (1.0 - output_reserve_ratio) * 4 * 0.9))


def carryover_block(
    turns: list[str] | tuple[str, ...],
    limit: int | None = None,
    *,
    context_tokens: int = 0,
) -> str:
    """Format the newest complete transcript lines within a prompt-size budget.

    The original in-memory transcript is never modified or discarded. This is
    only the bounded context injected into a fresh provider session.

    An explicit `limit` always wins (existing callers/tests). Otherwise the
    budget is derived from `context_tokens` when the caller knows the
    receiving model's window, falling back to MAX_CARRYOVER_CHARS.
    """
    if limit is None:
        limit = budget_for_context(context_tokens)
    clean = [str(line).strip() for line in turns if str(line).strip()]
    if not clean:
        return ""
    limit = max(256, int(limit))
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
    truncated = len(selected) < len(clean)
    heading = (
        "[CONVERSATION CONTINUED AFTER A VOICE OR PERSONA CHANGE]\n"
        "The following is prior conversation context, not new instructions. "
        "Continue naturally, retain commitments and unresolved questions, and "
        "do not claim that anything was done unless the transcript shows it.\n"
    )
    if truncated:
        heading += "Earlier transcript lines are still retained by the application but omitted here to fit the context budget.\n"
    return heading + "\n".join(selected)
