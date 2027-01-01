"""Autonomous Reliability OS: verification engine and candidate guardian.

Round 44 hardening over the v1 demonstration:

- A suite result carries *counts*.  Zero executed tests can never
  produce PASS; an empty mutation set records INCONCLUSIVE evidence;
  a surviving mutant records FAIL.  Legacy boolean ``run_tests``
  callables still work, but their executed-count is unproven (None),
  so the guardian refuses to treat their PASS items as proof.
- Every item ``run_verification`` records can be signed by a trusted
  runner (``core.evidence_provenance``).  The guardian validates
  provenance by default: unsigned, forged, expired, wrong-repo or
  implementer-produced evidence is excluded and named, never counted.
- Approval is risk-policy driven (``POLICIES``): documentation,
  routine, persistence, security and critical categories each require
  explicit evidence kinds.  A missing capability is a refusal.
- ``analyze_target`` uses deterministic signals — changed files,
  failure history, available capabilities — to order techniques.
  AI may suggest; only executed, signed evidence proves.
- Suites can run under the real OS sandbox (``core.sandbox``:
  scrubbed environment, Job Object / rlimit bounds, timeout kill).
  The sandbox is not a filesystem or network jail and is never
  described as one; mutation copies live in temp directories that
  the child could still address by absolute path.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from core.evidence_provenance import (
    DEFAULT_TTL_S,
    environment_fingerprint,
)
from core.reliability import (
    EvidenceItem,
    evaluate_store,
    validate_provenance,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Target:
    repo: str
    commit_sha: str
    surface: tuple = ()           # files/modules in scope


@dataclass(frozen=True)
class TestRunResult:
    """One suite execution with proven counts (None = unproven)."""

    ok: bool
    executed: int | None
    skipped: int = 0
    failures: int = 0
    output_tail: str = ""     # last chars of runner stderr, for diagnosis
    returncode: int | None = None


@dataclass(frozen=True)
class MutationOutcome:
    killed: bool                  # suite failed under the mutant
    inconclusive: bool            # zero tests / nothing seeded
    detail: str
    result: TestRunResult | None = None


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

# Risk policies: explicit evidence kinds per change category.  An
# absent capability refuses; harmless doc changes are not taxed with
# mutation runs, but still need one proven, signed PASS item.
POLICIES = {
    "doc": {"required_kinds": (), "min_fresh_pass": 1},
    "routine": {"required_kinds": ("mutation", "unit"),
                "min_fresh_pass": 2},
    "persistence": {"required_kinds": ("mutation", "unit", "contract"),
                    "min_fresh_pass": 3},
    "security": {"required_kinds": ("mutation", "contract", "invariant"),
                 "min_fresh_pass": 3},
    "critical": {"required_kinds": ("mutation", "contract", "unit",
                                    "invariant"),
                 "min_fresh_pass": 4},
}

_CRITICAL_HINTS = (
    "reliability", "orchestrat", "task_dag", "planner", "sandbox",
    "disposable_worker", "policy", "confirm", "self_change",
    "proof_gate",
)
_SECURITY_HINTS = ("auth", "permission", "grant", "token", "capability")
_PERSISTENCE_HINTS = ("persist", "database", "migration", "ledger",
                      "plan_state", "store")


def policy_for(category: str) -> dict:
    if category not in POLICIES:
        raise ValueError(f"unknown verification category: {category}")
    return POLICIES[category]


def classify_files(files) -> str:
    """Deterministic risk category from changed paths (highest wins)."""
    paths = [str(f).replace("\\", "/") for f in files]
    if not paths:
        return "routine"
    lowered = [p.lower() for p in paths]
    if any(any(h in p for h in _CRITICAL_HINTS) for p in lowered):
        return "critical"
    if any(any(h in p for h in _SECURITY_HINTS) for p in lowered):
        return "security"
    if any(any(h in p for h in _PERSISTENCE_HINTS) for p in lowered):
        return "persistence"
    if all(p.endswith((".md", ".rst", ".txt")) or p.startswith("docs/")
           for p in lowered):
        return "doc"
    return "routine"


def _order_ladder(cat, risk, failure_history):
    ladder = list(TECHNIQUE_LADDER)
    if cat in ("security", "critical") or risk == "high":
        front = ("mutation", "invariant", "contract")
        return ([row for name in front for row in ladder if row[0] == name]
                + [row for row in ladder if row[0] not in front])
    if failure_history:
        hist = [row for row in ladder if row[0] in failure_history]
        return ([ladder[0]]
                + [row for row in hist if row[0] != "mutation"]
                + [row for row in ladder[1:]
                   if row[0] not in failure_history])
    return ladder


def analyze_target(target: Target, *, risk: str = "medium",
                   changed_files=(), failure_history=(),
                   capabilities=None, category: str | None = None) -> list:
    """Risk analysis: the ordered verification plan for one target.

    Deterministic signals only: changed files set the policy category,
    prior failure kinds move up the ladder, and unavailable
    capabilities are flagged instead of silently assumed.
    """
    cat = category or (classify_files(changed_files) if changed_files
                       else "routine")
    policy_for(cat)  # fail loudly on a typo'd category
    ordered = _order_ladder(cat, risk, failure_history)
    plan = []
    for index, (technique, _cost, why) in enumerate(ordered):
        rationale = why
        if technique in failure_history:
            rationale += ("; prior failures recorded for this "
                          "technique")
        available = capabilities is None or technique in capabilities
        if not available:
            rationale += ("; capability unavailable — guardian will "
                          "refuse if this kind is required")
        plan.append({
            "technique": technique,
            "relative_cost": index + 1,
            "rationale": rationale,
            "surface": list(target.surface),
            "available": available,
        })
    required = policy_for(cat)["required_kinds"]
    plan.append({
        "technique": "policy",
        "relative_cost": len(ordered) + 1,
        "rationale": f"category={cat}; required kinds: "
                     f"{', '.join(required) or '(any proven PASS)'}",
        "surface": list(target.surface),
        "available": capabilities is None
        or all(kind in capabilities for kind in required),
        "category": cat,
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


def _normalize(outcome) -> TestRunResult:
    if isinstance(outcome, TestRunResult):
        return outcome
    if isinstance(outcome, bool):
        # Legacy callable: the executed count is unproven (None), so
        # a PASS item built from it is refused by the guardian.
        return TestRunResult(ok=outcome, executed=None)
    raise TypeError(f"run_tests returned unsupported {type(outcome)!r}")


def _counts(result: TestRunResult) -> dict:
    executed = result.executed
    passed = None
    if executed is not None:
        passed = max(executed - result.failures - result.skipped, 0)
    return {"executed": executed, "passed": passed,
            "failed": result.failures, "skipped": result.skipped,
            "blocked": 0}


def run_mutation_check(*, tree: Path, mutants: dict,
                       run_tests) -> MutationOutcome:
    """Run *run_tests* in a disposable copy with mutants seeded.

    ``killed`` means the suite failed under a mutant with a proven
    non-zero executed count.  Zero executed tests is inconclusive,
    never a kill and never a pass.
    """
    if not mutants:
        return MutationOutcome(
            killed=False, inconclusive=True,
            detail="no mutants seeded — absence of evidence")
    tmp = Path(tempfile.mkdtemp(prefix="reliability-mutant-"))
    try:
        copy = tmp / "tree"
        shutil.copytree(tree, copy,
                        ignore=shutil.ignore_patterns(
                            ".git", "__pycache__", ".venv", "venv"))
        applied = apply_mutants(copy, mutants)
        result = _normalize(run_tests(copy))
        if result.executed == 0:
            return MutationOutcome(
                killed=False, inconclusive=True,
                detail=f"{applied} mutant(s) seeded; suite executed "
                       "zero tests — inconclusive",
                result=result)
        killed = not result.ok
        detail = (f"{applied} mutant(s) seeded; tests "
                  f"{'failed (detected)' if killed else 'passed (SURVIVED)'}")
        return MutationOutcome(killed=killed, inconclusive=False,
                               detail=detail, result=result)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _record(store, signer, *, producer_id, repo, execution_id,
            item: EvidenceItem) -> EvidenceItem:
    now = time.time()
    item.repo = item.repo or repo
    item.execution_id = execution_id
    if producer_id:
        item.producer_id = producer_id
    item.recorded_at = item.recorded_at or now
    item.started_at = item.started_at or now
    item.ended_at = item.ended_at or now
    if not item.env_fingerprint:
        item.env_fingerprint = environment_fingerprint()
    if signer is not None:
        signer.sign_item(item)
    return store.add(item)


def run_verification(*, store, commit_sha: str, mutants: dict,
                     run_tests, tree: Path | None = None, signer=None,
                     producer_id: str = "", repo: str = "Ultron-Jarvis",
                     execution_id: str = "") -> dict:
    """Run baseline + mutation tiers and record signed evidence.

    ``run_tests`` takes the tree path and returns a bool (legacy,
    executed-count unproven) or a TestRunResult with proven counts.
    An empty mutant set records skipped (INCONCLUSIVE) mutation
    evidence — it can never produce PASS.
    """
    tree = tree or REPO_ROOT
    execution_id = execution_id or uuid.uuid4().hex
    items = []

    def record(item):
        items.append(_record(store, signer, producer_id=producer_id,
                             repo=repo, execution_id=execution_id,
                             item=item))
        return item

    baseline = _normalize(run_tests(tree))
    if baseline.executed == 0:
        record(EvidenceItem(
            kind="unit", subject="suite-baseline",
            detail={"reason": "suite executed zero tests"},
            status="skipped", commit_sha=commit_sha, counts=_counts(baseline),
            exit_code=0 if baseline.ok else 1,
            reproducer="run_verification baseline"))
        return {"killed": False, "ready": False, "inconclusive": True,
                "items": items}
    unit_status = "passed" if baseline.ok else "failed"
    record(EvidenceItem(
        kind="unit", subject="suite-baseline",
        detail={"executed": baseline.executed},
        status=unit_status, commit_sha=commit_sha, counts=_counts(baseline),
        exit_code=0 if baseline.ok else 1,
        reproducer="run_verification baseline"))
    if not baseline.ok:
        return {"killed": False, "ready": False, "inconclusive": False,
                "items": items}
    if not mutants:
        record(EvidenceItem(
            kind="mutation", subject="(none)",
            detail={"reason": "no mutants seeded — an empty set proves "
                             "nothing"},
            status="skipped", commit_sha=commit_sha,
            counts={"executed": 0, "passed": 0, "failed": 0,
                    "skipped": 0, "blocked": 0},
            exit_code=0,
            reproducer="run_verification: no mutants to seed"))
        return {"killed": False, "ready": False, "inconclusive": True,
                "items": items}
    outcome = run_mutation_check(tree=tree, mutants=mutants,
                                 run_tests=run_tests)
    status = ("skipped" if outcome.inconclusive
              else "passed" if outcome.killed else "failed")
    record(EvidenceItem(
        kind="mutation", subject=", ".join(sorted(mutants)),
        detail={"detail": outcome.detail, "mutants": len(mutants)},
        status=status, commit_sha=commit_sha,
        counts=_counts(outcome.result) if outcome.result else {},
        exit_code=1 if outcome.result and not outcome.result.ok else 0,
        reproducer="custom_jarvis.reliability_engine.run_verification"))
    return {"killed": outcome.killed, "ready": outcome.killed,
            "inconclusive": outcome.inconclusive, "items": items}


def evaluate_candidate(commit_sha: str, items, *, candidate_id: str,
                       category: str = "routine",
                       required_kinds=None,
                       require_provenance: bool = True,
                       implementer_id: str = "", trusted_keys=None,
                       trusted_runners=None, expected_repo: str = "",
                       now: float | None = None,
                       max_age_s: float = DEFAULT_TTL_S) -> dict:
    """Deployment guardian: approve only on proven, independent PASS.

    By default every item must carry a valid signature from a trusted
    runner, name the expected repository, be unexpired, and not be
    produced by the implementer.  Invalid items are excluded and
    named.  Required evidence kinds come from the risk policy.
    This layer evaluates; it never deploys.
    """
    policy = policy_for(category)
    required = (tuple(required_kinds) if required_kinds is not None
                else policy["required_kinds"])
    reasons: list = []
    eval_items = list(items)
    if require_provenance:
        if not trusted_keys:
            reasons.append(
                "no trusted evidence keys configured — unsigned "
                "evidence is not trusted")
            eval_items = []
        else:
            eval_items, prov_reasons = validate_provenance(
                eval_items, expected_repo=expected_repo,
                trusted_keys=trusted_keys, trusted_runners=trusted_runners,
                implementer_id=implementer_id, now=now, max_age_s=max_age_s)
            reasons.extend(prov_reasons)
    evaluation = evaluate_store(eval_items, commit_sha)
    reasons.extend(evaluation["reasons"])
    classification = evaluation["classification"]
    by_kind = evaluation["by_kind"]
    for kind in required:
        if kind not in by_kind:
            reasons.append(
                f"required evidence kind '{kind}' is missing for this "
                f"candidate (untested is not passing)")
        elif by_kind[kind] != "PASS":
            reasons.append(
                f"required evidence kind '{kind}' classified "
                f"{by_kind[kind]}, not PASS")
    fresh_pass = sum(
        1 for item in eval_items
        if item.commit_sha == commit_sha
        and item.classification().value == "PASS")
    if fresh_pass < policy["min_fresh_pass"]:
        reasons.append(
            f"only {fresh_pass} proven PASS item(s) at this commit; "
            f"category '{category}' requires {policy['min_fresh_pass']}")
    approved = (classification == "PASS"
                and all(by_kind.get(k) == "PASS" for k in required)
                and fresh_pass >= policy["min_fresh_pass"])
    if classification == "PASS" and not approved:
        classification = "INCONCLUSIVE"
    return {
        "candidate_id": candidate_id,
        "commit_sha": commit_sha,
        "classification": classification,
        "approved": approved,
        "by_kind": by_kind,
        "category": category,
        "reasons": reasons,
    }


def _parse_unittest_counts(stderr_text: str, returncode: int) -> TestRunResult:
    ran = re.search(r"Ran (\d+) tests?", stderr_text or "")
    if ran:
        executed = int(ran.group(1))
    elif returncode == 0:
        executed = 0
    else:
        # No summary line but a failure: the loader died (e.g. an
        # import-breaking mutant).  Count is unproven, not zero.
        executed = None
    skipped_m = re.search(r"skipped=(\d+)", stderr_text or "")
    failures_m = re.search(r"failures=(\d+)", stderr_text or "")
    errors_m = re.search(r"errors=(\d+)", stderr_text or "")
    failures = int(failures_m.group(1)) if failures_m else 0
    failures += int(errors_m.group(1)) if errors_m else 0
    return TestRunResult(
        ok=returncode == 0, executed=executed,
        skipped=int(skipped_m.group(1)) if skipped_m else 0,
        failures=failures, output_tail=(stderr_text or "")[-600:],
        returncode=returncode)


def subprocess_suite(names: tuple, *, use_sandbox: bool = False,
                     timeout_s: float = 900.0):
    """Build a run_tests callable running named unittest modules.

    Zero names is refused at construction — a suite that runs nothing
    can never become PASS.  With ``use_sandbox=True`` the child runs
    under ``core.sandbox.run_sandboxed`` (scrubbed env, OS resource
    bounds, timeout kill); PYTHONPATH points at the tree being tested.
    """
    if not names:
        raise ValueError(
            "subprocess_suite needs at least one named test — zero "
            "tests can never pass")

    def _run(tree: Path) -> TestRunResult:
        from core.sandbox import run_sandboxed, scrubbed_env

        argv = [sys.executable, "-B", "-m", "unittest", *names]
        # Scrubbed env has no HOME/USERPROFILE: modules that call
        # Path.home() at import (core.e2e_capture does) crash on
        # Windows, where expanduser has no pwd fallback.  Give the
        # child a disposable temp home instead of the real one.
        home = tempfile.mkdtemp(prefix="reliability-home-")
        env = scrubbed_env({"PYTHONPATH": str(tree), "HOME": home,
                            "USERPROFILE": home})
        try:
            if use_sandbox:
                result = run_sandboxed(argv, cwd=str(tree),
                                       timeout_s=timeout_s, env=env,
                                       memory_mb=2048)
                return _parse_unittest_counts(result.stderr,
                                               result.returncode)
            proc = subprocess.run(
                argv, check=False, cwd=tree, capture_output=True,
                text=True, timeout=timeout_s, env=env)
            return _parse_unittest_counts(proc.stderr, proc.returncode)
        finally:
            shutil.rmtree(home, ignore_errors=True)

    return _run
