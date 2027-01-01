"""Autonomous Reliability OS: end-to-end vertical-slice demonstration.

Run:  python scripts/reliability_demo.py

Exercises the acceptance flow against the live tree, round-44 hardened:

1. register the target at its exact HEAD SHA;
2. risk-analyse (deterministic signals) and pick the technique ladder;
3. seed a controlled defect in a *disposable copy* only — the running
   tree is never edited — and confirm the verification engine detects
   it (the named tests fail under the mutant, with proven counts);
4. every result is signed by the trusted runner key
   (``~/.jarvis/evidence_signing.key``, created 0600 on first run);
5. the guardian approves only because a *different* identity
   (the implementer) produced nothing here — producer and implementer
   are distinct, signatures verify, evidence is fresh at this SHA;
6. refusal checks: fabricated unsigned PASS and stale evidence are
   both refused with named reasons;
7. preserve the verified lesson and print the classification snapshot.

The sandbox note, honestly: suite subprocesses here use scrubbed
environments, but the mutation copy is a temp directory, not a
filesystem jail.  Exit 0 only if every assertion holds.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.evidence_provenance import EvidenceSigner
from core.reliability import (
    EvidenceItem,
    EvidenceStore,
    Lesson,
    reliability_snapshot,
)
from custom_jarvis.reliability_engine import (
    Target,
    analyze_target,
    evaluate_candidate,
    run_verification,
    subprocess_suite,
)

ROOT = Path(__file__).resolve().parents[1]
SUITE = ("tests.test_e2e_capture",)
MUTANTS = {
    "core/e2e_capture.py": (
        "def record_result(", "def record_result_disabled(",
    ),
}
IMPLEMENTER = "reliability-demo-implementer"
PRODUCER = "reliability-demo-runner"


def head_sha() -> str:
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=False)
    return proc.stdout.strip()


def make_signer() -> EvidenceSigner:
    return EvidenceSigner.from_key_file(
        Path.home() / ".jarvis" / "evidence_signing.key",
        producer_id=PRODUCER)


def guardian_kw(signer: EvidenceSigner) -> dict:
    return {
        "implementer_id": IMPLEMENTER,
        "trusted_keys": {signer.key_id: signer.public_bytes},
        "trusted_runners": {signer.runner_id},
        "expected_repo": "Ultron-Jarvis"}


def step_register(store: EvidenceStore, sha: str,
                  signer: EvidenceSigner) -> Target:
    print(f"[1] target registered: Ultron-Jarvis @ {sha[:12]}")
    item = EvidenceItem(
        kind="registration", subject="Ultron-Jarvis",
        detail={"commit_sha": sha}, status="passed", commit_sha=sha,
        repo="Ultron-Jarvis", counts={"executed": 1, "passed": 1},
        reproducer="scripts/reliability_demo.py step 1")
    item.started_at = time.time()
    item.ended_at = item.started_at
    signer.sign_item(item, producer_id=PRODUCER)
    store.add(item)
    return Target(repo="Ultron-Jarvis", commit_sha=sha,
                  surface=("core/e2e_capture.py",))


def step_analyze(target: Target) -> None:
    plan = analyze_target(
        target, changed_files=["core/e2e_capture.py"],
        capabilities={"mutation", "contract", "unit", "invariant",
                      "integration", "e2e", "property",
                      "fault_injection"})
    print(f"[2] risk plan ({len(plan)} rows, cheap first):")
    for row in plan[:4]:
        print(f"      {row['technique']:<16} cost={row['relative_cost']} "
              f"{row['rationale']}")
    policy_row = plan[-1]
    print(f"      policy: category={policy_row['category']} "
          f"available={policy_row['available']}")


def step_detect(store: EvidenceStore, sha: str,
                signer: EvidenceSigner) -> bool:
    print("[3] seeding controlled defect in a disposable copy...")
    result = run_verification(
        store=store, commit_sha=sha, mutants=MUTANTS,
        run_tests=subprocess_suite(SUITE), tree=ROOT, signer=signer,
        producer_id=PRODUCER)
    for item in result["items"]:
        counts = item.counts.get("executed")
        print(f"      evidence {item.kind}: {item.status} "
              f"(executed={counts}; {item.detail.get('detail', '')})")
    killed = bool(result["killed"])
    verdict = "DETECTED (suite failed under mutant)" if killed else (
        "SURVIVED — VERIFICATION FAILURE")
    print(f"    defect {verdict}")
    return killed


def step_guardian(store: EvidenceStore, sha: str,
                  signer: EvidenceSigner) -> bool:
    print("[4] guardian evaluating the independently produced candidate...")
    print(f"      runner={signer.runner_id} key={signer.key_id}")
    decision = evaluate_candidate(
        sha, store.items(), candidate_id="demo-fix", category="routine",
        **guardian_kw(signer))
    print(f"      {decision['classification']} approved={decision['approved']}")
    for reason in decision["reasons"]:
        print(f"      - {reason}")
    print("[5] refusal checks: fabricated and stale evidence...")
    fake = EvidenceItem(
        kind="mutation", subject="core/e2e_capture.py", status="passed",
        commit_sha=sha, repo="Ultron-Jarvis",
        counts={"executed": 99}, reproducer="demo fabrication")
    fake.ended_at = time.time()
    refused_fake = evaluate_candidate(
        sha, [fake], candidate_id="demo-fake", category="routine",
        **guardian_kw(signer))
    print(f"      fabricated: {refused_fake['classification']} "
          f"approved={refused_fake['approved']}")
    stale = EvidenceItem(
        kind="mutation", subject="core/e2e_capture.py", status="passed",
        commit_sha="0" * 40, repo="Ultron-Jarvis",
        counts={"executed": 99}, reproducer="demo stale fixture")
    signer.sign_item(stale, producer_id=PRODUCER)
    refused_stale = evaluate_candidate(
        sha, [stale], candidate_id="demo-stale", category="routine",
        **guardian_kw(signer))
    print(f"      stale-but-signed: {refused_stale['classification']} "
          f"approved={refused_stale['approved']}")
    return (bool(decision["approved"]) and not refused_fake["approved"]
            and not refused_stale["approved"])


def step_lesson(store: EvidenceStore, sha: str) -> None:
    print("[6] preserving the verified lesson...")
    store.record_lesson(Lesson(
        lesson_id="rel-demo-1",
        failure_signature="e2e_capture.record_result rename",
        root_cause_hint="public evidence API renamed; callers/tests broke",
        regression_test="tests.test_e2e_capture",
        fix_summary="restore def record_result( name in core/e2e_capture.py",
        verdict_status="verified",
        recorded_at=0.0))
    snap = reliability_snapshot(store, commit_sha=sha)
    print(f"      snapshot @ {sha[:12]}: {snap['classification_counts']} "
          f"candidate={snap['candidate_state']} lessons={snap['lessons']} "
          f"rejected={snap['rejected']}")


def main() -> int:
    sha = head_sha()
    if len(sha) != 40:
        print(f"FAIL: could not resolve HEAD SHA (got {sha!r})")
        return 1
    signer = make_signer()
    store = EvidenceStore()
    target = step_register(store, sha, signer)
    step_analyze(target)
    detected = step_detect(store, sha, signer)
    guardian_ok = step_guardian(store, sha, signer)
    if detected and guardian_ok:
        step_lesson(store, sha)
    store_path = Path.home() / ".jarvis" / "reliability_evidence.json"
    saved = store.save(store_path)
    print(f"[7] evidence persisted to {store_path}: {saved}")
    ok = detected and guardian_ok and saved
    print("DEMO RESULT:", "PASS" if ok else "FAIL")
    print("Note: model confidence is never treated as proof; skipped "
          "checks are INCONCLUSIVE; stale or unsigned evidence cannot "
          "approve a candidate.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
