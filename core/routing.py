"""core/routing.py — which provider and model answers which kind of request.

THE DECISIONS THIS IMPLEMENTS (all already agreed)
    * MARK is provider-independent: conversation, evolution/repair work and the
      independent critic can each point at a different provider and model.
    * The user can change them BY VOICE mid-conversation ("use Groq", "switch the
      critic to Gemma 4", "go local for now") and the change applies to the next
      request without restarting the session.
    * A fallback ladder ends at a local model. A fallback that would cost money
      or change the privacy terms of the data is NEVER taken silently.
    * Limits are per ACCOUNT, PROJECT, ORGANISATION or MODEL — not per key. N
      keys are one budget until proven otherwise, so quota is tracked per quota
      group and never multiplied by the number of keys.
    * Rotating keys or accounts to escape a limit is not a design goal and is not
      implemented here.

WHAT IS DELIBERATELY NOT IN THIS FILE
    No provider names, no model names, no endpoints, no prices, no key handling.
    Everything is derived from what the user configured, so a provider nobody
    here has heard of routes exactly as well as the famous ones, and no default
    silently ships. Nothing here opens a socket.

WHY A PARSER AND NOT A TOOL
    "Use Groq" is a control instruction, not a task. Round-tripping it through
    the model costs a request from the very quota it is trying to conserve, and
    the model can only confirm what this module already knows. Parsing it locally
    is instant, deterministic and testable.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from enum import Enum
from typing import Callable, Iterable, Optional

from core.atomic_file import quarantine_corrupt_file, replace_with_retry

_MAX_DAILY_COUNT = 1_000_000_000_000

logger = logging.getLogger(__name__)


class Purpose(str, Enum):
    """What a request is for. Each purpose has its own route, so conversation, evolution and repair
    work, and the independent critic can use different providers.
    """

    CONVERSATION = "conversation"
    EVOLUTION = "evolution"
    CRITIC = "critic"


@dataclass(frozen=True)
class Provider:
    """One configured provider. `quota_group` is what limits are really about."""

    name: str
    quota_group: str = ""
    local: bool = False
    paid: bool = False
    shares_data: bool = False        # may train on the content — cloud rows carry True until verified

    def __post_init__(self) -> None:
        if not self.quota_group:
            object.__setattr__(self, "quota_group", self.name.lower())

    @property
    def key(self) -> str:
        return self.name.lower()


@dataclass(frozen=True)
class Route:
    """A provider and, optionally, a model on it. `describe` gives the "provider/model" form used in
    messages.
    """

    provider: str
    model: str = ""

    def describe(self) -> str:
        return f"{self.provider}/{self.model}" if self.model else self.provider


@dataclass(frozen=True)
class Fallback:
    """A route to try after the preferred one, with a short reason for having it."""

    route: Route
    reason: str = ""


class Refusal(Exception):
    """A switch that the policy will not perform, with a reason to speak."""


# ─────────────────────────────────────────────────────────────────────────────
#  Quota groups
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class QuotaGroup:
    """What one account/project is allowed, as configured by the user."""

    name: str
    requests_per_day: Optional[int] = None
    tokens_per_day: Optional[int] = None
    used_requests: int = 0
    used_tokens: int = 0
    used_input_tokens: int = 0
    used_output_tokens: int = 0
    usage_units: dict[str, int] = field(default_factory=dict)
    blocked_until: float = 0.0
    day: str = ""

    def roll(self, today: str) -> None:
        """Start a new day: zero the counts when `today` differs from the day they were counted on.
        """
        if self.day != today:
            self.day = today
            self.used_requests = 0
            self.used_tokens = 0
            self.used_input_tokens = 0
            self.used_output_tokens = 0
            self.usage_units.clear()

    def exhausted(self, now: float) -> bool:
        """True when the group is paused for now (a rate-limit pause is still running) or has used its
        daily request or token allowance. A limit of None means no limit.
        """
        if self.blocked_until > now:
            return True
        if self.requests_per_day is not None and self.used_requests >= self.requests_per_day:
            return True
        if self.tokens_per_day is not None and self.used_tokens >= self.tokens_per_day:
            return True
        return False


def _bounded_count(value) -> int:
    """Normalize untrusted provider counters without letting them grow without bound."""
    try:
        return min(_MAX_DAILY_COUNT, max(0, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 0


class QuotaLedger:
    """Thread-safe daily usage ledger; optionally persists counters, never credentials."""

    def __init__(self, clock: Callable[[], float] | None = None,
                 today: Callable[[], str] | None = None,
                 path: Path | str | None = None) -> None:
        self._lock = threading.RLock()
        self._groups: dict[str, QuotaGroup] = {}
        self._clock = clock or time.monotonic
        self._today = today or (lambda: time.strftime("%Y-%m-%d"))
        self._path = Path(path) if path is not None else None
        self._load()

    def _read_groups(self) -> dict:
        if self._path.stat().st_size > 1_048_576:
            raise ValueError("quota ledger exceeds 1 MiB")
        data = json.loads(self._path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("version") != 1:
            raise ValueError("unsupported quota ledger format")
        groups = data.get("groups")
        if not isinstance(groups, dict) or len(groups) > 100:
            raise ValueError("quota ledger groups must be an object with at most 100 entries")
        return groups

    def _load_group(self, name: object, raw: object, today: str):
        if not isinstance(name, str) or not isinstance(raw, dict):
            return None
        day = str(raw.get("day") or "")
        counts = {
            "requests": _bounded_count(raw.get("used_requests", 0)),
            "tokens": _bounded_count(raw.get("used_tokens", 0)),
            "input": _bounded_count(raw.get("used_input_tokens", 0)),
            "output": _bounded_count(raw.get("used_output_tokens", 0)),
        }
        units = raw.get("usage_units", {})
        usage_units = {
            key: _bounded_count(value)
            for key, value in units.items()
            if isinstance(key, str) and re.fullmatch(r"[a-z0-9_]{1,48}", key)
        } if isinstance(units, dict) else {}
        rolled = day != today
        if rolled:
            counts = dict.fromkeys(counts, 0)
            usage_units = {}
            day = today
        group = QuotaGroup(
            name=name,
            requests_per_day=self._optional_limit(raw.get("requests_per_day")),
            tokens_per_day=self._optional_limit(raw.get("tokens_per_day")),
            used_requests=counts["requests"],
            used_tokens=counts["tokens"],
            used_input_tokens=counts["input"],
            used_output_tokens=counts["output"],
            usage_units=usage_units,
            day=day,
        )
        return group, rolled

    def _load(self) -> None:
        """Load bounded counters and limits; cooldowns are process-local."""
        if self._path is None or not self._path.is_file():
            return
        try:
            raw_groups = self._read_groups()
            today = self._today()
            rolled = False
            for name, raw in raw_groups.items():
                loaded = self._load_group(name, raw, today)
                if loaded is None:
                    continue
                group, changed_day = loaded
                self._groups[name] = group
                rolled = rolled or changed_day
            if rolled:
                self._save()
        except (OSError, TypeError, ValueError, OverflowError) as error:
            logger.warning("Quota ledger could not be loaded (%s)", type(error).__name__)
            _, quarantine_error = quarantine_corrupt_file(self._path)
            if quarantine_error is not None:
                logger.debug("Could not quarantine broken quota ledger (%s)",
                             type(quarantine_error).__name__)
            self._groups.clear()

    @staticmethod
    def _optional_limit(value) -> Optional[int]:
        if value is None:
            return None
        return min(_MAX_DAILY_COUNT, max(0, int(value)))

    def _save(self) -> None:
        """Atomically persist daily counts. A disk failure never breaks a chat turn."""
        if self._path is None:
            return
        payload = {
            "version": 1,
            "groups": {
                name: {
                    "day": group.day,
                    "used_requests": group.used_requests,
                    "used_tokens": group.used_tokens,
                    "used_input_tokens": group.used_input_tokens,
                    "used_output_tokens": group.used_output_tokens,
                    "usage_units": dict(group.usage_units),
                    "requests_per_day": group.requests_per_day,
                    "tokens_per_day": group.tokens_per_day,
                }
                for name, group in self._groups.items()
            },
        }
        temporary = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{self._path.name}.", suffix=".tmp", dir=self._path.parent
            )
            temporary = Path(temporary_name)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(payload, stream, ensure_ascii=False, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            replace_with_retry(temporary, self._path)
        except OSError as error:
            logger.warning("Quota ledger could not be saved (%s)", type(error).__name__)
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    logger.debug(
                        "Quota ledger temporary file cleanup failed (%s)",
                        type(cleanup_error).__name__,
                    )

    def configure(self, name: str, requests_per_day: Optional[int] = None,
                  tokens_per_day: Optional[int] = None) -> QuotaGroup:
        """Set a group's daily limits, creating it if needed; usage is retained."""
        with self._lock:
            group = self._groups.get(name) or QuotaGroup(name=name)
            group.roll(self._today())
            group.requests_per_day = self._optional_limit(requests_per_day)
            group.tokens_per_day = self._optional_limit(tokens_per_day)
            self._groups[name] = group
            self._save()
            return group

    def record(self, group: str, requests: int = 1, tokens: int = 0,
               input_tokens: int = 0, output_tokens: int = 0,
               units: dict[str, int] | None = None) -> None:
        """Add request, token-vector and raw provider units; persist the day's counters."""
        with self._lock:
            entry = self._groups.setdefault(group, QuotaGroup(name=group))
            entry.roll(self._today())
            incoming = _bounded_count(tokens)
            incoming_input = _bounded_count(input_tokens)
            incoming_output = _bounded_count(output_tokens)
            entry.used_requests = min(
                _MAX_DAILY_COUNT, entry.used_requests + _bounded_count(requests)
            )
            entry.used_tokens = min(
                _MAX_DAILY_COUNT,
                entry.used_tokens + (incoming or incoming_input + incoming_output),
            )
            entry.used_input_tokens = min(
                _MAX_DAILY_COUNT, entry.used_input_tokens + incoming_input
            )
            entry.used_output_tokens = min(
                _MAX_DAILY_COUNT, entry.used_output_tokens + incoming_output
            )
            if isinstance(units, dict):
                for index, (key, value) in enumerate(units.items()):
                    if index >= 64:
                        break
                    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_]{1,48}", key):
                        continue
                    amount = _bounded_count(value)
                    entry.usage_units[key] = min(
                        _MAX_DAILY_COUNT, entry.usage_units.get(key, 0) + amount
                    )
            self._save()

    def block_for(self, group: str, seconds: float) -> None:
        """A 429 with Retry-After: honour it for this process; do not persist monotonic time."""
        with self._lock:
            entry = self._groups.setdefault(group, QuotaGroup(name=group))
            entry.blocked_until = self._clock() + max(0.0, float(seconds))

    def available(self, group: str) -> bool:
        """True when the group is not exhausted. Cooldowns reset when the process restarts."""
        with self._lock:
            entry = self._groups.get(group)
            if entry is None:
                return True
            old_day = entry.day
            entry.roll(self._today())
            if entry.day != old_day:
                self._save()
            return not entry.exhausted(self._clock())

    def snapshot(self) -> dict[str, dict]:
        """Copy daily counters and limits; blocked_for is process-local."""
        with self._lock:
            out = {}
            rolled = False
            today = self._today()
            for name, group in self._groups.items():
                old_day = group.day
                group.roll(today)
                rolled = rolled or group.day != old_day
                out[name] = {
                    "used_requests": group.used_requests,
                    "used_tokens": group.used_tokens,
                    "used_input_tokens": group.used_input_tokens,
                    "used_output_tokens": group.used_output_tokens,
                    "usage_units": dict(group.usage_units),
                    "requests_per_day": group.requests_per_day,
                    "tokens_per_day": group.tokens_per_day,
                    "blocked_for": max(0.0, round(group.blocked_until - self._clock(), 1)),
                }
            if rolled:
                self._save()
            return out


# ─────────────────────────────────────────────────────────────────────────────
#  The routing table
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class RoutingTable:
    """Which route answers which purpose, and what to try when it cannot.

    Holds the configured providers, one route per purpose, the fallback ladder and the quota ledger.
    Three switches say whether a fallback may cost money, share the data, or run on this machine.
    All are off unless the user allows them, so a fallback that would do one of those is never taken
    silently.
    """

    providers: dict[str, Provider] = field(default_factory=dict)
    routes: dict[str, Route] = field(default_factory=dict)
    fallbacks: list[Fallback] = field(default_factory=list)
    ledger: QuotaLedger = field(default_factory=QuotaLedger)
    cost_meter: object | None = None
    allow_paid_fallback: bool = False
    allow_data_sharing_fallback: bool = False
    allow_local_fallback: bool = False
    # Issue #167: measured routing. When a scorecard (RouteRecorder) is
    # wired, choose() prefers the already-allowed route with the lowest
    # measured cost per VERIFIED success. None = configured order only.
    scorecard: object | None = None
    scorecard_min_verified: int = 3

    # ── configuration ───────────────────────────────────────────────────────
    def add_provider(self, provider: Provider) -> Provider:
        self.providers[provider.key] = provider
        return provider

    def provider(self, name: str) -> Optional[Provider]:
        return self.providers.get(str(name or "").strip().lower())

    def set_route(self, purpose: Purpose | str, provider: str, model: str = "") -> Route:
        """Point a purpose at a configured provider and, optionally, a model. Raises `Refusal` when the
        provider is not one the user configured.
        """
        provider_name = str(provider or "").strip()
        found = self.provider(provider_name)
        if found is None:
            raise Refusal(f"{provider_name} is not one of your configured providers")
        route = Route(provider=found.name, model=str(model or "").strip())
        self.routes[Purpose(purpose).value] = route
        return route

    def route_for(self, purpose: Purpose | str) -> Optional[Route]:
        return self.routes.get(Purpose(purpose).value)

    # ── selection with the quota and privacy rules ──────────────────────────
    def candidates(self, purpose: Purpose | str) -> list[Route]:
        """The primary route, then the fallbacks that are ALLOWED right now."""
        primary = self.route_for(purpose)
        ordered: list[Route] = []
        if primary is not None:
            ordered.append(primary)
        ordered += [fallback.route for fallback in self.fallbacks]
        allowed: list[Route] = []
        for route in ordered:
            if route in allowed:
                continue
            provider = self.provider(route.provider)
            if provider is None:
                continue
            if not self.ledger.available(provider.quota_group):
                continue
            own_route = primary is not None and route == primary
            if not own_route:
                # A fallback may not silently cost money, change who sees the
                # data, or move the conversation onto this machine. Skipping
                # it is the whole point; the caller can say so.
                if provider.paid and not self.allow_paid_fallback:
                    continue
                if provider.shares_data and not self.allow_data_sharing_fallback:
                    continue
                if provider.local and not self.allow_local_fallback:
                    continue
            allowed.append(route)
        return allowed

    def choose(self, purpose: Purpose | str) -> Route:
        """The route to use now for a purpose: the first candidate.

        Raises `Refusal`, with a sentence fit to be spoken, when nothing is available: every route
        is exhausted, or the only fallbacks left would cost money, share the data or run here
        without permission.

        With a scorecard wired (issue #167), candidates that are already
        allowed are reordered by measured cost per verified success —
        measurement orders consent-approved options, never overrides
        consent or quota.
        """
        options = self._measured_first(self.candidates(purpose), purpose)
        if not options:
            raise Refusal(
                "no provider is available for this request — every route is "
                "exhausted, or the only fallbacks left would cost money, share "
                "the data, or run on this machine without permission"
            )
        return options[0]

    def _measured_first(self, options: list[Route],
                        purpose: Purpose | str) -> list[Route]:
        """Measured-cost-per-verified ordering over allowed candidates.

        Routes with at least `scorecard_min_verified` independently
        verified successes come first, cheapest verified success first;
        everything else keeps its configured order after them. No
        scorecard, no data, or a broken recorder -> configured order,
        unchanged. Consent/quota filtering already happened in
        candidates(); this only reorders what remains.
        """
        recorder = self.scorecard
        if recorder is None or len(options) < 2:
            return options
        try:
            from core.route_scorecard import rank

            ranked, _insufficient = rank(
                recorder.summarise(), Purpose(purpose).value,
                min_verified=self.scorecard_min_verified)
        except Exception:  # noqa: BLE001 - measurement must never break routing
            return options
        if not ranked:
            return options

        def matches(route: Route, stats) -> bool:
            if route.provider.lower() != str(stats.provider).lower():
                return False
            return (route.model == stats.model
                    or not route.model or not stats.model)

        ordered: list[Route] = []
        for stats in ranked:
            for route in options:
                if route not in ordered and matches(route, stats):
                    ordered.append(route)
        ordered.extend(route for route in options if route not in ordered)
        return ordered

    def record_use(self, route: Route, requests: int = 1, tokens: int = 0,
                   input_tokens: int = 0, output_tokens: int = 0,
                   units: dict[str, int] | None = None) -> dict | None:
        """Count quota usage and estimate cost only when the provider reported tokens."""
        provider = self.provider(route.provider)
        if provider is None:
            return None
        self.ledger.record(
            provider.quota_group, requests, tokens, input_tokens, output_tokens, units
        )
        if self.cost_meter is not None and (tokens or input_tokens or output_tokens or units):
            return self.cost_meter.record(
                provider.name, route.model, input_tokens, output_tokens
            )
        return None

    def record_limit(self, route: Route, retry_after: float) -> None:
        """Honour a 429 on the whole quota group, not just the key that hit it."""
        provider = self.provider(route.provider)
        if provider is not None:
            self.ledger.block_for(provider.quota_group, retry_after)


# ─────────────────────────────────────────────────────────────────────────────
#  Voice and typed switching
# ─────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class SwitchRequest:
    """A parsed spoken instruction to switch providers ("use Groq", "go local for now"): which provider
    and model, for which purpose, whether to stay local only, and the original words.
    """

    provider: str = ""
    model: str = ""
    purpose: Purpose | None = None
    local_only: bool = False
    raw: str = ""

    def describe(self) -> str:
        """Say the request in a few words: "local only", or the provider and model, then "for
        <purpose>" when one was named.
        """
        if self.local_only:
            return "local only"
        target = self.provider or ""
        if self.model:
            target = f"{target} {self.model}".strip()
        scope = f" for {self.purpose.value}" if self.purpose else ""
        return f"{target}{scope}"


_USE_WORDS = ("use", "switch", "switch to", "change to", "go", "go with", "run on",
              "route", "route to", "set", "set the", "put")

_PURPOSE_WORDS = {
    "conversation": Purpose.CONVERSATION,
    "chat": Purpose.CONVERSATION,
    "talking": Purpose.CONVERSATION,
    "evolution": Purpose.EVOLUTION,
    "repair": Purpose.EVOLUTION,
    "repairs": Purpose.EVOLUTION,
    "background": Purpose.EVOLUTION,
    "critic": Purpose.CRITIC,
    "reviewer": Purpose.CRITIC,
    "review": Purpose.CRITIC,
    "judge": Purpose.CRITIC,
}

# Bare "local" is deliberately absent: "the local shop closes at six" is not a
# routing instruction. Only phrasings that can only mean the local model count.
_LOCAL_WORDS = ("local model", "local only", "locally", "on device", "on-device",
                "offline", "go local", "run local", "use local", "switch to local")


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s.+-]", " ", str(text or "").lower())).strip()


def _match_provider(text: str, providers: Iterable[Provider]) -> Optional[str]:
    """Longest configured provider name that appears as words in the sentence."""
    best: Optional[str] = None
    best_len = 0
    for provider in providers:
        name = _normalise(provider.name)
        if not name:
            continue
        pattern = r"\b" + re.escape(name).replace(r"\ ", r"[\s_-]+") + r"\b"
        if re.search(pattern, text) and len(name) > best_len:
            best, best_len = provider.name, len(name)
    return best


def _match_model(text: str, models: Iterable[str]) -> Optional[str]:
    """Find which of the given model names the text mentions, preferring the longest match. Names are
    compared normalised, and a space in a name matches a space, dash or underscore in the text.
    Returns None when none matches.
    """
    best: Optional[str] = None
    best_len = 0
    for model in models:
        name = _normalise(model)
        if not name:
            continue
        if re.search(r"\b" + re.escape(name).replace(r"\ ", r"[-\s_]+") + r"\b", text):
            if len(name) > best_len:
                best, best_len = model, len(name)
    return best


def parse_switch(text: str, providers: Iterable[Provider] = (),
                 models: Iterable[str] = ()) -> Optional[SwitchRequest]:
    """Read a switching instruction, or return None if this is not one.

    Only configured names are recognised. A sentence that mentions a provider
    the user has not added is not a switch — it is probably a question about it,
    and the model should answer that instead.
    """
    normalised = _normalise(text)
    if not normalised:
        return None

    provider_list = list(providers)
    purpose = None
    for word, mapped in _PURPOSE_WORDS.items():
        if re.search(r"\b" + re.escape(word) + r"\b", normalised):
            purpose = mapped
            break

    local = None
    for word in _LOCAL_WORDS:
        if re.search(r"\b" + re.escape(_normalise(word)).replace(r"\ ", r"[\s-]+") + r"\b",
                     normalised):
            local = word
            break

    provider = _match_provider(normalised, provider_list)
    model = _match_model(normalised, models)

    looks_like_command = any(
        re.match(r"^" + re.escape(word) + r"\b", normalised) for word in _USE_WORDS
    )
    if not (looks_like_command or (provider and "switch" in normalised)):
        return None
    if not (provider or model or local):
        return None

    return SwitchRequest(
        provider=provider or "",
        model=model or "",
        purpose=purpose,
        local_only=bool(local) and not provider,
        raw=text,
    )


def apply_switch(table: RoutingTable, request: SwitchRequest,
                 purposes: Iterable[Purpose] = ()) -> list[tuple[Purpose, Route]]:
    """Apply a parsed switch. Raises `Refusal` with something worth saying."""
    if request.local_only:
        local_providers = [p for p in table.providers.values() if p.local]
        if not local_providers:
            raise Refusal("no local model is configured, so I cannot go local")
        provider = local_providers[0]
        model = ""
    else:
        provider = table.provider(request.provider) if request.provider else None
        if request.provider and provider is None:
            raise Refusal(f"{request.provider} is not one of your configured providers")
        if provider is None:
            # A model-only switch keeps whichever provider is already answering.
            existing = table.route_for(request.purpose or Purpose.CONVERSATION)
            if existing is None:
                raise Refusal("say which provider to use; none is set yet")
            provider, model = table.provider(existing.provider), request.model or existing.model
            if provider is None:
                raise Refusal(f"{existing.provider} is not configured any more")
        else:
            model = request.model
            if not model:
                current = table.route_for(request.purpose or Purpose.CONVERSATION)
                if current is not None and current.provider == provider.name:
                    model = current.model

    targets = [request.purpose] if request.purpose else list(purposes or [Purpose.CONVERSATION])
    applied: list[tuple[Purpose, Route]] = []
    for purpose in targets:
        route = table.set_route(purpose, provider.name, model or "")
        applied.append((Purpose(purpose), route))
    return applied


def describe(table: RoutingTable) -> str:
    """For the status panel: what answers what, and what is left today."""
    lines = []
    for purpose in Purpose:
        route = table.route_for(purpose)
        lines.append(f"{purpose.value}: {route.describe() if route else 'not set'}")
    if table.fallbacks:
        lines.append("fallbacks: " + " -> ".join(f.route.describe() for f in table.fallbacks))
    for group, usage in table.ledger.snapshot().items():
        lines.append(
            f"quota[{group}]: {usage['used_requests']}"
            f"{'/' + str(usage['requests_per_day']) if usage['requests_per_day'] else ''} requests"
            f", {usage['used_tokens']} tokens"
            f" ({usage['used_input_tokens']} in / {usage['used_output_tokens']} out)"
            + (f", blocked {usage['blocked_for']}s" if usage["blocked_for"] else "")
        )
    return "\n".join(lines)


def with_route(table: RoutingTable, purpose: Purpose | str, provider: str,
               model: str = "") -> RoutingTable:
    """Copy-on-write variant, for callers that keep an immutable config."""
    clone = replace(table, providers=dict(table.providers), routes=dict(table.routes),
                    fallbacks=list(table.fallbacks), ledger=table.ledger)
    clone.set_route(purpose, provider, model)
    return clone
