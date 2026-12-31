"""Autonomous Reliability OS: end-to-end vertical-slice demonstration.

Run:  python scripts/reliability_demo.py

Exercises the mission's acceptance flow against the live tree:

1. register the target at its exact HEAD SHA;
2. risk-analyse and pick the technique ladder (mutation first);
3. seed a controlled defect in a *disposable copy* only — the running
   tree is never edited — and confirm the verification engine detects
   it (the named tests fail under the mutant);
4. record structured, reproducible evidence at that SHA;
5. evaluate the fixed candidate with the independent guardian;
6. demonstrate refusal: stale evidence alone is refused approval;
7. preserve the verified lesson and print the four-way classification
   snapshot (PASS / FAIL / BLOCKED / INCONCLUSIVE are never conflated).

Exit 0 only if every step's assertion holds.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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


def head_sha() -> str:
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                          capture_output=True, text=True, check=False)
    return proc.stdout.strip()


def step_register(store: EvidenceStore, sha: str) -> Target:
    print(f"[1] target registered: Ultron-Jarvis @ {sha[:12]}")
    store.add(EvidenceItem(
        kind="registration", subject="Ultron-Jarvis",
        detail={"commit_sha": sha}, status="passed", commit_sha=sha,
        recorded_at=0.0,
        reproducer="scripts/reliability_demo.py step 1"))
    return Target(repo="Ultron-Jarvis", commit_sha=sha,
                  surface=("core/e2e_capture.py",))


def step_analyze(target: Target) -> None:
    plan = analyze_target(target)
    print(f"[2] risk plan ({len(plan)} techniques, cheap first):")
    for row in plan[:4]:
        print(f"      {row['technique']:<16} cost={row['relative_cost']} "
              f"{row['rationale']}")


def step_detect(store: EvidenceStore, sha: str, tmp: Path) -> bool:
    print("[3] seeding controlled defect in a disposable copy...")
    result = run_verification(
        store=store, commit_sha=sha, mutants=MUTANTS,
        run_tests=subprocess_suite(SUITE), tree=ROOT)
    for item in result["items"]:
        print(f"      evidence {item.kind}: {item.status} "
              f"({item.detail.get('detail', '')})")
    killed = bool(result["killed"])
    verdict = "DETECTED (suite failed under mutant)" if killed else (
        "SURVIVED — VERIFICATION FAILURE")
    print(f"    defect {verdict}")
    return killed


def step_guardian(store: EvidenceStore, sha: str) -> bool:
    print("[4] independent guardian evaluating the fixed candidate...")
    decision = evaluate_candidate(sha, store.items(), candidate_id="demo-fix")
    print(f"      {decision['classification']} approved={decision['approved']}")
    for reason in decision["reasons"]:
        print(f"      - {reason}")
    print("[5] refusal check: stale evidence alone must be refused...")
    stale = EvidenceItem(
        kind="mutation", subject="core/e2e_capture.py",
        detail={"detail": "old run"}, status="passed",
        commit_sha="0" * 40, reproducer="demo stale fixture")
    refusal = evaluate_candidate(sha, [stale], candidate_id="demo-stale")
    print(f"      {refusal['classification']} approved={refusal['approved']}")
    return bool(decision["approved"]) and not refusal["approved"]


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
          f"candidate={snap['candidate_state']} lessons={snap['lessons']}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="reliability-demo-"))
    sha = head_sha()
    if len(sha) != 40:
        print(f"FAIL: could not resolve HEAD SHA (got {sha!r})")
        return 1
    store = EvidenceStore()
    target = step_register(store, sha)
    step_analyze(target)
    detected = step_detect(store, sha, tmp)
    guardian_ok = step_guardian(store, sha)
    if detected and guardian_ok:
        step_lesson(store, sha)
    store_path = Path.home() / ".jarvis" / "reliability_evidence.json"
    saved = store.save(store_path)
    print(f"[7] evidence persisted to {store_path}: {saved}")
    ok = detected and guardian_ok and saved
    print("DEMO RESULT:", "PASS" if ok else "FAIL")
    print("Note: model confidence is never treated as proof; skipped "
          "checks are INCONCLUSIVE; stale evidence cannot approve a "
          "newer commit.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
