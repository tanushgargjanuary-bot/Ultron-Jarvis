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
module deliberately does not price anything itself. Recording live
outcomes from RoutedLLM.chat — with a verifier defining "verified" —
is the next slice; until then the scorecard is fed by evaluations
(core/capability harness goals) and tests, and says so.
"""

from __future__ import annotations

from dataclasses import dataclass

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
