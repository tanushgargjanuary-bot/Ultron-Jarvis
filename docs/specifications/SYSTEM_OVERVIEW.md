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

> **Previous operating snapshot — 2026-11-29.** The live state was checked against GitHub before this handoff change. This snapshot is evidence from the listed base commit, not a promise that branch refs are unchanged; every new agent must re-read live GitHub state before acting.
>
> - Repository: `tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS`; permanent integration branch: `main`.
> - Main commit inspected: `51990d545e27354cea134a50d89f83f7f1f60b27`.
> - Exact-main checks passed: [full Linux/Windows verify 46242605315](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46242605315), [fast branch checks 46242605365](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46242605365), [Windows Rust build 46242605335](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46242605335), and [archive check 46242605320](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46242605320). These prove the code at that SHA on hosted runners, not the owner's PC.
> - Current open PRs at audit: [#21 computer-awareness and written skills](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/pull/21) (2 commits, 22 files; based on `252a299`, then 105 commits behind main) and [#41 Dependabot dependency ceilings](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/pull/41) (owner decision; do not merge automatically).
> - Live branch names observed: `main`, `arena/8c75f708-ultron-agi-like-jarvis`, `arena/850afbc9-ultron-agi-like-jarvis`, `dependabot/pip/python-all-28a362de89`, and `feat/computer-use-skills`. The `arena/8c75f708-ultron-agi-like-jarvis` branch was 9 commits ahead of main. Its two latest fast-gate runs failed at the generated-map freshness step; latest observed failure: [46247247149](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/46247247149). Recheck the branch head and full diff before continuing it.
> - Main branch protection was enabled for non-admins and required `fast offline gate`, `linux — suite and instruments`, and `windows — the machine the claims are about`. Re-read protection rather than assuming it remains unchanged.
> - Twelve protected archive tags remain. The `arena/850...` ref is the merged PR #22 branch and is retained as a branch ref; do not delete it without the guarded archive process.
> - Owner-machine checks (real audio, camera, display, GPU, provider credentials and interactive workflows) remain separate from hosted CI. A hosted pass does not close them.
> - **Cross-agent continuity:** root `AGENTS.md` now requires the end-of-task handoff. Antigravity CLI reads it automatically. Workspace skill: `.agents/skills/ultron-session-handoff/SKILL.md`; manual command: `/ultron-session-handoff`. Start with [docs/AGY_CLI.md](../AGY_CLI.md). Repository records—not prior chat history—are the durable memory.
>
> **Historical material below:** detailed status narratives and evidence are retained for audit. Their dated branch counts, open-PR lists, and “current main” labels are historical after this snapshot. Use `docs/NEXT_CHECKPOINTS.md` for ordered actions and recheck live refs.

**Historical detailed audit record begins:** 2026-11-20 — a review pass on branch `arena/850afbc9-ultron-agi-like-jarvis`, cut from `main` at `cf02c0e`, followed on 2026-11-21 by a second review whose twelve findings were all fixed, and then by the self-change work that was left (the button, the boot guard, the referee file `core/self_change.py`). See "Review pass 2026-11-20 and its follow-ups 2026-11-21" below for where the changes are. On 2026-11-22 that branch was merged as PR #22 (`df115bb`), and a follow-up branch, `arena/8c75f708-ultron-agi-like-jarvis`, added the way new Mark releases are followed (section 10).

- **Repository:** `tanushgargjanuary-bot/Ultron-Jarvis`
- **Visibility:** Public
- **Permanent integration branch:** `main`
- **`main` HEAD recorded in the 2026-11-26 historical snapshot:** `dc1f66e` (the merge of PR #40; not the current main SHA).
- **Last green full `verify` run on `main`:** [45807394270](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/45807394270) on `dc1f66e` (2026-11-26, the merge of PR #40): Linux and Windows both passed, and so did the fast gate. The Linux job had crashed with a segmentation fault (exit -11, shown by the runner as 245) in the provider self-test on the first attempt of two runs, [45007979707](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/45007979707) on `df115bb` and [45459189900](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/45459189900) on PR #36, and passed when re-run (2 of 29 Linux runs from 2026-11-21 to 2026-11-25). The cause was found and reproduced on 2026-11-25: a background voice-list download that finished after its settings panel had been destroyed emitted a signal on freed memory (`ui.py` `ProvidersOverlay`, `providers/tts_piper.py` line 170). PR #37 fixed it (`ui.py` `_LiveRelay`) and added `tests/test_providers_panel_threads.py`. **The first fix did not hold.** The Linux job of PR #40 died the same way on 2026-11-25 at 18:54 UTC ([45679604007](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/45679604007), on `855f6c6`, Windows passed), in the same place, about three and a half hours after #37 was merged. Six Linux jobs had passed in between, which was the weak evidence this page warned about. The cause was found and reproduced the same day (20 runs of 20 crashed). The relay that #37 added is destroyed with the `QApplication`, which the self-test drops when one test returns and the program drops when it closes, and a read that reported in afterwards emitted on freed memory. PR #40 (merged 2026-11-26) removed the relay: a read now bumps a plain counter and each panel looks at it on a timer of its own, so no worker thread touches Qt (`ui.py`, `_LiveMailbox`). That the crash is gone from CI is not known yet: the Linux jobs on four heads of #40 (`92337c5`, `291982d`, `6589e3b`, `48fb283`) and on its merge passed, which is weak evidence at the earlier rate. It is gone in the reproduction: the real self-test sequence ran 100 times with no crash, where the old code crashed 5 to 15 times in 100. The last green run before 45007979707 was [43485438663](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/43485438663) on `252a299` (2026-11-13, PR #20); every push to `main` from 2026-11-15 to 2026-11-20 had a failed or cancelled `verify` run (14 failed, 8 cancelled). Two causes were found by running the suite: from `60ee7a3` the provider self-test counted writes that the atomic settings writer no longer makes, and from `c57d0e4` every plugin call raised in the dispatcher. Both were fixed in PR #22, and 45007979707 was the first green full run on GitHub since.
- **Withdrawn:** this page used to call `c57d0e4` the "last fully verified baseline" and run 43012781547 "current `main`". The `verify` run for `c57d0e4` was cancelled by the next push, and 43012781547 ran on `2b31d77` (2026-11-11).
- **Latest fast branch gate:** `fast-checks` passed on `main` at `cf02c0e` while `verify` failed on the same commit: none of its groups called a tool or ran the provider self-test, which is where the two faults were (the review branch adds a dispatch smoke group; the provider self-test stays in `verify`). The last fully verified fast gate on `main` before that is [42876494264](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/42876494264) (5/5 groups).
- **Live branches (read 2026-11-26, after #40 was merged):** `main`; `feat/computer-use-skills` (open as PR #21, "Know what is open, and load the written skills"); `arena/850afbc9-ultron-agi-like-jarvis` (merged as PR #22 and kept, because delete-branch-on-merge is off in the repository settings, which the account this work runs under cannot change: HTTP 403); `arena/8c75f708-ultron-agi-like-jarvis` (PRs #33 and #35 were merged from it on 2026-11-24, #36, #37 and #38 on 2026-11-25 and #40 on 2026-11-26, and it carries the next piece of work); `dependabot/pip/python-all-28a362de89` (Dependabot's, for PR #41). Dependabot removed its branch for PR #39 when it closed that pull request. Dependabot's branch for PR #34 was removed by Dependabot when that pull request was closed. PR #20 was merged on 2026-11-13, PR #22 on 2026-11-22, PRs #33 and #35 on 2026-11-24, PRs #36, #37 and #38 on 2026-11-25, and PR #40 on 2026-11-26.
- **Open pull requests (read 2026-11-26, after #40 was merged):** #21, Dependabot's #41, and the pull request that carries this change. Dependabot's #34 (one grouped update of 24 Python requirement lower bounds, opened minutes after #33 was merged) was read and closed without merging on 2026-11-25: on Python 3.11, which the readme supports, `pip install -r requirements.txt` from it stops at `numpy>=2.5.5` (numpy 2.5 needs Python 3.12); it moved the PyQt6 ceiling that `requirements.txt` keeps below Qt 6.12 on purpose; and it jumped whole major versions of `google-genai`, `opencv-python`, `cryptography` and `pillow`. Its checks were green because CI installs its own short list and never reads `requirements.txt`. Dependabot's #23 to #32 were closed without merging at the owner's request; `.github/dependabot.yml` allows one grouped pull request per ecosystem. Closing a pull request by hand records no ignore, so Dependabot could propose the same update again; PR #38 (merged 2026-11-25) made its pip entry keep to the pins (`increase-if-necessary`) and added `.github/workflows/install-check.yml`, which installs the real `requirements.txt` on Windows for each Python the launcher accepts; it has passed on the pull request (runs 45648162971 and 45650927376) and on `main` (45657403619). Dependabot's first pull request under the new setting was #39 ("bump the python-all group with 6 updates", 2026-11-25 16:48 UTC, three minutes after #38 was merged). It raised the PyQt6 ceiling to `<6.13` although #38 had told Dependabot to ignore PyQt6 minor and major releases, and it was red on exactly one test, the one that fails a pull request which moves the Qt ceiling, so the required checks blocked it. PR #40 (merged 2026-11-26 11:05 UTC as `dc1f66e`) made Dependabot ignore PyQt6 6.12 and up (`versions`, the ceiling, which leaves security updates below it alone), and the rule works: Dependabot closed #39 ten seconds after the merge and, at 11:08, opened **#41** with five updates and no PyQt6 (the ceilings of google-genai `<4`, Pillow `<14`, OpenCV `<6` and cryptography `<51`, and the ruff pin 0.17.6). #41 is Dependabot's and not the agent's, so the standing permission to merge does not cover it. Whether to accept those four ceiling raises is the owner's decision (DECISIONS row 136), because the tests cannot show the live Gemini call or the camera. PR #40 also carried `GLOSSARY.md`, the record of other developers' advice in `docs/UPSTREAM_RESEARCH.md` (section 11), additions to `WORKING-PHILOSOPHY.md`, the fix for the Linux crash, and a rewritten coding-agent playbook, `docs/reference/CODING_AGENT_PLAYBOOK.md`, a proposal that changes none of Ultron's rules. The pull request that carries this change records the owner's standing permission to merge (`DECISIONS.md`, 2026-11-26) and how to reverse a merge (`docs/AGENT_MAINTENANCE.md`, section 9).
- **Archive ruleset:** Active ID `26923169`; protects `refs/tags/archive/**/*` from updates and deletion.
- **GitHub About description:** set on 2026-11-12 to "A voice-first desktop AI agent with computer control, web research, memory, and safety gates." Read back verified.
- **License:** CC BY-NC 4.0. Attribution to FatihMakes / 0101e5 is required. Commercial use is not permitted; see `LICENSE`.


This file is the durable handoff. A new chat or agent must be able to continue from the repository without access to earlier conversations. Read the current operating snapshot at the top, then follow the linked source-of-truth documents. Do not infer that every planned capability is complete because the test gates and main integration are complete.

## 1. Historical status snapshot — 2026-11-20 (superseded)

The following detailed status was read from GitHub on 2026-11-20. It is retained as history, not as live repository state. The current snapshot and next actions are at the top of this file and in `docs/NEXT_CHECKPOINTS.md`.

- PR #15 was promoted to `main`; PR #16 was closed without merging, but its final web-app tree was included in the promoted candidate.
- Documentation PR #17 and fast-test PR #18 are merged. PR #18 was squash-merged as `eeacaf2ae2224edd91074a3853ae0ecff47c41a7`.
- PR #19, `chore: trigger CodeRabbit review`, is **closed without merging** (`merged=false`). Do not treat it as a durable CodeRabbit integration or assume an AI review check is required.
- The original ten obsolete development branches were archived and deleted in [run 42779866199](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/42779866199).
- The last two merged temporary refs (`docs/repository-doc-audit-2026-11-10`, `ci/fast-branch-gate`) were deleted by the guarded `Archive reviewed branch tips` workflow on 2026-11-12, [run 43080080807](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/43080080807). It PASSED, deleted exactly those two refs, and kept all 12 archive tags. Branch list on 2026-11-20: `main` plus `feat/computer-use-skills` (open as PR #21); PR #20 was merged on 2026-11-13.
- There are 12 protected recovery tags. They were re-verified by the guarded cleanup run above.
- Archive ruleset **ID 26923169** is Active. It protects `refs/tags/archive/**/*` against updates and deletion, allows tag creation, and has no bypass actors.
- Required-check merge blocking is **verified** (2026-11-12): `main` protection was written and read back through the GitHub API with the three required checks `fast offline gate`, `linux — suite and instruments`, and `windows — the machine the claims are about`; `enforce_admins` is false. Re-read on 2026-11-20 through `GET /branches/main` (same three checks, `enforcement_level: non_admins`). See `docs/TEST_AUTOMATION.md`.
- The GitHub repository About description was set on 2026-11-12 to "A voice-first desktop AI agent with computer control, web research, memory, and safety gates." and read back verified from the repository metadata.
- The separate private owner-development repository exists but is empty. It has no commits or files and is not an active canary channel. The public repository remains the active source of truth.

### Latest full application/test verification

Full Linux/Windows run: [42876494213](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/42876494213). Both jobs completed successfully on current `main` SHA `e1237d2e82ad7b981362f009baf568f7873415ea`. The three commits after application/test baseline `b80919314f391e15ddd86e2860c2e4d66057b15b` were documentation-only. The baseline measured 2,073 tests per platform, 1,000 stress scenarios, and 15 targeted mutations per platform; the current full workflow reran the same verification scripts successfully.

| Evidence | Linux | Windows |
|---|---:|---:|
| Full suite tests | 2,073 passed | 2,073 passed |
| Seeded stress scenarios | 1,000 passed | 1,000 passed |
| Targeted seeded mutations | 15 passed | 15 passed |
| Proof-gate PROVEN | 24 | 28 |
| Proof-gate PARTIAL | 13 | 9 |
| Proof-gate FAILED | 0 | 0 |
| Native checks | 99 passed, 0 failed | 99 passed, 0 failed |

Linux also reports 17 instrument checks passed, 2 failed, and 15 skipped. The two non-blocking failures are screen capture without a display server and audio initialization without PulseAudio. These are hosted-runner limits. They do not prove the owner's actual display or audio setup.

Fast branch gate: [42876494264](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/42876494264). It parsed 309 Python files and passed 19 fast-runner edge tests, 30 policy/confirmation tests, 8 README contract tests, and 1,000 deterministic stress scenarios. Changed-file Ruff, Git diff checks, and generated `docs/MAP.md` validation passed. All five fast-gate groups passed. The stress suite made no live model or provider request.

The archive workflow [42876494242](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/42876494242) passed and verified all 12 exact-SHA archive tags. It ran archive-only mode and preserved all branch refs.

**Evidence limits:** PARTIAL and SKIPPED are not passes. Hosted CI cannot prove the owner's microphone, speaker, camera, GPU, display scaling, browser installation, provider credentials, or interactive workflows. Run `python scripts/verify_all.py` on the target Windows machine when authorized.

Historical promotion evidence remains in `docs/MAYBE_COMPLETE.md`; those runs are not the latest verification.

### Review pass 2026-11-20 and its follow-ups 2026-11-21 (branch `arena/850afbc9-ultron-agi-like-jarvis`)

What changed and where it lives: `CHANGELOG.md` ("Second Windows run", "First Windows run of this pull request", "Follow-up: what was left", "Follow-up to the review pass" and "Review pass, 2026-11-20"), the new rows in `DECISIONS.md`, and the account in `docs/engineering/SESSION_LOG.md` (four entries). The last follow-up is the self-change work that was left: the second confirmation of `self_modify` is a button press on a banner listing every changed line; `diff()`, the rehearsal copy (it now has `.github` and a repository of one commit) and line endings were fixed in `core/self_change.py` (a referee file, edited with the owner's go-ahead); a new `core/boot_guard.py` puts back a code change that stops the program from starting (run by `scripts/bootstrap.py`, so only a start made with `run.bat` or `run.ps1`); `core/custom_gate.py` refuses every call that is not read-only while a confirmation is waiting; `config/self_change/` is ignored by git and `ship` refuses stray data in `memory/` and `config/`. The follow-up fixed twelve findings from a second review of the first pass (read by the same agent that wrote it, with open-code-review's checklist; 55 of the 103 changed paths, mostly tests and documents, were set aside by the tool and not reviewed). Linux, Python 3.11.2, this sandbox; nothing here ran on GitHub, Windows, macOS, Rust or Go.

| Check | Result |
|---|---|
| `scripts/verify.py`, the package set `verify.yml` installs | exits 0: suite 2,754 tests, 0 failed, 39 skipped; provider and UI self-tests 108 passed, 0 failed; 1,000 stress scenarios passed; 15 of 15 seeded mutations detected; no new module-map gap (22 inherited); migration checks passed |
| `scripts/verify.py`, full package set | exits 0: suite 2,754 tests, 0 failed, 10 skipped |
| Proof gate | 24 PROVEN, 13 PARTIAL, 0 FAILED (37 claims), the same as the last hosted Linux run |
| Hosted Windows run 45003997382 (commit `2377b3a`) | suite 2,754 tests, 0 failed, 71 skipped; provider and UI self-tests 108 passed; 1,000 scenarios; 15 of 15 mutations; proof gate 28 PROVEN, 8 PARTIAL, **1 FAILED** (`acts`: the file tool wrote outside the owner's folders) |
| Drive-wide file access made opt-in (`actions/file_controller.py`) | four new tests in `tests/test_file_controller_hardening.py` red on the old file, green now; bare Python 3.11 with none of the repository's packages installed: 2,072 tests before, 2,076 after, the same 30 environment failures in both; the full chain was not re-run here and the hosted run on the pushed commit is the record |
| Fast gate (`scripts/fast_verify.py`) | 6 of 6 groups, 357 Python files parsed |
| Lint ratchet against `cf02c0e` | 146 findings in the 88 touched Python files, 156 at the base: nothing got worse |
| Debt ceilings (`tests/test_suite_assistant.py`) | all within; at their ceilings: `long-function` 97, `typed-exception-discarded` 82, `hardcoded-address` 37, `deep-nesting` 26, `address-in-constant` 19, `duplicate-body` 11, `dangerous-call` 1 |
| AST guardian over this repository's Python | refuses 117 of 357 files, 116 under the original; the one newly refused is `custom_jarvis/addon_runtime.py` |
| A full rehearsal of this tree (`core.self_change.rehearse(full=True)`, in a copy of it) | passes: exit code 0 in 112 s, run in a Linux copy of this tree (before the fix: 9 failures and 6 errors in 74 s) |
| Before (`cf02c0e`, same two environments) | cf02c0e ran 2,101 tests and 32 failed in both environments (29 from the plugin dispatcher fault, 3 from the repository's own debt-ceiling tests) |

Known limits: **Windows has been red twice on this pull request, for different reasons** (first run, 2026-11-21, 44930501422: 2,751 tests, 8 failures and 1 error, all in tests written on Linux, fixed in `2377b3a`; second run, 2026-11-22, 45003997382: the whole suite step passed on Windows, 2,754 tests with 71 skipped, self-tests 108 of 108, 1,000 scenarios and 15 of 15 mutations, and then the Windows proof gate, which had never run there in this pull request, failed one claim: 28 PROVEN, 8 PARTIAL, 1 FAILED, `acts`, because the file tool's drive-wide access was on by default; the change that follows from it is in `CHANGELOG.md`, "Second Windows run", and has not been run on Windows: the pull request's checks are the record of the next run); the fast gate, the Linux job and the web checks passed on the first run, and the workflow edits (`fast-checks.yml`, `verify.yml`, `webapp.yml`, `reviewdog.yml`, `archive-reviewed-branches.yml`) have therefore run once on GitHub (the `verify.yml` proof-gate step was simulated under `bash -eo pipefail` before that; with it, a failing gate now fails the Linux job, which used to hide it); `native/ultron-core/src/ipc/server.rs` and `native/ultron-core/src/process/supervisor.rs` were edited by reading and have never been compiled (the supervisor is called by nothing; its Job Object limits are one call now, and `tests/test_supervisor_source.py` checks only the shape of the source); the new prompt-change banner was drawn and read on an offscreen display only; the self-change button, the boot guard (never run through `run.bat` or `run.ps1`) and the dispatcher check were tested with fakes and real child processes on Linux, not with the real window on Windows; CI uses Python 3.12 and 3.13 is supported, and only 3.11 was run; the Windows-only download-name fix in the dashboard's server file (removed on 2026-11-26) was found by reading.

Decisions needed from the owner: (1) read the referee-file edits first: `core/policy.py` (one row) and `core/ast_guardian.py` (edited in both passes; its header now lists what it cannot see); (2) whether administrators may bypass the required checks (`enforce_admins` false, so a failing commit can still reach `main` by direct push); (3) keep or revert the lint ratchet (it counts per file and rule, so fixing one finding and adding another of the same rule passes); (4) `laptop_wide_access` (every drive, Windows only) is now off unless the settings hold a saved `true`, after the Windows proof gate showed that a write outside your folders was not refused while it was on: confirm that, or tell me to restore the old default and change the proof gate's `acts` claim instead (a referee-file edit I will not make without your word; `DECISIONS.md`, open question 4); (5) whether to close the two gaps left in the dispatcher check (a call sent in the same message as the call that raises a banner; anything that does not come through `core/custom_gate.py`), which `DECISIONS.md` lists as open question 5; (6) the archive workflow's push trigger; (7) lower the debt ceilings to the new measures, or not; (8) the unused CryptoJS file (it went with the dashboard on 2026-11-26); (9) read the edits to `core/self_change.py` (a referee file; edited with your go-ahead in the third pass: `diff()`, the rehearsal copy, line endings, a UTF-8 check, the new off-limits files, the watch for the boot guard) and the new `core/boot_guard.py`, which are the part of this branch that decides what the program may do to itself; (10) which "100%" you mean by the question left open since the RSI assessment.

Next actions: read the third Windows run and fix what it shows; the Notion handover page was not updated. Do not merge before the three required checks (the Windows one included) are green: `main` is protected.


## 2. What ULTRON is

ULTRON is a voice-first, agentic desktop application built on the upstream MARK-LVI/JARVIS codebase. It adds a policy-controlled tool system, memory with owner approval, planning and decision logic, evidence checks, diagnostics, self-change proposals, local integrations, and a separate web shell.

It is **not** a replacement kernel or a new operating system. It is an application/control layer over the host OS. It does not have unrestricted autonomy. The host OS permissions still define the outer security boundary.

### Product surfaces

1. **Desktop assistant:** primary product, launched through `run.bat` or `run.ps1`; `main.py` runs the session and `ui.py` owns the Qt window.
2. **Go sidecar:** optional watcher/supervisor component under `sidecar/`; Python fallback remains available. It is not a complete worker/supervisor architecture.

## 3. Main capability areas

- **Morning briefing:** opt-in by default. A fresh install stays silent until the owner enables the HUD toggle. Existing saved boolean choices are preserved; malformed values fail closed to off.


These are capability areas in the repository, not blanket claims that every hardware- or provider-dependent path has been proven on the owner's machine.

- Voice session, provider selection, speech input/output, and reconnect handling.
- Desktop/window control, accessibility-tree-first interaction, keyboard/mouse operations, and application launch.
- Browser automation and bounded public-web search/reading.
- Workspace-scoped file operations and file processing.
- Action and plugin capability loading, tool catalog, capability descriptions, and usage telemetry.
- Policy tiers, explicit confirmations, sensor consent, and evidence checks.
- Planning, bounded tool workflows, task state, recovery proposals, and goal verification.
- Approved memory, session recall, knowledge, learning curriculum, and skill packs.
- Meta-cognition, lesson recall, decision scoring, algorithmic helpers, and reminder scheduling.
- Health/crash reporting, process monitoring, self-change proposals, leaf reload staging, shipping, and update checks.
- Native/public platform readers and bounded MCP integration.

Detailed contracts live in `docs/CAPABILITIES.md`, `docs/SKILLS.md`, `docs/TRIGGERS.md`, `docs/MENTAL.md`, `docs/PHILOSOPHY.md`, `docs/HEALTH_CENTER.md`, `docs/SELF-CHANGE.md`, and `docs/ECOSYSTEM.md`. The generated module/test map is `docs/MAP.md`.

## 4. Architecture and where work belongs

The governing design is in `ARCHITECTURE.md`.

| Layer | Location | Responsibility |
|---|---|---|
| Host | `main.py`, `ui.py` | session, UI, and user-facing surfaces |
| Providers | `providers/` | model, speech, audio, and transport adapters |
| Safety | `core/policy.py`, `core/custom_gate.py`, evidence components | action permission, confirmation, and proof |
| Capability | `actions/`, `plugins/`, bridge helpers | bounded tools that perform one job |
| Judgement | `custom_jarvis/` | plans, decisions, verification, memory workflows, and skills |
| State | `memory/`, `config/`, state helpers | persisted user-approved settings and data |

Other important areas:
- `core/`: shared runtime, policy, memory consent, tool registry, UI bridges, networking, and platform support.
- `curriculum/`: sourced syllabus data; course facts belong in data, not hard-coded prose.
- `native/` and `sidecar/`: narrow native components and the optional Go watcher.
- `scripts/`: bootstrap, migration, verification, proof gate, map generation, profiling, and maintenance tools.
- `tests/`: unit, contract, security, integration, and platform-aware tests.
- `packaging/`: packaging and release assets.
- `docs/`: guides, indexes, generated maps, and technical decisions.
- `docs/specifications/` & `docs/engineering/`: technical system overview and historical records.

Do not move source directories for visual tidiness. Existing launchers, discovery rules, tests, package metadata, and the installer depend on established paths. Any structural move must include a complete reference search, compatibility decision, tests, and same-change documentation updates.

## 5. Non-negotiable engineering and safety rules

- **Evidence first:** a claim needs evidence. A claim without evidence must say so.
- **Consent:** do not capture screen, camera, or microphone without relevant user consent, indicator, and stop path.
- **Memory:** persist only what the owner approved. Do not infer and silently save user facts.
- **Tool policy:** tools must pass the central policy/confirmation path. Never let the planner or a model-supplied value grant its own permissions.
- **Workspace confinement:** file tools must remain inside the allowed workspace. Preserve backups and evidence where the design requires them.
- **Threading:** Qt widgets are created/changed on the Qt main thread. Actions and plugins run on workers and use thread-safe `player` methods/signals.
- **Provider boundary:** validate provider schemas and responses. Handle timeout, `None`, malformed output, quota, and network errors without inventing success.
- **Secrets:** use `memory/config_manager.py` and OS credential mechanisms. Never print, commit, or place keys in docs or tests.
- **Referee files:** `core/policy.py`, `core/confirm.py`, `core/self_change.py`, `core/boot_guard.py`, `scripts/proof_gate.py`, `scripts/bootstrap.py`, `run.bat`, `run.ps1`, and secret-bearing config are protected by the project change rules (the last four, and `boot_guard`, are the net that puts a bad self-change back; `core/self_change.py` refuses to write any of them). Do not weaken their controls or bypass rehearsal/confirmation.
- **Self-change limitation:** rehearsal in a temporary copy runs with the current user's OS permissions. It is not a sandbox against hostile code.
- **MCP limitation:** configured MCP child processes run with the current user's permissions and inherit the app environment. Use only trusted server commands.
- **Updates:** signed verifier utilities do not constitute a complete unattended release/update pipeline. Keep unattended core-code updates disabled.
- **No fake green:** CI success, a proof-gate PARTIAL, a skipped device test, and a live owner-machine result are different evidence levels.

See `AGENTS.md`, `WORKING-PHILOSOPHY.md`, `DECISIONS.md`, and `GATEKEEPERS.md` for binding detail.

## 6. Verification and engineering workflow

Primary commands:

```powershell
python scripts/agent_workspace.py
python scripts/fast_verify.py
python scripts/verify.py
python scripts/proof_gate.py
python scripts/verify_all.py
python scripts/map.py --write
```

- `agent_workspace.py` reports local commits, branch/base differences, paths, and uncommitted changes. It does not fetch, merge, edit, or test.
- `fast_verify.py` is the offline preflight for branch pushes: syntax for every discovered Python file, focused edge/policy/README regressions, and deterministic stress. It is not a full platform proof.
- `verify.py` runs syntax checks, unit/regression tests, stress scenarios, mutation checks, and the module organization/map check.
- `proof_gate.py` verifies capability claims and emits PROVEN/PARTIAL/FAILED/NOT PRESENT.
- `verify_all.py` checks the current machine's real platform/hardware capabilities and reports non-applicable checks as SKIP.
- `map.py --write` regenerates `docs/MAP.md` from Python source docstrings and tests. Do not hand-edit that generated file.

GitHub Actions:
- `.github/workflows/fast-checks.yml`: fast offline gate on every branch push; changed-file Ruff, diff checks, whole-tree Python syntax, focused regressions, stress, and generated-map validation.
- `.github/workflows/verify.yml`: full Linux and Windows tests, proof gates, mutation checks, and non-blocking instrument reports on PRs to `main` and pushes to `main`.
- `.github/workflows/install-check.yml`: not a required check. Installs the real `requirements.txt` on a clean Windows machine for each Python the launcher accepts (3.11 to 3.13), runs `scripts/check_install.py` after the launcher's own setup, and runs the whole suite on Linux with every package installed. Runs when a requirements or launcher file changes, on the 15th of each month, and by hand.
- `.github/workflows/native-build.yml`: not a required check. Builds `native/ultron-core` (Rust) on a Windows machine with `cargo build --locked --release`, runs its unit tests, starts the program and runs `TestHybridIPCE2E` (`tests/test_hybrid_ipc.py`) against it (a skip fails the job), and keeps the program as a 14-day download. It runs when `native/`, the workflow or the Python end of the pipe changes (`core/ipc_client.py`, `core/heartbeat.py`, `core/native_core.py`, `tests/test_hybrid_ipc.py`), on the 17th of each month and by hand. A green run shows that it compiles, that its shared audio ring and pipe answer a Python reader and client, and that a silent client is noted and not disconnected; it does not show that a frozen Ultron on a real PC is noticed (the tests start the program, not Ultron). The program is not in the repository, so the freeze watch (`docs/FREEZE_WATCH.md`, off until the owner switches it on) needs it downloaded from this check or built.
- `.github/workflows/upstream-watch.yml`: read-only. Compares Mark LVII with the pin nine times a month and keeps one issue open when it moved (see the following-Mark paragraph below).
- `.github/workflows/reviewdog.yml`: static Reviewdog/Ruff reporting.
- `.github/workflows/archive-reviewed-branches.yml`: guarded exact-SHA archive workflow. Pushes to `main` run archive-only mode; manual deletion mode checks the live tag ruleset, reviewed refs, tags, and open PRs, and never deletes `main`. After branch cleanup, archive-only runs resolve the curated candidate from its protected archive tag and verify its exact promotion SHA.

## 7. Repository hygiene

- `main` is the only permanent integration branch. Merged short-lived refs are deleted by the guarded archive workflow once their recovery tags exist; the last two went on 2026-11-12 (run 43080080807). The open feature branch `feat/provider-failover-wiring` is temporary work for PR #20.
- Twelve protected recovery tags remain under `archive/2026-11-10/`. They are history/recovery refs, not active branches.
- Do not delete or rewrite recovery tags, `main`, project history, tests, or user-owned state as generic cleanup.
- No workspace size/file-count budget is active. Keep caches, build outputs, temporary test files, and machine state out of Git because they are not auditable and may contain private data.
- Do not remove tracked historical records such as `log.txt`, `HANDOFF.md`, or `verification-results.txt` merely because they are large. Check their role and references first.
- Root pointer files `ALGORITHMS.md`, `CUSTOM_ULTRON.md`, and `PUBLISH.md` intentionally preserve old links and packaging contracts. Their full guides live under `docs/reference/`.
- `docs/MAP.md` is generated. Regenerate only when source modules/tests change.
- The repository's public landing page is `README.md`.

## 8. Current limitations and unfinished work

These limits matter. Do not advertise the product beyond them. The canonical per-combination proof status is `docs/SUPPORT_MATRIX.md`; the sandbox and worker audits behind items 2–3 are `docs/SANDBOX_AUDIT.md` and `docs/WORKER_INVENTORY.md` (both 2026-12-29).

1. **Provider failover (conversation path):** wired on 2026-11-12, pending merge, consent-first. `RoutedLLM.chat` walks the routing table's candidates: a rung that fails before it answers is rested (quota 5 min, gone-for-today, unavailable 30 min — the one-shot ladder's rests) and the next allowed rung answers; a rung that fails after words were spoken raises instead of switching. `main.py` registers every other configured LLM as a fallback rung (local first) and reads `paid_fallback_consent` / `data_fallback_consent` / `local_fallback_consent` from `config/api_keys.json`; a paid, data-sharing, or on-this-machine rung never answers without its flag, and an explicitly chosen local primary does not need one. Every cloud catalog row carries `shares_data: True` until the service's training policy is verified (fail-closed; `providers/llm_openai.py`). Provider failure text is URL/credential-scrubbed before it reaches the log (`core/routing_runtime.py` `_scrub`). Offline tests prove the logic; a live outage across real providers is still unproven (owner-machine evidence). One consent flag still covers all hosted accounts; there is no per-provider consent. PR #20.
2. **Self-change security:** temporary rehearsal is not OS-level isolation; hostile candidate code can use the current user's permissions.
3. **MCP process security:** external MCP processes are not sandboxed and inherit the parent environment.
4. **Release updates:** no complete signed publisher/downloader, production keyring, A/B updater, or supervisor/worker handoff.
7. **Hardware proof:** CI cannot verify every actual owner device, microphone, speaker, camera, GPU, DPI, browser installation, or real provider/account workflow.
8. **Independent review:** Reviewdog/Ruff are static checks. They are not a full semantic security audit or independent human review.
9. **Code review depth:** previous promotion review was risk-focused, not a line-by-line independent review of every changed line.
10. **Private owner-development repository:** it exists but is empty (no commits or files). No private development or canary workflow is active. The public repository remains the active source of truth.
11. **Merge enforcement:** verified on 2026-11-12. `main` protection was configured and read back through the GitHub API: `fast offline gate`, `linux — suite and instruments`, and `windows — the machine the claims are about` are required status checks; `enforce_admins` is false, so an administrator can push a failing commit to `main`; that is how `verify` stayed red from 2026-11-15. See `docs/TEST_AUTOMATION.md`.

## 9. Project history and branch consolidation

- The project started from `FatihMakes/Mark-LVI` and evolved through multiple feature, agent, and integration branches.
- Branch adoption/rejection rationale is preserved in `docs/BRANCH_REVIEW.md`.
- The curated candidate `ultron/curated-promotion-2026-11` was promoted as application commit `bd4b43d16fdf27b495209678ed72b41f21408d7c`.
- The original ten historical non-main tips were preserved as exact-SHA tags, then their refs were deleted in workflow run 42779866199. Two later merged PR branch tips were added to the archive list and verified in run 42830329517.
- The two merged temporary branch refs were deleted by the guarded archive workflow on 2026-11-12, [run 43080080807](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/43080080807) (PASSED; 12 recovery tags preserved). Branch list now: `main` plus the open PR #20 feature ref. Manual guarded deletion remains the only sanctioned way to remove a branch ref.
- Full SHA evidence and restore instructions are in `docs/BRANCH_ARCHIVE.md`. The adoption/rejection audit is in `docs/BRANCH_REVIEW.md`.

The GitHub About description was set on 2026-11-12 to "A voice-first desktop AI agent with computer control, web research, memory, and safety gates." and read back verified from the repository metadata.
- The separate private owner-development repository exists but is empty. It has no commits or files and is not an active canary channel. The public repository remains the active source of truth until the private workflow is deliberately configured and verified.

## 10. Upstream MARK/JARVIS resources

The original project lineage and current upstream material are documented in [`docs/UPSTREAM_RESEARCH.md`](../UPSTREAM_RESEARCH.md).

Key facts from the 2026-11-10 audit:

- Eight public repositories were returned by the FatihMakes account search. The primary current source is [`FatihMakes/Mark-LVI`](https://github.com/FatihMakes/Mark-LVI), main commit `0101e540ac4b16cc3a862d9979e08fefcc1c7a01`.
- The inspected MARK-LVI tree had 78 files. All 78 paths already existed in ULTRON. Sixteen shared files had identical blob SHAs; 62 shared files differed. All 62 changed shared paths have had focused comparisons. The four visual files are included. MediaPipe face geometry has a separate Apache 2.0 licence copy and provenance notice in `licenses/`. No whole upstream code batch was imported.
- ULTRON had 355 additional paths at the compared baseline. Its safety, planning, verification, and documentation layers must not be replaced by older upstream implementations.
- The audit covered a sample of 100 issue results and 40 PR results. It also found many community forks, but it did not review every fork or every GitHub mention.
- The current source licence is CC BY-NC 4.0. The checked-in `LICENSE` attributes the source to FatihMakes and prohibits commercial use. Preserve notices. Do not assume older snapshots or third-party assets have the same licence.
- Gesture PRs #167/#168 are candidates only. Their PR file lists did not include regression tests; they need central policy/sensor consent and model-integrity work.
- Multi-agent PR #165 was open/non-mergeable at audit and included a tracked `config/api_keys.json`. Do not import it wholesale.
- MCP, tool routing, multi-step planning, audit, and tool-description triggers already exist in ULTRON. Do not build duplicates merely because an upstream proposal asks for them.
- Upstream PR #169's morning-brief change was adopted independently: startup briefing now defaults off, saved boolean choices are preserved, and malformed values fail closed. Regression tests are in `tests/test_suite_assistant.py`.

**Following new Mark releases (added 2026-11-22).** Mark moves about every two weeks (the first line of its `readme.md` changed 12 times between 2026-06-06 and 2026-11-11) and ULTRON is a copy, not a GitHub fork, so git has no shared history to merge. `scripts/upstream_sync.py` reads upstream and says what changed and where it collides with ULTRON; a scheduled job, `.github/workflows/upstream-watch.yml` (nine times a month, on days 1, 4, 7, 10, 13, 16, 19, 22 and 25 at 06:17 UTC; the owner changed it from weekly on 2026-11-24), keeps one issue open with the answer. It applies nothing: porting waits for the owner's go, one tested slice at a time, switched off by default. Three features stay out whatever a new Mark brings (E1 news read out when ULTRON opens, E2 a news check every 30 minutes, E3 routines that run tools by themselves at launch), and the window layer (`gui/`) is adopted last. The pin, the ledger and the exclusions are `docs/upstream/PIN.json`, `docs/upstream/LEDGER.json` and `docs/upstream/EXCLUSIONS.json`; the guide is [`docs/UPSTREAM_SYNC.md`](../UPSTREAM_SYNC.md). Mark LVII (`752ff61`, 2026-11-11) was reviewed on 2026-11-22: 54 files differ. On 2026-11-24 the owner said go and four small pieces were taken (the wake word forgets what it heard, Windows scroll units, Piper voices downloaded whole or not at all, and mute that means muted: "unmute" no longer mutes); `docs/UPSTREAM_RESEARCH.md` section 10 lists what was taken and what is deferred, and the rest waits for the owner's go, a piece at a time.

Third-party asset provenance is kept separately in [`licenses/THIRD_PARTY_NOTICES.md`](../../licenses/THIRD_PARTY_NOTICES.md), with the full MediaPipe licence bundle in [`licenses/MEDIAPIPE-LICENSE.txt`](../../licenses/MEDIAPIPE-LICENSE.txt). Do not assume the root CC BY-NC licence replaces a third-party component's own terms.

The strategy is selective reuse. Review the exact source SHA and licence, compare the code against ULTRON, port the smallest useful change, and test it. See the upstream research file for the repository list, PR/issue decisions, risks, and next priorities.

## 11. Agent operating instructions for a new chat

1. Read this file, then `AGENTS.md`, `docs/AGENT_MAINTENANCE.md`, `WORKING-PHILOSOPHY.md`, `DECISIONS.md`, `ARCHITECTURE.md`, and `GATEKEEPERS.md`.
2. Inspect current main SHA, branch refs, worktree, PRs, and latest Actions results. Do not trust dates/counts copied from older handovers without rechecking.
3. Run `python scripts/agent_workspace.py` and inspect all changed/uncommitted paths before editing.
4. Follow the task-size and documentation-impact system. Medium/large work must update the canonical handoff and every affected guide before completion.
5. Preserve owner decisions and existing work. Do not add scope because an older roadmap suggested it.
6. Report exact commands, commits, CI run IDs, proof counts, failures, skipped checks, known limits, and what was not inspected.
7. No secrets, tokens, local personal files, or private machine data belong in this public repository.
8. The two repository-maintenance actions this handoff used to list — deleting the two archived merged branch refs and configuring/reading back the three required `main` status checks — are both complete and GitHub-verified (2026-11-12, runs and read-backs recorded in sections 1 and 9). Re-check the live refs before acting on any older snapshot.

## 12. Read-first navigation

1. [Repository README](../../README.md)
2. [Agent maintenance system](../AGENT_MAINTENANCE.md)
3. [MARK/JARVIS upstream research](../UPSTREAM_RESEARCH.md)
4. [Architecture](../../ARCHITECTURE.md)
5. [Owner decisions](../../DECISIONS.md)
6. [Proof status](../../GATEKEEPERS.md)
7. [Documentation index](../INDEX.md)
8. [Branch review and archive](../BRANCH_REVIEW.md), [archive restore details](../BRANCH_ARCHIVE.md)
9. [Engineering journey](../engineering/HISTORICAL_JOURNEY.md), [session record](../engineering/SESSION_LOG.md)

A new chat must be able to delete its predecessor without losing project knowledge. This file and the linked repository records are the handoff.


## 2026-12-02 — quota and cost accounting integration status

Persistent provider quota accounting and owner-priced daily cost estimation are now stacked in PR #67 on top of the reconciled PR #66 branch. Cost prices remain owner-supplied; unknown models are unpriced rather than treated as free. Cost warning events include every newly crossed threshold, including a single request crossing both the warning percentage and the 100% cap. Configured warning percentages from 1 through 100 are retained across ledger reload.

The code is not yet verified by a fresh hosted run. No local tests were executed in the remote GitHub-only environment. The generated module map still needs regeneration in a checkout. Do not treat these PRs as complete until fast, Linux and Windows checks pass.

Undo restore security remains separate and blocked: path-based checks followed by path-based mutation leave a TOCTOU race. PR #63 remains draft and must not be merged until the implementation closes that race or fails closed.


## 2026-12-02 — accounting integration follow-up

PR #67 is the combined quota-ledger and owner-priced cost-meter integration targeting main. The accounting stack preserves the reconciled quota implementation and adds explicit-price cost estimates, multiple threshold events per request, and persistent custom warning thresholds. A follow-up audit fixed zero-cap semantics: zero is now a valid zero-spend cap; null disables cap warnings. Positive caps below six-decimal storage precision fail closed. Regression tests were added for both conditions.

The usage/cost guide is indexed, and ARCHITECTURE.md now lists quota_ledger.json and cost_ledger.json with their bounds. The generated module map remains pending regeneration. Local tests were not run. Hosted fast verification must be checked against the final PR head; full Linux/Windows verification remains required. PR #63 remains a separate security blocker because path-based undo mutations retain a TOCTOU race.


The fast offline preflight was strengthened to execute the quota/routing accounting and cost-accounting regression suites. This prevents future branch pushes from receiving a fast-gate pass without exercising the accounting features. The full Linux/Windows suite remains a separate required gate.


**Fast verification — PASS.** GitHub Actions run 46935600580 passed on `78238ef1dfe31ad2fe288d9f916dfc2544ef3493`: 8/8 groups, 378 Python files parsed, 25.26 seconds, 0 provider/model requests. It included quota/routing and cost-accounting regressions and generated module-map validation. This is not the full Linux/Windows gate or owner-machine proof.


The fast offline gate now includes three accounting suites: `test_routing.py`, `test_routing_runtime.py`, and `test_cost_accounting.py`. This exercises quota state, routed warning delivery, and cost thresholds on branch updates. Run 46935600580 passed the previous fast-gate scope; a fresh run is required after adding the runtime suite.


The fast runtime gate now tests only the isolated routed cost-warning callback and OpenAI-compatible usage opt-in paths. The full Gemini Live host integration test imports main.py and remains in the full Linux/Windows suite, where PyQt6 and the app dependencies are installed. A first broad runtime test attempt failed due a stale warning fixture and missing fast-runner httpx; both are corrected in the latest branch. Verify the final head before promotion.


The isolated runtime accounting regressions now pass, including the cost-warning callback and OpenAI usage opt-in tests. The fast job's only failure on head 55f827 was stale docs/MAP.md; it was regenerated from the runner's actual `scripts/map.py --write` output and committed as 0aea244d. The full Linux/Windows jobs were cancelled during dependency installation, so platform verification is still unproven. CodeFactor and Kilo Code Review findings need inspection before promotion.


Current verification boundary: accounting and targeted runtime tests passed in a prior fast run; final-head fast validation is pending. Linux/Windows workflows were cancelled during dependency installation, so platform compatibility is unproven. CodeFactor reports one minor issue, Kilo review did not run due insufficient credits, and Reviewdog surfaced two broad-exception findings. The combined PR remains unmerged.
