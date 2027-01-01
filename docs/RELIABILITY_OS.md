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

## Round 44 — adversarial audit and foundation hardening

Phase 0 for this round re-probed the v1 implementation on live main
(`d0ac3ce`) before changing it. The probes are the before/after record:

| Probe (v1 behaviour) | v1 result | Round-44 result |
|---|---|---|
| Empty mutation set | item `passed`; guardian **approved** | item `skipped` (INCONCLUSIVE); refused |
| Fabricated unsigned PASS item | guardian **approved** | refused (missing provenance signature) |
| `subprocess_suite(())` | returned `True` (zero named tests) | raises `ValueError` at construction |
| Zero-executed suite | could PASS | `executed=0` → skipped item; guardian refuses |
| Implementer == producer | no identity fields existed | signed `producer_id` compared to implementer; refused |
| Tampered evidence/artifact | undetectable | signature / SHA-256 mismatch refused |

### False-PASS elimination (mission item 1)

`TestRunResult(ok, executed, skipped, failures)` is now the suite
contract: counts are parsed from the runner's own summary
(`Ran N tests`, singular included) — never inferred from exit code
alone. Zero executed → INCONCLUSIVE. Legacy boolean callables still
run, but their count is unproven (`executed=None`) and the guardian
refuses their PASS items. `run_verification` also records a `unit`
baseline item, so a later incomplete run cannot erase an earlier
FAIL (worst classification per kind still wins).

### Authenticated provenance (item 2)

`core/evidence_provenance.py` mirrors the Ed25519 pattern already
used for signed release manifests in
`custom_jarvis/update_releases.py`: canonical JSON payload
(sort-keys, compact separators), `key_id` = `evidence-<sha256[:16]>`,
base64 signature, trusted keys only from a local keyring
(`load_trusted_keys`; any problem → trust nothing). Each item's signed
payload carries: evidence/execution IDs, repo, runner identity,
producer claim, exact command, environment fingerprint
(OS/platform/Python), start/end timestamps, exit code, test counts,
and SHA-256 hashes of referenced artifacts. Attestations expire
(default TTL 7 days); future-dated ones are rejected.

Limits, stated precisely: the signing key (`~/.jarvis/
evidence_signing.key`, created `0600`) *is* the runner identity —
whoever holds it can mint valid receipts for that runner, so key
custody is a security boundary with no HSM/rotation story yet.
`producer_id` is a signed claim: the signature proves the runner made
it, not that it is true; independence ultimately depends on distinct
keys held by distinct parties. `evaluate_candidate` keeps a
`require_provenance=False` escape hatch for display-only callers —
the default is fail-closed and the setting should stay that way for
any approval decision.

### Separation of duties (item 3)

The implementer proposes; a verification worker with its own key
retrieves and evaluates; evidence is signed by that worker's runner
identity; the guardian checks producer ≠ implementer, runner trust,
repo, freshness and policy before approving. `Lifecycle` now requires
a named, non-implementer actor to enter `independently_verified` —
a bare transition claims nothing. (The demo's implementer and runner
are distinct identities on one machine; real deployments should use
distinct machines/keys — the mechanism supports it, the demo doesn't
pretend to be it.)

### Sandbox reality (item 4)

Enforced by `core/sandbox.py` + `core/disposable_worker.py` (and
pinned by existing suites plus `tests/test_reliability_sandbox.py`):
scrubbed environment (parent secrets never inherited), Windows Job
Object / POSIX rlimit memory bounds, process limits, timeout kill of
the whole process tree including grandchildren, temp-workspace
disposal even after a child crash (`os._exit`). `subprocess_suite(
use_sandbox=True)` runs verification suites under exactly these
guarantees with proven counts.

**Not enforced, and now test-pinned as a limitation:** there is no
filesystem jail (a sandboxed child can read absolute paths outside
its cwd — `test_sandbox_is_not_a_filesystem_jail_...` asserts this)
and no network restriction. Mutation copies are temp directories,
never described as sandboxes. Adversarial code must still never run
against the owner's real configuration.

### Risk policies (item 5) and intelligent selection (item 6)

`classify_files` maps changed paths deterministically to a category;
`POLICIES` sets required evidence kinds: `doc` (1 proven PASS),
`routine` (mutation+unit), `persistence` (+contract), `security`
(mutation+contract+invariant), `critical` (all four). Missing
capability ⇒ refusal with the missing kind named. `analyze_target`
orders techniques from deterministic signals — category, prior
failure kinds, available capabilities (unavailable rows are flagged,
never silently assumed). Honest gap: whether adaptive selection
*measurably* beats a fixed suite is not yet demonstrated — that needs
accumulated failure-history data, which the evidence store now
collects but has not yet amassed. The invariant tier itself is
deferred per mission instruction, so `security`/`critical` policies
currently refuse everything until an invariant producer exists —
fail-closed by design, not by accident.

### Adversarial acceptance (item 7)

`tests/test_reliability_adversarial.py` (24 tests) demonstrates
refusal for: empty mutation sets, all-skipped/zero-executed suites,
stale commits, fabricated PASS JSON, post-signature tampering,
modified artifacts, invalid signatures, implementer self-verification,
missing security capability, surviving mutants, unrelated-repo
evidence, expired attestations, untrusted runners/keys — plus
corrupted-store quarantine (garbage files and malformed rows land in
`store.rejected`, never become items), round-trip preservation, and
the legitimate independently verified candidate still passing.
