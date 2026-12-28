"""Symbolic inference engine: predeterministic reasoning over typed facts.

This is the L1 layer of the design in ``docs/INFERENCE_NEED.md``: the
machine reasons over its own formalised senses (health signals, policy
verdicts, measured costs) without touching a neural model, and only
escalates — via ``assess_need`` — when a measurable need predicate fires.

Deliberate fragment limits (the efficiency contract):

- Horn rules only: one positive (or explicitly negated) head atom, a
  conjunction of body atoms. No disjunction, no function symbols —
  arguments are constants or ``$variables``. This keeps inference
  decidable and terminating under the round/step/fact budgets; general
  propositional SAT and first-order validity are intentionally *not*
  attempted.
- Negation is explicit fact polarity, never negation-as-failure: a
  ``not ready(x)`` body atom matches only a stored negated fact. Absence
  of evidence stays ``unknown`` — it is never silently read as false.
- Confidence propagates by weakest link (the minimum antecedent
  confidence; seed facts carry their source's measured confidence). A
  documented heuristic until outcome-calibrated against recorded
  predictions.
- Every derived fact keeps its first proof (rule name + antecedents) —
  the receipt behind every verdict, renderable with ``explain()``.
- Budgets are hard: exceeding ``max_rounds``/``max_steps``/``max_facts``
  stops inference and marks the result ``truncated``; a partial round is
  discarded rather than half-applied, so verdicts stay honest.
  ``max_steps`` counts candidate examinations during joins.

Evaluation is semi-naive: each round only joins combinations involving
at least one fact derived in the previous round (seeds count as round
zero). The fixpoint is identical to naive re-derivation, but deep
chains cost roughly one join sweep per hop instead of re-scanning the
whole fact base every round — the regressive-audit probe measured a
400-hop chain at 18.5 s naive versus milliseconds semi-naive.

``assess_need`` implements the need contract from INFERENCE_NEED.md:
contradiction and consequential ambiguity go to a human, coverage gaps
and thin confidence go to the LLM/SLM as *proposer*, T4 unknowns are
human decisions, and everything proved/refuted at the tier's required
confidence is ``symbolic_sufficient`` — no neural call.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

__all__ = [
    "AMBIGUITY_MARGIN",
    "REQUIRED_CONFIDENCE",
    "Fact",
    "InferenceEngine",
    "InferenceResult",
    "NeedAssessment",
    "ProofStep",
    "Rule",
    "apply_calibration",
    "assess_need",
    "assess_need_for_tier_label",
    "atom",
    "parse_tier_label",
    "summarize_needs",
    "explain",
]

REQUIRED_CONFIDENCE: dict[int, float] = {0: 0.50, 1: 0.70, 2: 0.85, 3: 0.95, 4: 1.00}
AMBIGUITY_MARGIN = 0.15

FactKey = tuple[str, tuple[str, ...], bool]
AtomSpec = tuple[str, tuple[str, ...], bool]


def atom(predicate: str, *args: str, negated: bool = False) -> AtomSpec:
    """One body/head atom spec for Rule construction."""
    return (predicate, tuple(str(arg) for arg in args), negated)


@dataclass(frozen=True)
class Fact:
    predicate: str
    args: tuple[str, ...] = ()
    source: str = "sensor"
    confidence: float = 1.0
    negated: bool = False

    def __post_init__(self) -> None:
        if not self.predicate:
            raise ValueError("fact predicate must be non-empty")
        object.__setattr__(self, "args", tuple(str(arg) for arg in self.args))
        if not 0.0 <= float(self.confidence) <= 1.0:
            raise ValueError(f"fact confidence out of [0, 1]: {self.confidence!r}")

    @property
    def key(self) -> FactKey:
        return (self.predicate, self.args, self.negated)

    def label(self) -> str:
        core = f"{self.predicate}({', '.join(self.args)})" if self.args else self.predicate
        return f"not {core}" if self.negated else core


@dataclass(frozen=True)
class Rule:
    """One Horn rule: ``head :- body`` with `$variable` arguments."""

    name: str
    head_predicate: str
    head_args: tuple[str, ...] = ()
    head_negated: bool = False
    body: tuple[AtomSpec, ...] = ()

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("rule name must be non-empty")
        if not self.head_predicate:
            raise ValueError("rule head predicate must be non-empty")


@dataclass(frozen=True)
class ProofStep:
    rule_name: str
    fact: Fact
    antecedents: tuple[Fact, ...]


@dataclass(frozen=True)
class InferenceResult:
    facts: tuple[Fact, ...]
    proofs: dict[FactKey, ProofStep]
    rounds_run: int
    truncated: bool
    steps_used: int
    conflicts: tuple[tuple[Fact, Fact], ...]

    def find(self, predicate: str, args: tuple[str, ...] = (),
             negated: bool = False) -> Fact | None:
        key = (predicate, tuple(args), negated)
        for fact in self.facts:
            if fact.key == key:
                return fact
        return None

    def verdict(self, predicate: str, args: tuple[str, ...] = ()) -> str:
        """proved | refuted | unknown | conflicted for one proposition."""
        positive = self.find(predicate, args, negated=False) is not None
        negative = self.find(predicate, args, negated=True) is not None
        if positive and negative:
            return "conflicted"
        if positive:
            return "proved"
        if negative:
            return "refuted"
        return "unknown"

    def confidence_of(self, predicate: str, args: tuple[str, ...] = (),
                      negated: bool = False) -> float | None:
        fact = self.find(predicate, args, negated=negated)
        return None if fact is None else fact.confidence


class _BudgetExceeded(Exception):
    pass


def _unify(template: tuple[str, ...], actual: tuple[str, ...],
           bindings: dict[str, str]) -> dict[str, str] | None:
    if len(template) != len(actual):
        return None
    merged = dict(bindings)
    for wanted, given in zip(template, actual, strict=True):
        if wanted.startswith("$") and len(wanted) > 1:
            bound = merged.get(wanted)
            if bound is None:
                merged[wanted] = given
            elif bound != given:
                return None
        elif wanted != given:
            return None
    return merged


def _instantiate(template: tuple[str, ...], bindings: dict[str, str]) -> tuple[str, ...] | None:
    out: list[str] = []
    for term in template:
        if term.startswith("$") and len(term) > 1:
            bound = bindings.get(term)
            if bound is None:
                return None  # unbound head variable: rule cannot fire safely
            out.append(bound)
        else:
            out.append(term)
    return tuple(out)


class InferenceEngine:
    """Bounded semi-naive forward chaining over Horn rules (see module docstring)."""

    def __init__(self, rules: Iterable[Rule], *, max_rounds: int = 32,
                 max_facts: int = 10_000, max_steps: int = 200_000) -> None:
        self.rules = tuple(rules)
        names = [rule.name for rule in self.rules]
        if len(set(names)) != len(names):
            raise ValueError("rule names must be unique (proofs cite them)")
        if max_rounds < 0 or max_facts < 0 or max_steps < 0:
            raise ValueError("budgets must be >= 0")
        self.max_rounds = max_rounds
        self.max_facts = max_facts
        self.max_steps = max_steps

    def infer(self, seed_facts: Iterable[Fact]) -> InferenceResult:
        facts: list[Fact] = []
        by_key: dict[FactKey, Fact] = {}
        for fact in seed_facts:
            existing = by_key.get(fact.key)
            if existing is None:
                by_key[fact.key] = fact
                facts.append(fact)
            elif fact.confidence > existing.confidence:
                by_key[fact.key] = fact
                facts[facts.index(existing)] = fact
        proofs: dict[FactKey, ProofStep] = {}
        steps_box = [0]
        truncated = False
        rounds_run = 0
        delta: list[Fact] = list(facts)  # seeds are the round-zero delta
        try:
            for round_no in range(self.max_rounds):
                rounds_run = round_no + 1
                full_index: dict[tuple[str, bool], list[Fact]] = {}
                for fact in facts:
                    full_index.setdefault((fact.predicate, fact.negated), []).append(fact)
                delta_index: dict[tuple[str, bool], list[Fact]] = {}
                for fact in delta:
                    delta_index.setdefault((fact.predicate, fact.negated), []).append(fact)
                queued: list[tuple[Fact, ProofStep]] = []
                queued_keys: set[FactKey] = set()
                for rule in self.rules:
                    for bindings, antecedents in self._rule_derivations(
                            rule, full_index, delta_index, steps_box):
                        head_args = _instantiate(rule.head_args, bindings)
                        if head_args is None:
                            continue
                        head_key = (rule.head_predicate, head_args, rule.head_negated)
                        if head_key in by_key or head_key in queued_keys:
                            continue
                        if len(facts) + len(queued) >= self.max_facts:
                            raise _BudgetExceeded
                        confidence = min(
                            (fact.confidence for fact in antecedents), default=1.0)
                        derived = Fact(rule.head_predicate, head_args,
                                       source=f"rule:{rule.name}",
                                       confidence=confidence,
                                       negated=rule.head_negated)
                        queued.append((derived, ProofStep(
                            rule.name, derived, tuple(antecedents))))
                        queued_keys.add(head_key)
                if not queued:
                    break
                delta = []
                for derived, step in queued:
                    by_key[derived.key] = derived
                    facts.append(derived)
                    proofs[derived.key] = step
                    delta.append(derived)
            else:
                truncated = bool(self.rules) and rounds_run >= self.max_rounds
        except _BudgetExceeded:
            truncated = True
        conflicts = tuple(
            (fact, by_key[(fact.predicate, fact.args, True)])
            for fact in facts
            if not fact.negated
            and (fact.predicate, fact.args, True) in by_key
        )
        return InferenceResult(facts=tuple(facts), proofs=proofs,
                               rounds_run=rounds_run, truncated=truncated,
                               steps_used=steps_box[0], conflicts=conflicts)

    def _rule_derivations(self, rule: Rule,
                          full_index: dict[tuple[str, bool], list[Fact]],
                          delta_index: dict[tuple[str, bool], list[Fact]],
                          steps_box: list[int]):
        """All (bindings, antecedents) for one rule this round, semi-naive.

        Each focus position joins against the previous round's delta while
        the other positions range over the full snapshot — every derivable
        fact is found (a derivation using only older facts was found in an
        earlier round), and combinations of two delta facts are simply
        found twice and de-duplicated by the caller.
        """
        if not rule.body:
            yield {}, ()
            return
        for focus in range(len(rule.body)):
            lists = []
            for position, (predicate, _template, negated) in enumerate(rule.body):
                source = delta_index if position == focus else full_index
                lists.append(source.get((predicate, negated), ()))
            yield from self._join(rule.body, lists, steps_box)

    def _join(self, body: tuple[AtomSpec, ...], lists: list[tuple[Fact, ...]],
              steps_box: list[int]):
        """Yield (bindings, antecedents) per match; counts candidate examinations.

        Join order is dynamic: at each step the remaining atom with the
        fewest candidates given current bindings goes next, and atoms
        whose arguments are fully bound resolve by exact-args dict lookup
        instead of a list scan. Without this, a chain rule such as
        ``reach($y) :- edge($x, $y), reach($x)`` re-scans every edge fact
        on every hop (the regressive audit measured 18.5 s at 400 hops
        naive, and budget-truncation with plain semi-naive); with bound
        indexing each hop examines O(1) candidates. Antecedents are
        yielded in body order regardless of evaluation order.
        """
        by_args: list[dict[tuple[str, ...], list[Fact]]] = []
        for candidates in lists:
            index: dict[tuple[str, ...], list[Fact]] = {}
            for fact in candidates:
                index.setdefault(fact.args, []).append(fact)
            by_args.append(index)

        def candidates_for(position: int, bindings: dict[str, str]) -> tuple[Fact, ...]:
            template = body[position][1]
            resolved: list[str] = []
            for term in template:
                if term.startswith("$") and len(term) > 1:
                    bound = bindings.get(term)
                    if bound is None:
                        return lists[position]
                    resolved.append(bound)
                else:
                    resolved.append(term)
            return tuple(by_args[position].get(tuple(resolved), ()))

        def rec(remaining: tuple[int, ...], bindings: dict[str, str],
                chosen: dict[int, Fact]):
            if not remaining:
                yield dict(bindings), tuple(chosen[i] for i in range(len(body)))
                return
            position = min(
                remaining,
                key=lambda pos: (len(candidates_for(pos, bindings)), pos))
            rest = tuple(pos for pos in remaining if pos != position)
            template = body[position][1]
            for fact in candidates_for(position, bindings):
                steps_box[0] += 1
                if steps_box[0] > self.max_steps:
                    raise _BudgetExceeded
                merged = _unify(template, fact.args, bindings)
                if merged is not None:
                    yield from rec(rest, merged, {**chosen, position: fact})

        yield from rec(tuple(range(len(body))), {}, {})


@dataclass(frozen=True)
class NeedAssessment:
    needed: bool
    route: str  # symbolic_sufficient | llm_backup | human_required
    reasons: tuple[str, ...]
    verdict: str
    confidence: float | None
    required_confidence: float
    tier: int
    raw_confidence: float | None = None
    calibrated_confidence: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {"needed": self.needed, "route": self.route,
                "reasons": list(self.reasons), "verdict": self.verdict,
                "confidence": self.confidence,
                "required_confidence": self.required_confidence, "tier": self.tier,
                "raw_confidence": self.raw_confidence,
                "calibrated_confidence": self.calibrated_confidence}


_RANGE_RE = re.compile(r"^(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)%$")


def _normalise_bins(bins: Iterable[object]) -> list[tuple[float, float, float]]:
    normalised: list[tuple[float, float, float]] = []
    for entry in bins:
        lo: float
        hi: float
        rate: float
        if isinstance(entry, dict):
            if {"lo", "hi", "rate"} <= set(entry):
                lo, hi, rate = float(entry["lo"]), float(entry["hi"]), float(entry["rate"])
            elif {"range", "was_right"} <= set(entry):
                match = _RANGE_RE.match(str(entry["range"]).strip())
                if match is None:
                    raise ValueError(f"unparseable calibration bucket range: {entry['range']!r}")
                lo, hi = float(match.group(1)) / 100.0, float(match.group(2)) / 100.0
                rate = float(entry["was_right"])
            else:
                raise ValueError(
                    "calibration bins must be (lo, hi, rate) tuples or dicts with "
                    "lo/hi/rate or range/was_right keys")
        else:
            try:
                lo_raw, hi_raw, rate_raw = entry  # type: ignore[misc]
                lo, hi, rate = float(lo_raw), float(hi_raw), float(rate_raw)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"malformed calibration bin: {entry!r}") from exc
        if not (0.0 <= lo < hi <= 1.0) or not 0.0 <= rate <= 1.0:
            raise ValueError(f"calibration bin out of range: lo={lo} hi={hi} rate={rate}")
        normalised.append((lo, hi, rate))
    return normalised


def apply_calibration(confidence: float, bins: Iterable[object]) -> float:
    """Map a stated confidence through measured reliability buckets.

    Bins may be ``(lo, hi, rate)`` tuples, ``{lo, hi, rate}`` dicts, or
    Jarvis-ledger buckets (``{range: "50-60%", was_right: ...}``) — the
    empirical hit rate replaces the stated confidence when it falls in a
    bucket. Outside every bucket the confidence is returned unchanged
    (no evidence to adjust by). The caller owns bucket quality: pass
    buckets from enough resolved outcomes (the ledger's own verdict
    says when its calibration is still thin).
    """
    value = float(confidence)
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"confidence out of [0, 1]: {confidence!r}")
    for lo, hi, rate in _normalise_bins(bins):
        if lo <= value < hi or (hi == 1.0 and value == 1.0):
            return rate
    return value


def parse_tier_label(label: object) -> int:
    """Parse a stakes-tier label (``T0``-``T4``, ``0``-``4``, or int) to 0-4.

    Tiers must come from the effect/policy layer (e.g. an
    ``EffectCommitment.effectuation_tier``), never be freely chosen by
    the calling code per decision — a caller passing T0 for everything
    would silently defeat the need policy. This parser fails closed:
    anything unrecognised raises instead of defaulting.
    """
    if isinstance(label, bool):
        raise ValueError(f"unrecognised tier label: {label!r} (expected T0-T4)")
    if isinstance(label, int):
        tier = label
    else:
        text = str(label).strip().upper()
        digits = text[1:] if text.startswith("T") else text
        if not digits.isdigit():
            raise ValueError(f"unrecognised tier label: {label!r} (expected T0-T4)")
        tier = int(digits)
    if tier not in REQUIRED_CONFIDENCE:
        raise ValueError(f"tier out of range 0..4: {label!r}")
    return tier


def assess_need(result: InferenceResult, predicate: str,
                args: tuple[str, ...] = (), *, tier: int,
                alternatives: tuple[Fact, ...] = (),
                ambiguity_margin: float | None = None,
                calibration_bins: Iterable[object] | None = None) -> NeedAssessment:
    """Decide whether backup is needed, per docs/INFERENCE_NEED.md.

    Precedence: contradiction → ambiguity → coverage gap → thin
    confidence → sufficient. ``alternatives`` are competing conclusions
    for the same proposition (e.g. rival parses); their margin is taken
    from ``ambiguity_margin`` or computed from confidences.
    """
    if isinstance(tier, bool) or tier not in REQUIRED_CONFIDENCE:
        raise ValueError(f"tier must be an int in 0..4, got {tier!r}")
    required = REQUIRED_CONFIDENCE[tier]
    verdict = result.verdict(predicate, args)
    if verdict == "proved":
        confidence = result.confidence_of(predicate, args, negated=False)
    elif verdict == "refuted":
        confidence = result.confidence_of(predicate, args, negated=True)
    elif verdict == "conflicted":
        sides = [value for value in (
            result.confidence_of(predicate, args, negated=False),
            result.confidence_of(predicate, args, negated=True)) if value is not None]
        confidence = min(sides) if sides else None
    else:
        confidence = None

    raw_confidence = confidence
    calibrated_confidence = (
        apply_calibration(raw_confidence, calibration_bins)
        if calibration_bins is not None and raw_confidence is not None
        else None)
    if calibrated_confidence is not None:
        confidence = calibrated_confidence

    def assessed(needed: bool, route: str, reason: str) -> NeedAssessment:
        suffix = ""
        if calibrated_confidence is not None and raw_confidence is not None:
            suffix = (f" [calibrated: {raw_confidence:.2f} -> "
                      f"{calibrated_confidence:.2f}]")
        return NeedAssessment(
            needed=needed, route=route, reasons=(reason + suffix,),
            verdict=verdict, confidence=confidence,
            required_confidence=required, tier=tier,
            raw_confidence=raw_confidence,
            calibrated_confidence=calibrated_confidence)

    if verdict == "conflicted":
        return assessed(True, "human_required",
                        "contradiction: symbolic layer derived both the goal and "
                        "its negation; choosing is consequential and never silent")
    # Competing conclusions must be about the goal's predicate and differ
    # as propositions; confidence-only variants of one fact are not rivals.
    relevant = [fact for fact in alternatives if fact.predicate == predicate]
    distinct = {fact.key for fact in relevant}
    if len(distinct) >= 2:
        margin = ambiguity_margin
        if margin is None:
            ranked = sorted((fact.confidence for fact in relevant), reverse=True)
            margin = ranked[0] - ranked[1] if len(ranked) >= 2 else 0.0
        if margin < AMBIGUITY_MARGIN:
            route = "human_required" if tier >= 2 else "llm_backup"
            return assessed(True, route,
                            f"ambiguity: {len(distinct)} competing conclusions within "
                            f"margin {margin:.2f} (< {AMBIGUITY_MARGIN:.2f}) at tier T{tier}")
    if verdict == "unknown":
        prefix = ("inference truncated by budget; " if result.truncated else "")
        if tier >= 4:
            return assessed(True, "human_required",
                            prefix + "coverage gap at T4: no derivation available; an LLM "
                            "may inform the human but must not decide")
        return assessed(True, "llm_backup",
                        prefix + "coverage gap: goal is unknown from current facts and "
                        "rules; a proposer may supply candidate knowledge or interpretation")
    assert confidence is not None  # proved/refuted always carry a fact
    if confidence < required:
        route = "human_required" if tier >= 3 else "llm_backup"
        return assessed(True, route,
                        f"insufficient confidence: {verdict} at {confidence:.2f} < "
                        f"required {required:.2f} for tier T{tier}")
    return assessed(False, "symbolic_sufficient",
                    f"{verdict} at confidence {confidence:.2f} meets tier T{tier} "
                    f"requirement {required:.2f}; no neural call needed")



def assess_need_for_tier_label(
        result: InferenceResult, predicate: str,
        args: tuple[str, ...] = (), *, effectuation_tier: object,
        alternatives: tuple[Fact, ...] = (),
        ambiguity_margin: float | None = None,
        calibration_bins: Iterable[object] | None = None) -> NeedAssessment:
    """``assess_need`` with the tier taken from an effectuation-tier label.

    The label must be derived by the caller from the effect/policy layer
    (e.g. ``EffectCommitment.effectuation_tier``); a missing or garbled
    label raises ``ValueError`` rather than defaulting to a low tier.
    """
    return assess_need(result, predicate, args,
                       tier=parse_tier_label(effectuation_tier),
                       alternatives=alternatives,
                       ambiguity_margin=ambiguity_margin,
                       calibration_bins=calibration_bins)


def summarize_needs(assessments: Iterable[NeedAssessment]) -> dict[str, object]:
    """Aggregate need assessments into route/verdict/tier tallies and rates.

    This is the friction/spend meter for the escalation policy: run over
    a window of assessments (e.g. shadow-mode logging before any runtime
    wiring) it reports how often each route fired, so escalation cost is
    measured rather than guessed.
    """
    items = list(assessments)
    by_route: dict[str, int] = {}
    by_verdict: dict[str, int] = {}
    by_tier: dict[str, int] = {}
    for item in items:
        by_route[item.route] = by_route.get(item.route, 0) + 1
        by_verdict[item.verdict] = by_verdict.get(item.verdict, 0) + 1
        by_tier[str(item.tier)] = by_tier.get(str(item.tier), 0) + 1
    total = len(items)
    return {
        "total": total,
        "by_route": dict(sorted(by_route.items())),
        "by_verdict": dict(sorted(by_verdict.items())),
        "by_tier": dict(sorted(by_tier.items(), key=lambda kv: int(kv[0]))),
        "llm_backup_rate": round(by_route.get("llm_backup", 0) / total, 4) if total else 0.0,
        "human_required_rate": (
            round(by_route.get("human_required", 0) / total, 4) if total else 0.0),
    }

def explain(result: InferenceResult, predicate: str, args: tuple[str, ...] = (),
            negated: bool = False, *, max_depth: int = 6) -> str:
    """Render the proof tree for one fact — the receipt a decider reads."""
    fact = result.find(predicate, args, negated=negated)
    if fact is None:
        wanted = Fact(predicate, tuple(args), negated=negated).label()
        return f"{wanted}: UNKNOWN (no derivation)"

    lines: list[str] = []

    def render(current: Fact, depth: int, path: frozenset[FactKey]) -> None:
        indent = "  " * depth
        step = result.proofs.get(current.key)
        if step is None:
            lines.append(f"{indent}{current.label()}  [fact source={current.source} "
                         f"confidence={current.confidence:.2f}]")
            return
        lines.append(f"{indent}{current.label()}  [rule:{step.rule_name} "
                     f"confidence={current.confidence:.2f}]")
        if depth >= max_depth:
            lines.append(f"{'  ' * (depth + 1)}… (proof continues beyond depth cap)")
            return
        if current.key in path:
            lines.append(f"{'  ' * (depth + 1)}↺ cycle")
            return
        for antecedent in step.antecedents:
            render(antecedent, depth + 1, path | {current.key})

    render(fact, 0, frozenset())
    return "\n".join(lines)
