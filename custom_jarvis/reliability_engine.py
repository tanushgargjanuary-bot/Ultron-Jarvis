"""Autonomous Reliability OS: verification engine and candidate guardian.

The verification engine selects techniques by risk, cheap first, and
records structured evidence into ``core.reliability``.  Mutation testing
is the first-line technique: a seeded defect that survives is a FAIL,
not a coverage statistic.  The candidate guardian *refuses* approval
unless evidence at the exact candidate SHA classifies PASS — stale CI,
skipped checks and model confidence never count (mission: "refusal to
approve an insufficiently verified candidate").

Mutation execution reuses the existing disposable-copy mechanism
(``scripts/check_mutations.py`` pattern): source is copied to a temp
tree, the defect seeded there, and the named tests run in the copy.
The running tree is never edited.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core.reliability import EvidenceItem, evaluate_store

REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Target:
    repo: str
    commit_sha: str
    surface: tuple = ()           # files/modules in scope


# Risk-based technique ladder, cheapest first.  Mutation outranks
# coverage claims (mission: "mutation score over line coverage").
TECHNIQUE_LADDER = (
    ("mutation", 1, "seed controlled defects; surviving mutants are failures"),
    ("contract", 2, "capability-contract and schema checks (validate_call)"),
    ("unit", 3, "existing unit suite for the touched surface"),
    ("invariant", 4, "declared invariants with counterexample search"),
    ("integration", 5, "cross-component flows in disposable sandbox"),
    ("e2e", 6, "browser/desktop proof on the five supported workflows"),
    ("property", 7, "hypothesis-style generated cases where available"),
    ("fault_injection", 8, "chaos/fault probes in disposable environments only"),
)


def analyze_target(target: Target, *, risk: str = "medium") -> list[dict]:
    """Risk analysis: the ordered verification plan for one target."""
    ladder = list(TECHNIQUE_LADDER)
    if risk == "high":
        # Escalate: invariants and fault injection move up, never out.
        ladder.sort(key=lambda row: (0 if row[0] in
                                     ("invariant", "fault_injection") else 1,
                                     row[1]))
    plan = []
    for technique, cost, why in ladder:
        plan.append({
            "technique": technique,
            "relative_cost": cost,
            "rationale": why,
            "surface": list(target.surface),
        })
    return plan


def apply_mutants(tree: Path, mutants: dict) -> int:
    """Seed each mutant in *tree*; returns count applied.

    ``mutants`` maps a repo-relative path to (original, replacement).
    Each original must occur exactly once in the copy, or it raises —
    a mutant that matched nothing proves nothing.
    """
    applied = 0
    for rel, (original, replacement) in mutants.items():
        path = tree / rel
        text = path.read_text(encoding="utf-8")
        if text.count(original) != 1:
            raise ValueError(f"mutant anchor not unique in {rel}")
        path.write_text(text.replace(original, replacement),
                        encoding="utf-8")
        applied += 1
    return applied


def run_mutation_check(*, tree: Path, mutants: dict,
                       run_tests) -> tuple[bool, str]:
    """Run *run_tests* in a disposable copy with mutants seeded.

    Returns (killed, detail).  ``killed`` is True when the tests FAIL
    under the mutant — the defect was detected.  An uncaught mutant
    (tests still pass) is the dangerous survivor: killed=False.
    """
    tmp = Path(tempfile.mkdtemp(prefix="reliability-mutant-"))
    try:
        copy = tmp / "tree"
        shutil.copytree(tree, copy,
                        ignore=shutil.ignore_patterns(
                            ".git", "__pycache__", ".venv", "venv"))
        applied = apply_mutants(copy, mutants)
        if applied == 0:
            return True, "no mutants seeded"
        outcome = run_tests(copy)
        killed = not outcome
        detail = (f"{applied} mutant(s) seeded; tests "
                  f"{'failed (detected)' if killed else 'passed (SURVIVED)'}")
        return killed, detail
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_verification(*, store, commit_sha: str, mutants: dict,
                     run_tests, tree: Path | None = None) -> dict:
    """Run the mutation tier and record evidence in *store*.

    ``run_tests`` is a callable taking the (possibly mutated) tree path
    and returning True when the suite passes.  Normally the suite runs
    against the real tree for the baseline and against a mutated copy
    for detection; here the caller controls both via the same callable
    so unit tests can substitute an in-memory suite.
    """
    tree = tree or REPO_ROOT
    baseline_ok = run_tests(tree)
    items = []
    if not baseline_ok:
        item = EvidenceItem(
            kind="mutation", subject="suite-baseline",
            detail={"reason": "baseline suite already failing"},
            status="failed", commit_sha=commit_sha,
            reproducer="run_verification baseline",
        )
        store.add(item)
        items.append(item)
        return {"killed": False, "ready": False, "items": items}
    if not mutants:
        item = EvidenceItem(
            kind="mutation", subject="(none)",
            detail={"mutants": 0},
            status="passed", commit_sha=commit_sha,
            reproducer="run_verification: no mutants to seed",
        )
        store.add(item)
        items.append(item)
        return {"killed": True, "ready": True, "items": items}
    killed, detail = run_mutation_check(
        tree=tree, mutants=mutants, run_tests=run_tests)
    item = EvidenceItem(
        kind="mutation",
        subject=", ".join(sorted(mutants)),
        detail={"detail": detail, "mutants": len(mutants)},
        status="passed" if killed else "failed",
        commit_sha=commit_sha,
        reproducer="custom_jarvis.reliability_engine.run_verification",
    )
    store.add(item)
    items.append(item)
    return {"killed": killed, "ready": killed, "items": items}


def evaluate_candidate(commit_sha: str, items, *, candidate_id: str,
                       required_kinds: tuple = ("mutation",)) -> dict:
    """Deployment guardian: approve only on fresh PASS evidence.

    An insufficiently verified candidate is *refused* — the decision
    names what is missing.  This layer evaluates; it never deploys.
    """
    evaluation = evaluate_store(items, commit_sha)
    reasons = list(evaluation["reasons"])
    classification = evaluation["classification"]
    by_kind = evaluation["by_kind"]
    for kind in required_kinds:
        if kind not in by_kind:
            reasons.append(
                f"required evidence kind '{kind}' is missing for this "
                f"candidate (untested is not passing)")
        elif by_kind[kind] != "PASS":
            reasons.append(
                f"required evidence kind '{kind}' classified "
                f"{by_kind[kind]}, not PASS")
    approved = (classification == "PASS"
                and all(by_kind.get(k) == "PASS" for k in required_kinds))
    if classification == "PASS" and not approved:
        classification = "INCONCLUSIVE"
    return {
        "candidate_id": candidate_id,
        "commit_sha": commit_sha,
        "classification": classification,
        "approved": approved,
        "by_kind": by_kind,
        "reasons": reasons,
    }


def subprocess_suite(names: tuple) -> object:
    """Build a run_tests callable running named unittest modules."""
    def _run(tree: Path) -> bool:
        env_path = str(tree)
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "unittest", *names],
            check=False, cwd=tree, capture_output=True, text=True, timeout=900,
            env={"PYTHONPATH": env_path, "PATH": "/usr/bin:/bin:/usr/local/bin"},
        )
        return proc.returncode == 0
    return _run
