"""Measured route quality: cost and latency per *verified* success.

Issue #167's first slice. The routing table (core/routing.py) chooses by
configuration order and quota state; nothing yet ranks routes by what a
correctly completed task actually cost. This module is the measurement
core that ranking will consume:

* callers record one RouteOutcome per attempt — completed (finished
  without error) is NOT verified (an independent postcondition passed);
* summarise() aggregates per (purpose, provider, model): attempts,
  verified count, Wilson lower bound on the verified rate, mean
  latency, total cost, and cost/latency per verified success;
* rank() orders only routes with enough verified samples
  (min_verified) — a route with zero evidence never outranks a measured
  one, and under-sampled routes are reported separately, never hidden.

Cost figures are caller-supplied estimates (core/cost_accounting.py's
CostMeter already estimates per-token cost at record_use time); this
module deliberately does not price anything itself.

Live recording landed with the next slice: RoutedLLM.chat reports one
RouteOutcome per attempt through its on_outcome hook (completed,
latency, tokens — verified stays False there, because a chat answer
has no postcondition). A caller that independently verifies a result
(task goal checks, the capability harness) marks it via
RouteRecorder.mark_verified; until then the scorecard ranks on
completed-only evidence and says so instead of inventing certainty.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from core.numerics import wilson_lower


@dataclass(frozen=True)
class RouteOutcome:
    """One attempt on one route, as measured by the caller."""

    purpose: str
    provider: str
    model: str = ""
    verified: bool = False    # an independent postcondition passed
    completed: bool = False   # finished without error (may be unverified)
    latency_s: float = 0.0
    cost_usd: float = 0.0
    tokens: int = 0
    recorded_at: float = 0.0  # epoch seconds when the attempt was reported

    @property
    def route_key(self) -> tuple[str, str, str]:
        return (self.purpose, self.provider.lower(), self.model)


@dataclass
class RouteStats:
    """Aggregated measurements for one (purpose, provider, model)."""

    purpose: str
    provider: str
    model: str = ""
    attempts: int = 0
    verified: int = 0
    completed: int = 0
    total_latency_s: float = 0.0
    total_cost_usd: float = 0.0
    total_tokens: int = 0

    @property
    def route_key(self) -> tuple[str, str, str]:
        return (self.purpose, self.provider.lower(), self.model)

    @property
    def verified_rate_lower(self) -> float:
        """Wilson lower bound: small samples never read as certainty."""
        return wilson_lower(self.verified, self.attempts)

    @property
    def mean_latency_s(self) -> float:
        return self.total_latency_s / self.attempts if self.attempts else 0.0

    @property
    def cost_per_verified_usd(self) -> float | None:
        """What one independently verified success cost; None if none yet."""
        if not self.verified:
            return None
        return self.total_cost_usd / self.verified

    @property
    def latency_per_verified_s(self) -> float | None:
        if not self.verified:
            return None
        return self.total_latency_s / self.verified


def summarise(outcomes) -> list[RouteStats]:
    """Aggregate outcomes per route, in first-seen order."""
    by_key: dict[tuple[str, str, str], RouteStats] = {}
    for outcome in outcomes:
        stats = by_key.get(outcome.route_key)
        if stats is None:
            stats = RouteStats(purpose=outcome.purpose,
                               provider=outcome.provider,
                               model=outcome.model)
            by_key[outcome.route_key] = stats
        stats.attempts += 1
        stats.verified += 1 if outcome.verified else 0
        stats.completed += 1 if outcome.completed else 0
        stats.total_latency_s += max(0.0, float(outcome.latency_s or 0.0))
        stats.total_cost_usd += max(0.0, float(outcome.cost_usd or 0.0))
        stats.total_tokens += max(0, int(outcome.tokens or 0))
    return list(by_key.values())


def rank(stats: list[RouteStats], purpose: str, *,
         min_verified: int = 3) -> tuple[list[RouteStats], list[RouteStats]]:
    """Split one purpose's routes into (ranked, insufficient-data).

    Ranked routes have at least ``min_verified`` independently verified
    successes and are ordered by cost per verified success, then
    verified-rate lower bound (higher first), then mean latency.
    Everything else is returned separately so a caller can see — never
    silently skip — what is unmeasured.
    """
    mine = [s for s in stats if s.purpose == purpose]
    ranked = [s for s in mine if s.verified >= max(1, min_verified)]
    insufficient = [s for s in mine if s.verified < max(1, min_verified)]
    ranked.sort(key=lambda s: (s.cost_per_verified_usd is None,
                               s.cost_per_verified_usd or 0.0,
                               -s.verified_rate_lower,
                               s.mean_latency_s))
    return ranked, insufficient


def render_markdown(stats: list[RouteStats]) -> str:
    """A compact truth table fragment for ops/docs surfaces."""
    lines = [
        "| Purpose | Route | Attempts | Verified | Rate (Wilson low) | "
        "Cost / verified | Latency / verified |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in stats:
        cost = (f"${s.cost_per_verified_usd:.6f}"
                if s.cost_per_verified_usd is not None else "—")
        lat = (f"{s.latency_per_verified_s:.2f}s"
               if s.latency_per_verified_s is not None else "—")
        route = f"{s.provider}/{s.model}" if s.model else s.provider
    lines.append(
        f"| {s.purpose} | {route} | {s.attempts} | {s.verified} | "
        f"{s.verified_rate_lower:.2f} | {cost} | {lat} |")
    return "\n".join(lines) + "\n"


class RouteRecorder:
    """Bounded live sink for RouteOutcomes, callable as an on_outcome hook.

    RoutedLLM.chat calls the recorder once per attempt. The list is
    capped (oldest outcomes drop first) so a long-running process
    cannot grow it without bound. mark_verified() is the only path to
    verified=True: something outside the chat path must have checked
    the result independently.
    """

    def __init__(self, *, max_outcomes: int = 1000) -> None:
        self._outcomes: list[RouteOutcome] = []
        self._max = max(1, int(max_outcomes))

    def __call__(self, outcome: RouteOutcome) -> None:
        self.record(outcome)

    def record(self, outcome: RouteOutcome) -> RouteOutcome:
        self._outcomes.append(outcome)
        overflow = len(self._outcomes) - self._max
        if overflow > 0:
            del self._outcomes[:overflow]
        return outcome

    def mark_verified(self, index: int = -1) -> RouteOutcome:
        """Upgrade one recorded outcome to verified (and completed)."""
        outcome = replace(self._outcomes[index], verified=True, completed=True)
        self._outcomes[index] = outcome
        return outcome

    def mark_verified_window(self, start: float, end: float, *,
                             purpose: str | None = None) -> int:
        """Mark every completed-but-unverified outcome in [start, end] verified.

        This is how a caller that independently verified a whole task
        (e.g. the planner's goal check) credits the route attempts that
        served it: the window is that task's execution span. Attempts
        outside the window, failed attempts, and other purposes are
        untouched. Returns how many outcomes were upgraded; 0 is a
        perfectly good answer (the task may not have used this path).
        """
        upgraded = 0
        for index, outcome in enumerate(self._outcomes):
            if not outcome.completed or outcome.verified:
                continue
            if not (start <= outcome.recorded_at <= end):
                continue
            if purpose is not None and outcome.purpose != purpose:
                continue
            self._outcomes[index] = replace(outcome, verified=True)
            upgraded += 1
        return upgraded

    def outcomes(self) -> list[RouteOutcome]:
        return list(self._outcomes)

    def summarise(self) -> list[RouteStats]:
        return summarise(self._outcomes)

    def render(self) -> str:
        return render_markdown(self.summarise())


# Process-lifetime sink wired into RoutedLLM by main.py. Bounded by
# RouteRecorder itself; read back via summarise()/render() above.
LIVE_RECORDER = RouteRecorder()
