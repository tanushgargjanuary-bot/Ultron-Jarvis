"""Evidence-driven repair experiments: propose, falsify, then judge (#171).

"Self-improving" is meaningless if the agent rewrites code it dislikes
and trusts its own test run. The existing loop pieces (failure memory,
hot repair, planner post-mortems, five-stage self-change with owner
confirmation) stay where they are; this module is the judgment core
they did not have:

* an Experiment states its hypothesis, the expected outcome, the test
  that would FALSIFY it, the blast radius, and the source evidence
  (exact failure/event, never model consensus promoted to fact);
* evaluate_experiment is a pure gate: no evidence, no falsifying test,
  a guardrail regression (safety/task-success/compatibility metrics
  may not silently worsen for a win elsewhere), or no measured
  improvement at all -> rejected, with reasons;
* accepted means "may proceed to the existing self-change stages",
  never "applied": protected-file rules and owner confirmations in
  core/self_change.py still decide, and this module touches neither;
* the ledger records accepted AND rejected experiments alike — failed
  hypotheses are evidence too, and playbooks promote only from
  repeatable accepted outcomes recorded here.

Metric direction is explicit (-directions: "lower" or "higher" is
better, default lower) because latency and success-rate must never
share an implicit assumption.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Experiment:
    """One candidate improvement, stated before it is measured."""

    experiment_id: str
    hypothesis: str
    expected_outcome: str
    falsifying_test: str          # the named test that would prove it wrong
    source_evidence: str          # exact failure/event this answers (never inference)
    blast_radius: str = "local"
    baseline: dict = field(default_factory=dict)    # metric -> measured value
    candidate: dict = field(default_factory=dict)   # metric -> measured value
    guardrails: tuple = ()        # metrics that must not regress
    tolerance: dict = field(default_factory=dict)   # metric -> allowed worsening


@dataclass(frozen=True)
class ExperimentVerdict:
    experiment_id: str
    accepted: bool
    reasons: tuple = ()

    def to_dict(self) -> dict:
        return {"experiment_id": self.experiment_id,
                "accepted": self.accepted,
                "reasons": list(self.reasons)}


def _improved(metric: str, before: float, after: float, directions: dict) -> bool:
    if directions.get(metric, "lower") == "higher":
        return after > before
    return after < before


def _regressed(metric: str, before: float, after: float, directions: dict,
               tolerance: dict) -> bool:
    allowed = float(tolerance.get(metric, 0.0) or 0.0)
    if directions.get(metric, "lower") == "higher":
        return after < before - allowed
    return after > before + allowed


def _structure_reasons(exp: Experiment) -> list[str]:
    """Why an experiment is not yet judgeable on its merits, if anything."""
    reasons = []
    if not str(exp.source_evidence or "").strip():
        reasons.append("no source evidence: inference is not evidence")
    if not str(exp.falsifying_test or "").strip():
        reasons.append("no falsifying test named")
    if not str(exp.hypothesis or "").strip():
        reasons.append("no hypothesis stated")
    return reasons


def _guardrail_regressions(exp: Experiment, directions: dict) -> list[str]:
    return [
        metric for metric in exp.guardrails
        if metric in exp.baseline and metric in exp.candidate
        and _regressed(metric, float(exp.baseline[metric]),
                       float(exp.candidate[metric]), directions, exp.tolerance)
    ]


def _improvements(exp: Experiment, directions: dict) -> list[str]:
    return [
        metric for metric in exp.baseline
        if metric in exp.candidate
        and _improved(metric, float(exp.baseline[metric]),
                      float(exp.candidate[metric]), directions)
    ]


def evaluate_experiment(exp: Experiment, *, directions: dict | None = None) -> ExperimentVerdict:
    """Judge one measured experiment. Pure; fail-closed on missing parts."""
    directions = directions or {}
    reasons = _structure_reasons(exp)
    if reasons:
        return ExperimentVerdict(exp.experiment_id, False, tuple(reasons))
    regressions = _guardrail_regressions(exp, directions)
    if regressions:
        return ExperimentVerdict(
            exp.experiment_id, False,
            tuple(f"guardrail regressed: {m}" for m in regressions))
    improvements = _improvements(exp, directions)
    if not improvements:
        return ExperimentVerdict(exp.experiment_id, False,
                                 ("no measured improvement over baseline",))
    return ExperimentVerdict(exp.experiment_id, True,
                             tuple(f"improved: {m}" for m in improvements))


class ExperimentLedger:
    """Append-only record of judged experiments, accepted and rejected."""

    def __init__(self) -> None:
        self._records: list[dict] = []

    def record(self, exp: Experiment, verdict: ExperimentVerdict) -> dict:
        entry = {
            "experiment_id": exp.experiment_id,
            "hypothesis": exp.hypothesis,
            "expected_outcome": exp.expected_outcome,
            "falsifying_test": exp.falsifying_test,
            "source_evidence": exp.source_evidence,
            "blast_radius": exp.blast_radius,
            "baseline": dict(exp.baseline),
            "candidate": dict(exp.candidate),
            "guardrails": list(exp.guardrails),
            "tolerance": dict(exp.tolerance),
            "verdict": verdict.to_dict(),
        }
        self._records.append(entry)
        return entry

    def judge_and_record(self, exp: Experiment, *,
                         directions: dict | None = None) -> ExperimentVerdict:
        verdict = evaluate_experiment(exp, directions=directions)
        self.record(exp, verdict)
        return verdict

    def records(self) -> list[dict]:
        return [dict(row) for row in self._records]

    def summary(self) -> dict:
        accepted = sum(1 for row in self._records if row["verdict"]["accepted"])
        return {"total": len(self._records), "accepted": accepted,
                "rejected": len(self._records) - accepted}

    def to_dict(self) -> dict:
        return {"records": self.records()}

    @classmethod
    def from_dict(cls, data) -> "ExperimentLedger":
        ledger = cls()
        if isinstance(data, dict):
            for row in data.get("records") or []:
                if isinstance(row, dict) and "experiment_id" in row:
                    ledger._records.append(row)
        return ledger
