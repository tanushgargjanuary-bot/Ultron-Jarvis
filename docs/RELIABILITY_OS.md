# Autonomous Reliability OS — assessment, architecture, baseline

This document is the Phase 0/1 record for building the Reliability OS
inside ULTRON. It records what already exists (verified against live
code on `main` @ `0539306`), what was built in the first vertical
slice, and the measured baseline. Notion operating docs were not
readable from the agent connection (`not_shared_with_connection`); this
assessment therefore rests on live-repository evidence, per the mission
instruction that Notion is context, not proof.

## Reuse inventory (existing capability → Reliability OS role)

| Existing component | Role in the Reliability OS |
|---|---|
| `core/e2e_proof.py` + `core/e2e_capture.py` | Per-workflow, per-platform evidence records stamped with exact SHA/platform; atomic JSON store. Reused as the evidence substrate. |
| `scripts/check_mutations.py` | Seeded-mutation mechanism in temp copies (8 mutants over `repair_judgment`/`addon_runtime`). Pattern reused by `run_mutation_check`. |
| `core/sandbox.py`, `custom_jarvis/disposable_worker.py` | Disposable execution environments (Job Object/rlimit, scrubbed env). |
| `custom_jarvis/repair_experiments.py` (`ExperimentLedger`) | Hypothesis → falsifying test → verdict recording, incl. rejections. |
| `custom_jarvis/failure_memory.py` (`RepairCircuitBreaker`) | Recovery/quarantine state machine. |
| `core/opportunity_radar.py`, `core/failures.py`, `core/radar_schedule.py`, `core/route_scorecard.py` | Production observability producers; the UI radar cycle now feeds the recorder (#225). |
| `custom_jarvis/plan_state.py`, `custom_jarvis/task_dag_executor.py` | Durable, resumable orchestration substrate. |
| `core/capability_contract.py` (`validate_call`) | Fail-closed contract tier of the technique ladder. |
| Hub workflows (`remote-dispatch.yml` safe stub, `rollout-standards.yml` dry-run) | Control-plane ingress; remain interfaces only — no deployment from the Reliability OS. |
| Agent-Universal-Devkit (`SHARED-ENGINEERING-BASELINE.md`, playbooks) | Shared standards; Jarvis `AGENTS.md` remains authoritative locally. |

No new repository, task system, permission system, database or vector
store was created. Hub remains the canonical control plane for
tasks/grants/approvals; ULTRON remains the execution layer.

## What round 43 built (vertical slice v1)

- `core/reliability.py` — the central evidence system:
  `EvidenceItem` (kind/subject/detail/status/exact SHA/reproducer),
  four-way `Classification` (PASS/FAIL/BLOCKED/INCONCLUSIVE) with the
  honesty rules encoded: skipped ⇒ INCONCLUSIVE, stale-SHA evidence
  named and excluded, BLOCKED distinct from FAIL, model `confidence`
  stripped before persistence. `EvidenceStore` (atomic JSON via the
  shared `e2e_capture` helper), verified-only `Lesson` preservation,
  and a `Lifecycle` state machine that forbids skipping independent
  verification (`fix_proposed → independently_verified → verified`).
- `custom_jarvis/reliability_engine.py` — risk-based technique ladder
  (mutation → contract → unit → invariant → integration → E2E →
  property → fault injection, cheap first, escalated on high risk);
  `run_mutation_check` (disposable copy, unique-anchor seeding);
  `run_verification`; and `evaluate_candidate`, the deployment
  guardian that *refuses* approval unless fresh evidence at the exact
  candidate SHA classifies PASS with all required kinds present.
- `scripts/reliability_demo.py` — the acceptance walkthrough against
  the live tree: register exact SHA → risk plan → seed a controlled
  defect in a disposable copy → real suite fails (detected) →
  guardian approves the fixed candidate → stale-evidence refusal →
  verified lesson preserved → evidence persisted. Exit 0 only if all
  assertions hold. Demonstrated PASS on `0539306`.
- `tests/test_reliability_engine.py` — 15 tests pinning the honesty
  rules and the slice mechanics.

## Measured baseline (honest: several metrics are INCONCLUSIVE today)

| Metric | Baseline | Source |
|---|---|---|
| CI gate times (`#225`) | fast 52s · Linux 4m23s · Windows 8m44s · browser 31s/56s | GitHub checks |
| Mutation testing | 8 seeded mutants (`check_mutations.py`) + engine tier; no repo-wide mutation score yet | `scripts/check_mutations.py` |
| Defect escape / change failure rate | **INCONCLUSIVE** — no production telemetry collected yet | — |
| MTTD / MTTR | **INCONCLUSIVE** — radar records route degradations; incident timestamps not yet joined to fixes | `core/failures.py` |
| Flakiness / false-positive rate | **INCONCLUSIVE** — needs accumulated run history in the evidence store | — |
| Cost per verified success | **INCONCLUSIVE** — route costs measured (#167) but not yet joined to verification outcomes | `core/route_scorecard.py` |

Targets are deliberately not set until two weeks of evidence-store
history exist; inventing numbers would violate the evidence rules this
system exists to enforce.

## Roadmap (next slices, in order)

1. **Invariant tier**: declare per-module invariants; counterexample
   search via generated inputs. Tested properties are labelled
   "tested", never "proven".
2. **Production Reliability Analyst**: join `failures.py` timestamps to
   evidence-store outcomes → real MTTD/MTTR and escape-rate baselines.
3. **Recovery Engineer**: wire `RepairCircuitBreaker` events into
   evidence items; rollback only with explicit safety checks.
4. **CI matrix reporting**: `reliability_snapshot` output published per
   PR distinguishing passed/failed/skipped/blocked/untested.
5. **Self-improvement loop**: technique-ladder weights adjustable from
   ledger outcomes within approved bounds — never security policy,
   grants, or governance.

## Governance boundaries (unchanged, non-negotiable)

The Reliability OS evaluates and recommends; it does not deploy, does
not modify protected files (`core/policy.py`, `core/confirm.py`,
`core/self_change.py`, `scripts/proof_gate.py`), does not change
permissions/grants, and never runs experiments against real production
— disposable/authorised sandboxes and sanitised replay only. The
implementer of a fix is never its sole approver: the `Lifecycle` state
machine makes that a type-level impossibility, not a guideline.
