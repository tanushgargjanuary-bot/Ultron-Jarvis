# Documentation map

Ultron's source is split by responsibility. This page groups guides by task; the long-form reference guides live in `docs/reference/`, while small root pointers preserve older links and packaging paths.

## Start here

| Read | For | Answers |
|---|---|---|
| [`../README.md`](../README.md) | Everyone | What Ultron does, setup, privacy, and supported capabilities |
| [`STRUCTURE.md`](STRUCTURE.md) | Contributors | Repository map, package responsibilities, and paths that must stay stable |
| [`specifications/SYSTEM_OVERVIEW.md`](specifications/SYSTEM_OVERVIEW.md) | New agents | Canonical current handoff: product scope, repository state, evidence, known limits, and next actions |
| [`../WORKING-PHILOSOPHY.md`](../WORKING-PHILOSOPHY.md) | Contributors | Evidence-first work, debugging, and contribution process |
| [`../GLOSSARY.md`](../GLOSSARY.md) | Everyone | The words we use, each defined once, in plain words |
| [`../AGENTS.md`](../AGENTS.md) | Coding agents | Hard coding, threading, plugin, and safety rules |
| [`AGENT_WORKSPACE.md`](AGENT_WORKSPACE.md) | Agents resuming work | How to inspect commits, branch differences, and local edits |
| [`AGY_CLI.md`](AGY_CLI.md) | Owner using Antigravity CLI | Start ULTRON in the terminal, resume from repository memory, and review changes |
| [`AES-ADOPTION.md`](AES-ADOPTION.md) | Coding agents | AES task scoping, protected paths, evidence, and integration boundaries |
| [`.agents/skills/ultron-session-handoff/SKILL.md`](../.agents/skills/ultron-session-handoff/SKILL.md) | Coding agents | Mandatory task closeout; available as `/ultron-session-handoff` in Antigravity CLI |
| [`AGENT_PLAYBOOK.md`](AGENT_PLAYBOOK.md) | Coding agents | Safe task planning, implementation, testing, and reporting |
| [`AGENT_MAINTENANCE.md`](AGENT_MAINTENANCE.md) | Every agent | Mandatory documentation, durable handoffs, safe cleanup, and structure rules |
| [`AGENT_NOTION.md`](AGENT_NOTION.md) | Every agent | How to write a Notion page another agent can use in ten seconds |
| [`LOCAL_MODEL.md`](LOCAL_MODEL.md) | Owner, agent | Which local model this machine can run, and the four commands that set it up |
| [`CAPABILITY_AWARENESS.md`](CAPABILITY_AWARENESS.md) | Owner, agent | The capability guide and the GitHub scout, what is tested, and what is not |
| [`ECOSYSTEM.md`](ECOSYSTEM.md) | Owner, agent | Native, adaptor or knowledge: which outside project becomes part of Ultron, and the rule |
| [`../ARCHITECTURE.md`](../ARCHITECTURE.md) | Developers | System layers, one request end-to-end, and extension points |
| [`../DECISIONS.md`](../DECISIONS.md) | Anyone proposing a change | Owner decisions and where they are enforced |
| [`../GATEKEEPERS.md`](../GATEKEEPERS.md) | Anyone making a claim | What is proven, partial, missing, or machine-dependent |
| [`SUPPORT_MATRIX.md`](SUPPORT_MATRIX.md) | Anyone saying "runs on X" | OS × Python × capability proof status (issue #159) |
| [`SANDBOX_AUDIT.md`](SANDBOX_AUDIT.md) | Anyone saying "sandboxed" | What resource limits do and do not isolate (issue #153) |
| [`WORKER_INVENTORY.md`](WORKER_INVENTORY.md) | Anyone stopping the app | Every worker's owner and shutdown proof (issue #155) |
| [`../CHANGELOG.md`](../CHANGELOG.md) | Everyone | Release history and notable changes by build |
| [`../CONTRIBUTING.md`](../CONTRIBUTING.md) | Contributors | How to propose and land a change |
| [`../SECURITY.md`](../SECURITY.md) | Anyone | How to report a security problem responsibly |

**Recommended order for a code change:** workspace report → working philosophy → agent rules → decisions → architecture → target module and tests → relevant gatekeepers.

## Product and capability guides

| Guide | Subject |
|---|---|
| [`CAPABILITIES.md`](CAPABILITIES.md) | Candidate capabilities that are designed but not necessarily built |
| [`CAPABILITY_MATRIX.md`](CAPABILITY_MATRIX.md) | Capability inventory audited against `main` at a dated baseline; an inventory, not a working-claims list |
| [`LOCAL_MODEL_DISCOVERY.md`](LOCAL_MODEL_DISCOVERY.md) | Local model inventory: bounded loopback probes of model servers and caches |
| [`SKILLS.md`](SKILLS.md) | Skill recipes, the written `skills/*/SKILL.md` layer, bounded learning, and extension limits |
| [`META_TOOL_RADAR.md`](META_TOOL_RADAR.md) | Evidence-led detection and approval-gated construction of reusable meta-tool recipes |
| [`TOOL_SUGGESTIONS.md`](TOOL_SUGGESTIONS.md) | Tools considered, accepted, or refused, with reasons |
| [`CURRICULUM.md`](CURRICULUM.md) | Subjects, syllabus sources, units, and reading paths |
| [`MENTAL.md`](MENTAL.md) | Curriculum topics implemented as algorithms and their code locations |
| [`TRIGGERS.md`](TRIGGERS.md) | When tools should be selected and how usage is measured |
| [`PHILOSOPHY.md`](PHILOSOPHY.md) | Assistant styles, methods, and boundaries |
| [`PROMPT.md`](PROMPT.md) | User-readable system prompt and its guarded editing path |

## Licensing and third-party provenance

| Record | Subject |
|---|---|
| [`../LICENSE`](../LICENSE) | ULTRON/MARK-LVI project licence (CC BY-NC 4.0) |
| [`../licenses/THIRD_PARTY_NOTICES.md`](../licenses/THIRD_PARTY_NOTICES.md) | Third-party components and separate licence boundaries |
| [`../licenses/MEDIAPIPE-LICENSE.txt`](../licenses/MEDIAPIPE-LICENSE.txt) | MediaPipe licence bundle for the canonical face geometry |

## Reliability, safety, and operations

| Guide | Subject |
|---|---|
| [`CONNECTION.md`](CONNECTION.md) | Provider errors, tool-schema faults, and reconnect diagnosis |
| [`CRASHES.md`](CRASHES.md) | Crash records, redaction, and repair evidence |
| [`HEALTH_CENTER.md`](HEALTH_CENTER.md) | Persistent detected-issue notices, ignore/dismiss controls, and background repair proposals |
| [`SELF-CHANGE.md`](SELF-CHANGE.md) | Guarded source-change process and protected referee files |
| [`UPDATE_ARCHITECTURE.md`](UPDATE_ARCHITECTURE.md) | Owner-canary releases, signed updates, and no-shutdown worker handoff design |
| [`specifications/AUTONOMOUS_EVOLUTION_SPEC.md`](specifications/AUTONOMOUS_EVOLUTION_SPEC.md) | Autonomous self-evolution, blue/green hot swapping, canary sandbox, and referee integrity architecture |
| [`FREEZE_WATCH.md`](FREEZE_WATCH.md) | The Rust helper's first job: a setting that is off until you switch it on, what it notes when Ultron stops answering, how to get the program, and what is tested |
| [`HYBRID_RUST_PYTHON_SPEC.md`](HYBRID_RUST_PYTHON_SPEC.md) | Phase 1 hybrid Rust daemon, Named Pipe IPC, and shared memory ring specification |
| [`INSTALL.md`](INSTALL.md) | Installation, setup, and troubleshooting |
| [`SIDECAR.md`](SIDECAR.md) | Go watcher responsibilities, build, and fallback behavior |
| [`SPACE.md`](SPACE.md) | Why there is no size budget; keep generated output and machine state out of Git |

## Engineering evidence and decisions

| Guide | Subject |
|---|---|
| [`MAP.md`](MAP.md) | Generated module/test map; regenerate with `python scripts/map.py --write` |
| [`USAGE_AND_COST.md`](USAGE_AND_COST.md) | Provider quota ledger, owner-supplied model prices, daily estimates, and warning boundaries |
| [`PERFORMANCE.md`](PERFORMANCE.md) | Measured launch, turn, audio, and connection performance |
| [`LANGUAGE_DECISION.md`](LANGUAGE_DECISION.md) | Why the current implementation language is retained |
| [`LANGUAGE_MATRIX.md`](LANGUAGE_MATRIX.md) | Language comparison and measured selection rationale |
| [`BRANCH_REVIEW.md`](BRANCH_REVIEW.md) | Dated branch audits, selected work, and rejected candidates |
| [`UPSTREAM_RESEARCH.md`](UPSTREAM_RESEARCH.md) | FatihMakes MARK/JARVIS repositories, source comparison, issues/PRs, reuse decisions, and licence controls |
| [`UPSTREAM_SYNC.md`](UPSTREAM_SYNC.md) | How ULTRON follows new Mark releases: the read-only check, the scheduled report, the pin and the ledger, what stays out, and how to take a slice in and roll it back |
| [`BRANCH_ARCHIVE.md`](BRANCH_ARCHIVE.md) | Exact archived branch tips, cleanup rules, and restore commands |
| [`TEST_AUTOMATION.md`](TEST_AUTOMATION.md) | Fast checks on every branch update, full Linux/Windows regression gates, local commands, and edge-case coverage |
| [`CODE_REVIEW.md`](CODE_REVIEW.md) | CI, Reviewdog/Ruff, optional PR-Agent, and manual review standards |
| [`MAYBE_COMPLETE.md`](MAYBE_COMPLETE.md) | Historical initial promotion checkpoint; use the canonical handoff for live status |
| [`NEXT_CHECKPOINTS.md`](NEXT_CHECKPOINTS.md) | Current verified repository status and ordered owner/agent next actions |
| [`RUST_MIGRATION.md`](RUST_MIGRATION.md) | Evidence-first policy for selective Rust ports; Python remains the control plane |
| [`reference/ALGORITHMS.md`](reference/ALGORITHMS.md) | Algorithms in use, syllabus links, and deferred algorithms |
| [`reference/CUSTOM_ULTRON.md`](reference/CUSTOM_ULTRON.md) | Changes from upstream MARK and user guide |
| [`reference/PUBLISH.md`](reference/PUBLISH.md) | Publishing steps, attribution, and license requirements |
| [`reference/CODING_AGENT_PLAYBOOK.md`](reference/CODING_AGENT_PLAYBOOK.md) | Rules and procedures for coding agents, with sources (a proposal, not Ultron's own rules) |
| [`DEEP-SCAN.md`](DEEP-SCAN.md) | Generated incident-focused tree scan (swallowed failures, injection shapes, unbounded dependencies); regenerate with `scripts/deep_scan.py --doc docs/DEEP-SCAN.md` |
| [`ULTRON_INTEGRATION_CANDIDATES.md`](ULTRON_INTEGRATION_CANDIDATES.md) | Candidate integrations mined from other projects, with the code each would attach to; a roadmap, not a claim that they are built |

## Project records

| File | Purpose |
|---|---|
| [`../HANDOFF.md`](../HANDOFF.md) | Historical phase notes; current state is in `specifications/SYSTEM_OVERVIEW.md` |
| [`../log.txt`](../log.txt) | Append-only build and investigation log |
| [`engineering/HISTORICAL_JOURNEY.md`](engineering/HISTORICAL_JOURNEY.md) | Owner-facing project journey, including defects and corrections |
| [`engineering/SESSION_LOG.md`](engineering/SESSION_LOG.md) | Dated task and handoff notes |
| [`engineering/POLICY_PATCH_PROPOSAL.md`](engineering/POLICY_PATCH_PROPOSAL.md) | Owner-review proposal for the protected `core/policy.py` correction (#178/#177); not yet applied |
| [`MAINTAINERS.md`](MAINTAINERS.md) | Owner's recorded preferences and unresolved prompts |
| [`engineering/PREVIOUS_HANDOVER.md`](engineering/PREVIOUS_HANDOVER.md) | Superseded older handover, preserved as history |
| [`audits/reload-review-follow-up.md`](audits/reload-review-follow-up.md) | Follow-up notes to the module-reload review audit |
| [`engineering/prompts/HYBRID_RUST_PYTHON_ARCHITECTURE_PROMPT.md`](engineering/prompts/HYBRID_RUST_PYTHON_ARCHITECTURE_PROMPT.md) | Historical design prompt: hybrid Rust + Python architecture (root pointer kept) |
| [`engineering/prompts/SELF_EVOLUTION_PLAN_PROMPT.md`](engineering/prompts/SELF_EVOLUTION_PLAN_PROMPT.md) | Historical design prompt: autonomous self-evolution plan (root pointer kept) |

The old `verification-results.txt` is no longer tracked; rerun `scripts/verify.py` instead (its record remains in git history).

## Scripts and the evidence they produce

| Command | Purpose |
|---|---|
| `python scripts/agent_workspace.py --base origin/main` | Report local branch changes, incoming base commits, and uncommitted edits |
| `python scripts/branch_report.py` | Every branch, its tip, and which names point at the same commit — read-only |
| `python scripts/fast_verify.py` | Fast offline branch-update preflight: syntax, focused edge/policy/README tests, and deterministic stress |
| `python scripts/verify.py` | Full regression tests, stress, mutation checks, and module organization |
| `python scripts/proof_gate.py` | Verify capability claims and report `PROVEN`, `PARTIAL`, `FAILED`, or `NOT PRESENT` |
| `python scripts/verify_all.py` | Check capabilities on the current machine; hardware/platform gaps remain explicit |
| `python scripts/map.py --write` | Regenerate `docs/MAP.md` from source modules and tests |
| `python scripts/profile_turn.py` / `python scripts/bench_startup.py` | Measure turn and startup costs before optimization |

## Repository layout

The package-level map and its path-stability rules live in [`STRUCTURE.md`](STRUCTURE.md). In brief: `actions/` and `plugins/` hold capabilities; `core/` holds shared runtime and safety; `providers/` and `custom_jarvis/` hold integrations and planning; `memory/` and `config/` hold managed state; `scripts/` and `tests/` hold verification; and `curriculum/`, `native/`, `sidecar/`, and `packaging/` hold focused assets. `docs/specifications/` and `docs/engineering/` contain system context and history. Do not move private state or keys into source control.

## Organization rule

Keep files in their existing locations unless a move has a verified benefit and every code, documentation, packaging, test, and release reference is updated in the same change. The repository has many documents because they record separate decisions, proofs, and operating procedures. This map groups them by task without deleting history or breaking established paths. Generated files such as `docs/MAP.md` must be regenerated, not hand-edited.


## Architecture

- [Target System Architecture](specifications/TARGET_SYSTEM_ARCHITECTURE.md) — modular-monolith design, trust boundaries, dependency rules, execution contracts and staged migration. Distinguishes current implementation from target state.
