## Current continuation point — 2026-12-29

**Repository:** `tanushgargjanuary-bot/Ultron-Jarvis`
**Base code commit:** `bf1353dc56193de3fea3c9eefd9e1a84c6888fe3` (PR #142 merged; AQ. diagnostics v2)
**This round (in review, not yet merged):** boundary guard for issues #178/#177 + diagnostics mailbox for #175. `core/policy.py` untouched (protected referee file); the central policy correction is proposed in `docs/engineering/POLICY_PATCH_PROPOSAL.md` for owner review through `core/self_change.py`.

### What changed in this round

- `core/custom_gate.py`: `_decide` hardens `policy.decide` at the shared dispatch boundary both voice engines use. `file_processor run` always confirms; save/transform actions confirm outside approved workspace roots (conditional prompt-saves pass with `save` off or inside the roots; pure reads still run); unknown/empty `file_processor` actions fail closed; `desktop_control` passes only wallpaper/list/stats/current_wallpaper; `file_controller copy` confirms outside the roots. The guard only upgrades to the existing freeze-and-confirm flow; it never loosens a policy verdict.
- `ui.py`: setup diagnostics worker no longer emits a Qt signal from its thread (issue #175). It appends `(generation, lines)` to a plain deque; the overlay's own QTimer drains it on the UI thread and discards stale generations.
- `actions/file_controller.py`: the Windows Startup folder is now a sensitive path, refused outright even behind a confirmation.
- Tests: `tests/test_boundary_guard.py`, `tests/test_ui_diagnostics.py`. Docs: `docs/engineering/POLICY_PATCH_PROPOSAL.md`, SESSION_LOG, log.txt MARK LVII, INDEX.
- Round 28 (stacked on the round above): approval receipts end the double confirmation for restart/shutdown/toggle_wifi (#179); the fabricated policy `volume` test is replaced with real names (#176); drift tripwires pin the invalid table keys and the nine unclassified tools (#176/#180) pending proposal hunks 4-5.

### Evidence boundaries

- Local (sandbox venv): neighbouring batch 133 tests OK (2 Qt functional tests skipped — no Qt libs in the sandbox; they run in CI), `scripts/fast_verify.py` 12/12, `TheCeilings` at baseline, architecture boundaries green. Exact-head hosted Linux/Windows checks remain the authority for Qt and platform paths.
- Not proven here: real voice-session dispatch on the owner's machine (cannot run in the sandbox); the central `core/policy.py` verdicts (protected file — owner self-change approval pending, see the proposal). Issues #178/#177 remain open until that patch is integrated; #175 closes with this round's merge; #176/#180 likewise pending hunks 4-5; #179 closes with the stacked round.
- Unchanged from the previous round: AQ. key Stage-2 diagnostics still await owner-run output (RUN LIVE DIAGNOSTICS button or `scripts/diagnose_live_key.py`).

**Next actions**
1. Owner reviews/merges this round's Jarvis draft PR; optionally approves `docs/engineering/POLICY_PATCH_PROPOSAL.md` through the five-stage `core/self_change.py` path, then flips `CentralPolicyLimitationTests`.
2. Policy cluster: #179 fixed in code (receipts, with this stack); #176/#180 await proposal hunks 4-5 through self-change, tripwires in `tests/test_policy_coverage.py`.
3. Owner runs the AQ. Live diagnostics and shares the sanitized DIAG block for the Stage-3 decision.
4. Re-read live GitHub refs before acting; snapshots here are dated evidence, not live state.

---

## Previous operating snapshot — 2026-12-04

**Repository:** `tanushgargjanuary-bot/Ultron-Jarvis`
**Code merge commit:** `0f5e4486df1ff8cb14c23ca98f8d30a5316e3a44` (PR #76)
**PR #76:** merged with a reversible merge commit.
**Post-merge full verification:** run [47136874710](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47136874710) was still running when this snapshot was prepared; recheck its final result before treating post-merge CI as complete.

### Active breadth-first work

- [PR #79 — capability matrix and system telemetry](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/pull/79) is a draft. Feature code passed full Linux/Windows CI on head `03ea9bbf8d7cf4f8f00edf4b53d19551a5a5fa78`: 3,166 tests, 1,000 stress scenarios and 15 targeted seeded mutations per OS. A docs-only follow-up is being rechecked.
- [PR #81 — Linux AT-SPI adapter](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/pull/81) is a draft. Fast regressions passed; the first full Linux run exposed a shared fake-registry test leak and static-debt growth. Both were fixed; fresh CI is pending.
- [PR #83 — headless-safe audio import](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/pull/83) is a draft. `sounddevice` now loads only when audio streams open. A subprocess test blocks audio imports while importing `main`; CI is pending.
- [Issue #80](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/issues/80) tracks AT-SPI. [Issue #82](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/issues/82) tracks lazy audio initialization.
- [PR #78 — meta-tool opportunity radar](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/pull/78) remains open and unmerged. Its explicit owner-approval gate still applies.

### Highest-priority proof gaps

- Linux startup import failed on audited `main` because PortAudio could not connect to PulseAudio. PR #83 fixes the import boundary; hosted verification is pending.
- Browser proof is skipped because Playwright and browser engines are absent.
- Camera proof is skipped because OpenCV is absent; keep it optional and consent-gated.
- Real-model quality, tool choice and voice-based provider switching require a `--live` run with owner credentials and voice hardware.
- Microphone/speaker/camera, actual screen capture, UI legibility and interactive desktop behavior still require owner-machine proof.
- Linux `sees_screen`, `focus_safe`, `console` and `whatsapp` proof remains platform-specific. PR #81 adds the AT-SPI base but does not yet prove these end-to-end.

### Evidence boundaries

- Hosted PARTIAL/SKIPPED results are not passes. Owner-machine audio, camera, live providers, display and interactive desktop checks remain open under [issue #6](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS).
- No local checkout was mounted in this session. No local tests or owner-machine checks were run.

**Next actions**
1. Verify PR #79's docs-only rerun; keep the PR draft pending owner review and explicit approval.
2. Verify PR #81's fresh fast, Linux, Windows and Reviewdog checks; then run `python scripts/verify_atspi.py` on Omarchy.
3. Verify PR #83's Linux/Windows no-audio import regression and confirm real audio behavior remains intact when available.
4. Enable Playwright/browser-engine verification in CI and exercise the browser tool.
5. Add the optional OpenCV camera dependency and preserve consent gates.
6. Complete Linux AT-SPI, focus-safety and WhatsApp integration.
7. Schedule owner `--live` model/voice/hardware proof; measure budgets and UI legibility on the actual machine.

---

**Historical checkpoint archive — 2026-11-29**
**Main commit inspected:** `51990d545e27354cea134a50d89f83f7f1f60b27`
**Permanent integration branch:** `main`
**Important:** this is a dated snapshot. Re-read live branches, PRs, protection and Actions before acting.

## Current health

The main commit inspected above passed all four relevant hosted checks:

| Check | Run | Result |
|---|---:|---|
| Full Linux and Windows verification | [46242605315](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46242605315) | Passed |
| Fast branch gate | [46242605365](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46242605365) | Passed |
| Native Rust build | [46242605335](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46242605335) | Passed |
| Archive check | [46242605320](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46242605320) | Passed |

This is hosted evidence only. It does not prove the owner's real audio, camera, display, GPU, provider keys, or interactive Windows setup.

## First: finish the work already in progress

### 1. Re-scope issue #3 before touching the router

[Issue #3](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/issues/3) opens with "`core/routing.py` is built, tested, and never called". At `0f8e7b1`, `main.py` builds `RoutingTable` and `RoutedLLM` for the pipeline engine, and passes the runtime to `PipelineEngine`. `core/gemini.py` and `actions/dev_agent.py` also request configured critic and evolution providers. The issue's other named intent-router module is not in the tree.

- Decide what actually remains. The live path (`_engine_mode() != "pipeline"`) sets `_routing_runtime = None`, so routing covers the pipeline engine only.
- `RoutedLLM.select` and `RoutedLLM.chat` print and log `ROUTE: purpose=… model=…`. `tests/test_routing_runtime.py` checks the conversation, evolution and critic routes and their model lines. A new regression test checks that `main.py` keeps `RoutedLLM` connected to `PipelineEngine`.
- `python -m unittest tests.test_routing_runtime -v` passed 17 tests on branch `feat/issue3-routing-proof`.
- Local branch `feat/issue3-routing-proof` is based on `0f8e7b1`. Its proof and map-output changes are committed as `c39f482`; documentation changes are committed separately. No hosted CI result exists yet.
- `python scripts/verify.py` ran 3,044 tests (44 skipped), 108 provider/UI checks, 1,000 offline stress scenarios and 15/15 seeded mutations. The map step then failed because the Windows CP1252 console could not print a Unicode arrow. After fixing that output path, four map tests, a direct map run, and the 6/6 fast gate passed. The full verifier was not rerun after this fix.
- The code selects configured purpose slots. It does not measure provider prices or infer which model is cheapest. The issue's remaining cost claim needs the owner's provider/account details and an explicit choice of how a “cheap request” is identified. Do not close or call it cost-aware until this is resolved and `python scripts/verify.py` passes on the final change.

### Branch scope: `feat/issue3-routing-proof`

- Purpose: document and prove the existing issue #3 routing wiring, plus fix the Windows console encoding failure found by the local verifier. No product runtime behavior changed.
- Changed files: `tests/test_routing_runtime.py`, `tests/test_map_claims.py`, `tests/test_proof_gate.py`, `tests/test_suite_assistant.py`, `scripts/map.py`, `CHANGELOG.md`, `log.txt`, `docs/MAP.md`, `docs/NEXT_CHECKPOINTS.md`, `docs/specifications/SYSTEM_OVERVIEW.md`, `docs/engineering/SESSION_LOG.md`.
- Evidence: `python -m unittest tests.test_routing_runtime tests.test_map_claims tests.test_proof_gate tests.test_suite_assistant` passed 175 tests; `git diff --check` passed; `python scripts/map.py` and `python scripts/map.py --write` passed; `python scripts/fast_verify.py` passed 6/6 checks with 368 Python files parsed and no provider requests. A temporary removal of `self._routing_runtime = llm` made `test_application_wires_the_router_into_the_pipeline` fail, then `main.py` was restored.
- Earlier full verifier on this tree before the map fix: 3,044 tests (44 skipped), 108/108 provider/UI checks, 1,000/1,000 stress scenarios, 15/15 seeded mutations; map stage failed on CP1252 output.
- Remaining: hosted CI on this branch, live provider routing, rerun full `python scripts/verify.py` after the final commit, and owner definition of “cheap request.”
- Next step for the next agent: review the diff, run the focused checks above, commit if coherent, then push/open a PR only with owner approval.

### 2. Reassess computer-awareness PR #21

[PR #21](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/pull/21) adds a read-only view of running apps and a loader for written skills. It has 2 commits and 22 changed files, but its recorded base was `252a299`, then 105 commits behind the main commit inspected here.

- Re-read the live PR and compare it with current main.
- Identify which parts are still useful and which overlap with newer code.
- Rebase or rebuild only after reviewing conflicts and tests. Do not merge the old head as-is.
- The Minecraft live-session check described in that PR was not completed in its original work session.

### 3. Review Dependabot PR #41 separately

[PR #41](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/pull/41) proposes updates to google-genai, Pillow, OpenCV, cryptography and Ruff. It is a bot PR and is outside the standing permission to merge agent-authored PRs. Review compatibility and the real install checks; the owner decides whether to accept it.

## Agent continuity and Antigravity CLI

- Root `AGENTS.md` is the always-on project rule file read by Antigravity CLI.
- Workspace skill: `.agents/skills/ultron-session-handoff/SKILL.md`.
- Manual command in the CLI: `/ultron-session-handoff`.
- Start and use the terminal agent as described in [AGY_CLI.md](AGY_CLI.md).
- Every meaningful engineering task must leave a session-log entry and concise engineering-log entry. Medium/large work or changed project state must refresh this page and the canonical handoff. The final chat response is not a substitute for repository records.

## Repository snapshot

At the time of this audit, the branch list contained `main`, `arena/8c75f708-ultron-agi-like-jarvis`, `arena/850afbc9-ultron-agi-like-jarvis`, `dependabot/pip/python-all-28a362de89`, and `feat/computer-use-skills`. Twelve protected archive tags remained. Main protection required:

- `fast offline gate`
- `linux — suite and instruments`
- `windows — the machine the claims are about`

Re-read the branch list, PRs, ruleset and protection before using this snapshot. Do not delete a branch outside the guarded archive process.

## Rules for the next agent

1. Read the [canonical handoff](specifications/SYSTEM_OVERVIEW.md), this file, `AGENTS.md`, `WORKING-PHILOSOPHY.md`, `DECISIONS.md`, and `docs/AGENT_MAINTENANCE.md`.
2. Run `python scripts/agent_workspace.py` and inspect full changes and uncommitted work before editing.
3. Re-check the live main SHA, branches, PRs, required checks and latest Actions. This document is a snapshot, not live data.
4. Work on `main` for small, low-risk, non-parallel work when authorized. Use a short-lived branch when isolation or rollback risk justifies it.
5. Do not weaken tests, merge an external PR, delete a branch, download models, add dependencies, or change referee files without the required owner permission.
6. Run focused tests, the fast gate, the full gate and applicable native/install checks. State skipped and unverified checks clearly.
7. Finish the task using `/ultron-session-handoff` or the same skill instructions. Update repository records before the final reply.

## Done recently

- The Rust helper builds on Windows through the native-build workflow.
- The optional freeze watch is implemented, disabled by default, and records stalls without restarting ULTRON.
- The web client and phone/web remote dashboard were removed at the owner's request.
- Root-level durable handoff and agent-maintenance rules remain the source of project continuity.


## Follow-up after routing integration

- PR #21 was refreshed by its author onto current main (`45302d1`), so the prior merge-conflict blocker is gone. Its latest head `8f3df52` fixes the fast-gate finding: an extra blank line at EOF in `docs/engineering/SESSION_LOG.md`. Re-run/confirm fast, Linux and Windows checks before merging.
- PR #60's Linux suite and fast gate passed; Windows suite was still running at the latest check. Merge only after Windows succeeds.
- PR #41 is 48 commits behind current main. Its old CI passed, but it needs a fresh rebase and current Linux/Windows/fast plus fresh-install matrix before integration. Its dependency changes broaden major ceilings; preserve the measured PyQt6 <6.12 limit.
- PR #59 remains blocked by undo path/symlink identity risk and CodeFactor/static-analysis findings. Do not merge as-is.


## 2026-12-02 — quota/cost integration checkpoint

- PR #66 (feat/persistent-quota-ledger) is based on current main and contains merge commit b8c3401c145409d16beaaca035ebffe7818a3a8f; compare reports 53 ahead / 0 behind main. It remains open pending required CI.
- PR #67 (feat/model-cost-meter) now contains PR #66 as an ancestor and the complete cost-meter implementation plus threshold-event fixes. Head: 9e7a313d164c36d354dd538b189ddde81d3647b8. Compare against PR #66 base: 48 ahead / 0 behind. GitHub reports mergeable; this is not a merge approval.
- PR #68's direct threshold-jump, 1–100% custom threshold persistence, and routed/Gemini Live warning-delivery fixes are integrated into PR #67. PR #68 is a redundant integration candidate; keep it open until its disposition is explicitly recorded.
- No Actions runs are attached to PR #67 head for pull_request, push, or workflow_dispatch. No local tests were run in the remote-only environment. Fast, Linux and Windows checks remain mandatory.
- docs/MAP.md has not been regenerated on the combined tree. Do not edit its generated rows by hand; run python scripts/map.py --write in a real checkout and verify the fast gate.
- PR #63 remains draft. Its path-based identity checks still have a TOCTOU window before unlink() / os.replace(); do not merge until operations are directory-handle-relative or the implementation fails closed on unsupported platforms, with adversarial race tests.

### Next agent actions
1. Check out feat/model-cost-meter; run focused cost/routing/quota tests, then the fast gate and full Linux/Windows matrix.
2. Regenerate docs/MAP.md using the repository script; verify generated output and no unrelated drift.
3. Review PR #67 diff against current main and required status checks. Merge only after required checks pass.
4. Resolve PR #68 as superseded after confirming PR #67 contains all its intended code and tests.
5. Continue PR #63 security remediation separately; do not weaken race tests.
## 2026-12-02 — follow-up integration audit

- PR #67 now targets main and contains the quota-ledger and cost-meter implementation. Current head after zero-cap correction and documentation updates is being refreshed; read the live PR before acting.
- Cost-meter audit found and fixed a zero-cap defect: daily_cap=0 now means a zero-spend cap, and the first positive priced request emits threshold and 100% events. A positive cap below the six-decimal currency precision now disables pricing rather than silently rounding to zero.
- Added regression cases for zero-cap warnings and sub-micro precision rejection. These tests are committed but have not been executed locally. The fast CI workflow is the first verification source.
- Usage/cost guide now documents zero-cap and precision behavior. docs/INDEX.md now links the guide. ARCHITECTURE.md documents quota_ledger.json and cost_ledger.json bounds.
- The fast workflow was triggered for the previous head 6ab4c9f; check whether that run is still relevant or has been superseded by subsequent documentation commits. Trigger/obtain a fast run on the final head.
- Regenerate docs/MAP.md with scripts/map.py --write in a real checkout. Do not hand-edit generated rows.
- PR #63 remains draft: path-based lstat/identity checks followed by path-based unlink/replace still have a TOCTOU window. Keep blocked pending directory-handle-relative operations or fail-closed platform handling plus race-injection tests.
- Branch protection read via API returned 403 to the connected integration. Required checks are documented in docs/TEST_AUTOMATION.md; re-read them from an authorized GitHub UI/session before promotion.

### Immediate next actions
1. Run focused cost/quota/routing tests and scripts/fast_verify.py on the final PR #67 head.
2. Inspect the fast workflow result and retrieve the generated map from its output if stale; commit only generator-produced output.
3. Run full Linux and Windows verify workflows on the combined PR tree.
4. Re-review all changed files and required status checks. Merge only when all required checks pass.
5. Continue undo security work separately; no owner-machine hardware proof can be substituted by hosted CI.


## 2026-12-02 — fast-gate coverage update

The fast offline gate now runs `tests/test_routing.py` and `tests/test_cost_accounting.py` in addition to its existing syntax, policy, README, dispatch and stress checks. This closes a coverage gap found during the accounting audit: the previous fast gate did not execute the new quota/cost regression suites. The zero-cap regression now also asserts warnings remain one-time across a second request. The current head must receive a fresh fast run after the final documentation update. Full Linux/Windows verification remains mandatory.


## Verified fast gate — 2026-12-02

- Fast workflow: [run 46935600580](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46935600580), PASS on head `78238ef1dfe31ad2fe288d9f916dfc2544ef3493`.
- Result: 8/8 groups passed; 378 Python files parsed; 25.26 seconds; 0 provider/model requests. The groups include quota/routing and cost-accounting tests.
- Generated module/test map validation passed after committing generator-produced `docs/MAP.md` (commit `78238ef`).
- This is fast offline evidence only. Full Linux/Windows verification has not yet been confirmed for the combined PR. No local tests were run.


## Fast-gate scope extension — 2026-12-02

Added `tests/test_routing_runtime.py` to the fast offline gate, alongside `test_routing.py` and `test_cost_accounting.py`, so the cost-warning callback and routed-runtime integration are exercised on branch updates. `docs/TEST_AUTOMATION.md` now reflects all three suites. Run the fast gate on the final head after this change; run 46935600580 passed the previous fast-gate scope on 78238ef, but does not validate the newly added runtime suite.


## 2026-12-02 — runtime fast-gate correction

The first attempt to run all of `test_routing_runtime.py` in the fast gate failed for three understood reasons: (1) a stale test double still returned the singular `warning` field; it now returns the production `warnings` list, (2) the fast workflow lacked the `httpx` dependency needed by the OpenAI-compatible usage test; `httpx>=0.27,<1` is now installed, and (3) the Gemini Live host integration test imports main.py and therefore needs the full PyQt6/UI dependency set. The fast gate now runs only the two isolated runtime tests (cost-warning callback and OpenAI usage opt-in); the Gemini Live host integration remains in the full Linux/Windows suite and is not skipped there.

Run the final fast gate after these corrections. Previous fast run 46935600580 passed its then-current scope; run 46936123401 exposed the test-environment/fixture issues and failed. Do not report the failed run as a production-code failure; retain it as evidence of the missing test setup and stale fixture.


## 2026-12-02 — corrected runtime gate and platform CI status

- The corrected runtime fast-gate selection passes: quota/routing tests, cost-warning callback test, OpenAI usage opt-in test, and cost accounting tests all passed on the 55f827 head. The full fast run also passed syntax, policy, README, dispatch and seeded stress checks; its only failure was the stale generated map.
- docs/MAP.md has now been regenerated from the actual `scripts/map.py --write` output captured from that runner and committed as `0aea244d`.
- The full Linux/Windows verify workflow was triggered on PR #67 but both jobs were cancelled during dependency installation with runner logs saying `Operation cancelled by user`; no platform test suite ran. A queued rerun is pending; inspect live Actions before acting.
- Do not treat the previous fast run 46935600580 as final because it predates the runtime suite change. Trigger a fresh fast gate on the map-corrected final head.
- CodeFactor reported one minor issue with no line annotation exposed. Kilo Code Review returned `action_required`; inspect those review results in GitHub before promotion.
- PR #63 remains blocked by the undo TOCTOU issue. No merge.


## Current continuation point — 2026-12-02

Latest code/documentation head: `a66ee950d68a34061d01b20b06458a473b2aaa9d`. The generated map is committed from the runner output. The corrected fast gate's targeted runtime tests and accounting suites passed on the immediately preceding source tree; a final fast run on this head is still required. Full Linux/Windows workflows have been started but were cancelled during dependency installation, and the available rerun remains queued. CodeFactor reports one minor issue; Kilo Code Review could not start due insufficient credits. Reviewdog reports two broad-exception findings in warning/accounting failure-isolation paths. No merge is authorized by this checkpoint.
