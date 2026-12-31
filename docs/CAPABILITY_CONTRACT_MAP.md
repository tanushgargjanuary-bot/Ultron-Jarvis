# Capability contract map — issue #162 (measured 2026-12-30)

The question #162 asks: does every execution path enforce the same
validated capability contract, or can a tool be safe in voice mode and
silently less safe in planner mode? Measured answer today: **the
paths diverge, and the vocabularies barely overlap.** The contract
core that closes this (`core/capability_contract.py`) and the
authorization envelope (`core/auth_context.py`) landed in round 34;
enforcement inside the planner loop and the task-DAG executor
(`custom_jarvis/task_dag.py`, #163) are the next slices. This map is
the baseline they are measured against.

## Execution paths as they are

**Voice / main path**
model declaration → `core/custom_gate.dispatch` / `dispatch_batch`
(freeze args, `policy.decide` via `_decide`, human confirmation for
guarded/sensor) → approved call → `main._execute_tool_approved` →
`core/tool_gateway.ToolGateway.dispatch` (inline handlers registered
by `main._build_gateway`, action registry, plugins, MCP; always an
`ExecutionContext` with args digest, timeout, outcome contract) →
result + postcondition evidence.

**Planner path**
brain plan → `custom_jarvis/planner.py` step loop →
`ToolRegistry.execute` (`custom_jarvis/tools.py`) directly. No
gateway, no `policy.decide`, no `ExecutionContext`; safety metadata
(read-only, idempotent) does not exist on its tool definitions, and
only the timeout-outcome rule from round 32 (draft stack) keeps a
timed-out mutating tool from being blindly retried.

**Catalogue**
`core/tool_catalog.build()` inventories inline (parsed from main.py),
action, plugin and bridge entries for display/discovery. It carries
name/kind/summary only — no argument schemas, no safety flags.

## Measured divergence (2026-12-30, this tree)

Building contracts from both existing sources
(`contracts_from_catalog` + `contracts_from_registry`, see
`tests/test_capability_contract.py::test_real_sources_build_and_compare`):

| Source | Capabilities |
|---|---|
| tool catalog | 59 |
| planner registry | 20 |
| shared names | **1** |

Planner-only names include `execute_command`, `gui_click`,
`find_files`, `click_at`; catalog-only names include the `bridge:*`
external integrations and most action tools. In other words the two
surfaces are not two views of one capability set — they are two
different sets that share a label format. Any contract that only
wraps one side leaves the other's tools unenforced.

## What round 34 landed

- `core/capability_contract.py` — `CapabilityContract` (name, kind,
  required args, read-only/idempotent as `True/False/None` with None =
  unknown = never safe), builders from both existing sources,
  `parity_report` (the table above, as a test-pinned computation),
  and fail-closed `validate_call`.
- `core/auth_context.py` — the immutable authorization envelope
  (#164): task + operation, principal, capability + action, resource
  scope, approved-args digest (via `compute_args_digest`), approval
  receipt, expiry, policy version; in-process issue/revoke/validate
  with fail-closed reasons. Model-supplied arguments cannot forge it.
- `custom_jarvis/task_dag.py` — #163's graph core: `TaskNode`
  (dependencies, exclusive resources, postcondition label,
  idempotency, retry budget), `validate_dag` (duplicates, dangling
  deps, cycles, same-level resource conflicts), and `levels()` for
  parallel-safe batches. Checkpointing stays in the existing
  `custom_jarvis/plan_state.py`.

## What round 35 landed (2026-12-30)

- **Planner-loop enforcement (#162).** `AutonomousPlanner` builds
  contracts from the registry rows it already lists, enriches
  read-only from `ControlledRegistry.READ_ONLY` (the set that already
  gates approvals; everything else stays unknown), and runs
  `validate_call` before every `ToolRegistry.execute`. Unknown tools
  and missing required arguments are refused before any handler runs
  and travel the ordinary reflection path (`tests/
  test_planner_contract_enforcement.py`).
- **Gate-issued envelopes (#164).** `core/custom_gate.run_approved`
  mints an `AuthorizationContext` (task `voice:<call id>`, principal
  owner, tier as action, receipt-linked, receipt-TTL expiry) onto the
  frozen call as `_auth_context` and validates it before the handler
  runs. Routine calls mint nothing (`tests/test_gate_auth_context.py`).
- **DAG executor (#163).** `custom_jarvis/task_dag_executor.py` runs
  validated graphs level by level through an injected `run_tool`:
  failed/unverified/timed-out dependencies block dependents; retries
  and timeout-retries only for known-idempotent nodes (#148 rule at
  graph level); optional contract + auth pre-flight per node;
  postcondition verification gates "completed"; `completed=`
  checkpoints resume without re-running finished work
  (`tests/test_task_dag_executor.py`).

## What round 36 landed (2026-12-30)

- **Gateway routing available (#162).**
  `custom_jarvis/planner_gateway.GatewayPlannerTools` wraps any
  registry in the same ToolResult surface while dispatching through
  `core.tool_gateway` (ExecutionContext digest, timeout, audit,
  telemetry); the registry's ToolResult is stashed by correlation id
  so planner metadata survives the gateway's text outcome.
  `AutonomousPlanner(route_through_gateway=True)` opts in; the default
  still executes directly. Delegated attributes (engine, on_approval)
  keep `ControlledRegistry` approval behaviour intact.
- **Live route recording (#167).** `RoutedLLM.chat` reports one
  `RouteOutcome` per attempt via its `on_outcome` hook (completed,
  latency, tokens from provider usage events); main wires it to the
  bounded `core.route_scorecard.LIVE_RECORDER`. Chat never claims
  "verified" — `RouteRecorder.mark_verified` is the only path, for
  whoever checks a result independently.
- **Radar producers (#172).** `core/radar_producers.py`: repeated
  tool failures in a window, degraded measured routes (scorecard
  stats in), and stale PRs — pure functions feeding `Radar.ingest`.

## What round 37 landed (2026-12-30)

- **Gateway routing is now the service default (#162).**
  `custom_jarvis/service.py` constructs its planner with
  `route_through_gateway=True`; the planner class default stays
  opt-in for other constructors. The green `test_metacog_service`
  suite (real planner executions through the service) is the soak
  evidence at this seam.
- **Envelope carriage (#164).** `ExecutionContext` carries
  `authorization_context`; `main._execute_tool_approved` forwards the
  frozen call's `_auth_context` into both the context and the handler
  `action_ctx`. Handlers can now prove task-bound authorization
  without a second approval surface.
- **Planner consumes the DAG executor (#163).**
  `AutonomousPlanner.execute_dag` runs validated `TaskNode` graphs
  through its own registry with the same contract pre-flight
  (shared `_contracts` helper), `completed=` resume, and
  postcondition verification from the tool result's verified marker.
- **Verified marking (#167).** `RouteOutcome.recorded_at` plus
  `RouteRecorder.mark_verified_window`: when the planner's goal
  check verifies a plan, the conversation attempts recorded during
  that run's span are credited verified. The service passes the live
  recorder into its planner.

## Remaining for #162/#163/#164

1. Flip the planner class default for non-service constructors, or
   prove contract equivalence at every remaining seam (schema
   validation, policy decision, approval evidence, verifier).
2. Consume `_auth_context` inside gateway/planner handlers; persist
   nothing — PAI/Hub stays the authority of record.
3. Have the planner consume `task_dag_executor` directly and convert
   its checkpoints into `plan_state` rows; goal verification via
   `custom_jarvis/goal_verifier.py`.

## Round 38: radar persistence, task inbox, E2E proof accounting, voice wiring

- **Radar persistence (#172).** `core/opportunity_radar.py` gains
  atomic `save_radar`/`load_radar` (temp sibling then replace, capped
  at `MAX_STORED_FINDINGS` by score) and `Finding.to_dict`/
  `from_dict` with malformed rows skipped, never fatal. A restart no
  longer re-surfaces every known finding as new: dedupe memory
  (count, first/last seen, sources) survives the round trip.
- **Task inbox view-model (#173).** `core/task_inbox.py` is the thin,
  Qt-free view-model the HUD subscribes to: UI states are exactly the
  runtime vocabulary (unknown states rejected, never guessed),
  `cancelling` is distinct from `cancelled`, `completed-unverified`
  vs `completed-verified` split honestly from `DagResult` + goal
  verification, evidence refs carried without secrets, bounded and
  atomically persisted. No task authority lives here — rendering and
  worker→Qt relay stay in `ui.py`.
- **E2E proof accounting (#174).** `core/e2e_proof.py` defines the
  ten required workflows and judges recorded evidence per workflow ×
  platform at one exact commit: proven / failed / stale /
  wrong-commit / missing, worst-record-wins; `supported_claims()`
  returns only what the evidence backs. No claim is made that the
  workflows have run on owner hardware — capturing that evidence is
  the CI/owner proof runs' job.
- **Voice-turn engine wiring (#168).** `PipelineEngine` now drives
  `VoiceTurnController`: generations begin/think/speak under it,
  audio chunks are generation-stamped at the emit gate (stale chunks
  dropped and counted), and `interrupt()` delegates to the
  controller — playback stops via the TTS `stop()` and the old
  generation task is cancelled. `barge_in` stays `False`:
  speech-over-playback detection is still not wired or proven, and
  no hardware latency is claimed from mock timings.
- **Protected `scripts/proof_gate.py` untouched.** The #174 gate
  consumes `core/e2e_proof.py` only via an owner-applied proposal
  hunk, like the other protected-path proposals.

## Enforcement on every path (2026-12-31)

- **Planner loops through the gateway by default (#162).**
  `AutonomousPlanner(route_through_gateway=True)` is now the class
  default, so planner steps execute via `core.tool_gateway`
  (ExecutionContext, args digest, timeout, audit) behind the same
  ToolResult surface. The planner-loop contract pre-flight
  (`validate_call`) still runs first.
- **Gateway re-validates authorization at dispatch (#164).**
  `ToolGateway(auth_validator=...)` refuses dispatch when a presented
  `AuthorizationContext` does not validate for that
  capability/action/args — checked before the handler runs, before
  any outcome telemetry. With a validator injected, presenting a
  context that is absent from the registry is refused outright.
  `main._build_gateway` wires `core.custom_gate.validate_auth_context`.
- **DAG nodes are authorized per node (#164).** `execute_dag` passes
  the planner-owned `AuthRegistry` to `DagExecutor`, which
  mints+validates a context bound to (tool, args) before every node;
  revocation by task refuses the node before its tool runs.
- **Every capability source now builds contracts (#162).**
  `contracts_from_mcp` covers MCP declarations (kind `mcp`, required
  args knowable, safety flags unknown). `contracts_by_source` groups
  all six kinds (inline/action/plugin/bridge from the catalog,
  registry, mcp); `source_coverage` measures per-source poverty —
  counts, required-args declared, safety flags known, verifiers set —
  and `name_collisions` surfaces names claimed by more than one
  source. Unknown remains unknown everywhere: coverage numbers make
  the gaps visible instead of papering over them.
