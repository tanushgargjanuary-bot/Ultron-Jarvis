"""Retry-shape compiler: error class in, deterministic retry policy out.

Retries are where assistants quietly burn money, hammer rate limits, and
loop forever on errors that cannot heal (wrong credentials, invalid
request). The fix is to compile the retry decision from the *class* of
failure, once, deterministically — the same shape every caller gets:

- Transient classes (timeout, network, server error) retry with bounded
  exponential backoff and jitter.
- ``rate_limit``/``quota`` retry fewer times with a longer base delay: the
  caller's job is to honour Retry-After; this shape only bounds the damage.
- ``auth`` and ``invalid_request`` never retry the identical request
  (``fix_first``): the request itself must change.
- ``permanent`` never retries (``give_up``).
- Unknown classes get one conservative bounded retry, never an unbounded
  one — and the shape says so in its reason.

Every shape carries a human-readable ``reason`` (its receipt): a caller can
show the user *why* it retried or refused. Exhaustion is explicit too —
compiling a shape for an attempt beyond the budget returns ``give_up``
with the exhaustion stated, so loop prevention lives in one tested place.

``order_cheap_first`` is the companion ordering for candidate providers /
paths: free and local candidates before metered ones, measured latency as
tie-break, name as final deterministic tie-break. Pure functions,
standard-library only, no clocks, no randomness (jitter is a flag the
caller's sleeper applies, keeping this module deterministic).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

__all__ = [
    "RetryShape",
    "compile_retry_shape",
    "should_retry",
    "order_cheap_first",
]


@dataclass(frozen=True)
class RetryShape:
    action: str  # retry | fix_first | give_up
    max_attempts: int  # total tries including the first, when action == retry
    base_delay_s: float
    backoff: float
    jitter: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"action": self.action, "max_attempts": self.max_attempts,
                "base_delay_s": self.base_delay_s, "backoff": self.backoff,
                "jitter": self.jitter, "reason": self.reason}


# error class -> (max_attempts, base_delay_s, backoff, jitter, reason)
_TRANSIENT = {
    "timeout": (3, 0.5, 2.0, True,
                "timeout is usually transient; bounded backoff with jitter"),
    "network": (3, 1.0, 2.0, True,
                "network failure is usually transient; bounded backoff with jitter"),
    "server_error": (3, 1.0, 2.0, True,
                     "5xx from the provider side; bounded backoff with jitter"),
    "rate_limit": (2, 2.0, 2.0, True,
                   "rate limited; fewer attempts, longer base delay — honour Retry-After"),
    "quota": (2, 2.0, 2.0, True,
              "quota nearly exhausted; fewer attempts, longer base delay"),
}
_NEVER_RETRY = {
    "auth": ("fix_first",
             "credentials or scope are wrong; retrying the identical request cannot succeed"),
    "invalid_request": ("fix_first",
                        "the request itself is invalid; fix the request, do not resend it"),
    "permanent": ("give_up", "classified permanent; retrying cannot change the outcome"),
    "not_found": ("give_up", "resource does not exist; retrying cannot create it"),
}
_UNKNOWN_SHAPE = (2, 0.5, 2.0, True,
                  "unknown error class; one conservative bounded retry, then stop")


# Caller-facing aliases normalised before lookup, so passing a raw HTTP
# status ("404", "http_503") classifies like the named kind instead of
# falling into the conservative unknown bucket and retrying pointlessly.
_ERROR_ALIASES: dict[str, str] = {
    "401": "auth", "403": "auth", "unauthorized": "auth", "forbidden": "auth",
    "404": "not_found",
    "400": "invalid_request", "422": "invalid_request",
    "bad_request": "invalid_request", "validation": "invalid_request",
    "429": "rate_limit",
    "500": "server_error", "502": "server_error", "503": "server_error",
    "408": "timeout", "504": "timeout", "timed_out": "timeout",
}


def compile_retry_shape(error_kind: str, *, attempt: int = 0) -> RetryShape:
    """Compile the retry policy for ``error_kind`` at 0-based ``attempt``.

    ``attempt`` counts tries already made (0 = first try is being decided).
    When the attempt budget is exhausted the returned shape is ``give_up``
    and says so — callers never need their own loop guard.
    """
    kind = str(error_kind or "").strip().lower()
    if kind.startswith("http_"):
        kind = kind[5:]
    kind = _ERROR_ALIASES.get(kind, kind)
    if kind in _NEVER_RETRY:
        action, reason = _NEVER_RETRY[kind]
        return RetryShape(action=action, max_attempts=0, base_delay_s=0.0,
                          backoff=1.0, jitter=False, reason=reason)
    max_attempts, base_delay, backoff, jitter, reason = _TRANSIENT.get(
        kind, _UNKNOWN_SHAPE)
    if attempt < 0:
        raise ValueError("attempt must be >= 0")
    if attempt >= max_attempts:
        return RetryShape(
            action="give_up", max_attempts=max_attempts, base_delay_s=base_delay,
            backoff=backoff, jitter=jitter,
            reason=f"retry budget exhausted for {kind!r} after {max_attempts} "
                   f"attempt(s); last reason: {reason}")
    return RetryShape(action="retry", max_attempts=max_attempts,
                      base_delay_s=base_delay, backoff=backoff, jitter=jitter,
                      reason=reason)


def should_retry(shape: RetryShape, attempt: int) -> bool:
    """True when ``attempt`` (0-based, tries already made) may proceed."""
    return shape.action == "retry" and attempt < shape.max_attempts


_COST_TIERS = {"free": 0, "local": 1, "metered": 2, "premium": 3}


def order_cheap_first(candidates: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Order candidates cheapest-first with deterministic tie-breaks.

    Each candidate is a mapping with ``name`` and optionally ``cost_tier``
    (free < local < metered < premium; unknown tiers sort as metered) and
    ``latency_ms`` (measured; missing sorts last within its tier). Returns
    new dicts; the input is never mutated.
    """
    def key(candidate: Mapping[str, Any]) -> tuple[int, float, str]:
        tier = _COST_TIERS.get(str(candidate.get("cost_tier", "metered")).lower(), 2)
        latency = candidate.get("latency_ms")
        latency_value = float(latency) if isinstance(latency, (int, float)) else float("inf")
        return (tier, latency_value, str(candidate.get("name", "")))

    return [dict(candidate) for candidate in sorted(candidates, key=key)]
