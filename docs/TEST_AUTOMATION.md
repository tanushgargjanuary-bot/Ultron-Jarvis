# Test automation and verification lanes

## Purpose

Every branch update needs quick feedback. A complete ULTRON verification run is more expensive because it installs UI and platform dependencies, exercises the full unit suite, performs seeded stress and mutation checks, and evaluates platform-specific proof claims.

The repository uses three lanes. The fast lane runs on every branch push. The full lane runs on pushes to **main** and pull requests that target **main**. The third, the fresh-install lane, is not a required check: it runs when a requirements or launcher file changes, once a month, and by hand.

## Phase 2 PR #78 verification snapshot — 2026-12-03

Tested head: `1aa624e2ade16bcb54ec95ad479981718f292ff0`.

- Fast push gate [47166696446](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47166696446), PR fast gate [47166709716](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47166709716), and Reviewdog [47166709794](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47166709794): passed.
- Full Linux/Windows run [47166709810](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47166709810): both jobs passed.
- Linux: 3,189 tests, 1,000 stress scenarios, 15 targeted seeded mutations, migration checks passed; proof gate 24 PROVEN / 13 PARTIAL.
- Windows: 3,189 tests split into 1,595 and 1,594 test shards, 1,000 stress scenarios, 15 targeted seeded mutations, migration checks passed; proof gate 28 PROVEN / 9 PARTIAL.
- Optional Linux instrument report: 17 passed, 2 failed, 15 skipped. The two failures are hosted-runner limitations (no display and no PulseAudio server). Windows native capability report: 24 passed, 0 failed, 12 skipped.
- Hosted PARTIAL/SKIPPED results are not owner-machine proof. The real HUD approval interaction, audio, camera, display, desktop control and live provider checks remain separate.

Latest inspected code merge: `main` at PR #76 merge commit `0f5e4486df1ff8cb14c23ca98f8d30a5316e3a44` (2026-12-03). PR #76 is merged; post-merge full Linux/Windows run [47136874710](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47136874710) was still running when this snapshot was prepared.

- Final PR-head full run [47134907854](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47134907854) passed: 3,162 tests, 1,000 stress scenarios and 15 targeted mutations on each platform. Linux proof gate: 24 PROVEN / 13 PARTIAL. Windows: 28 PROVEN / 9 PARTIAL.
- Windows `scripts/verify.py` took 401.8 seconds versus the approximately 607-second serial baseline, saving about 205 seconds (33.8%). The two regression shards took 294.170s and 348.342s; the 1,000-scenario stress suite passed.
- Push fast gate [47134899971](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47134899971), PR fast gate [47134907881](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47134907881), Reviewdog [47134908234](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47134908234), post-merge fast gate [47136874673](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47136874673), and archive workflow [47136874691](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47136874691) passed.
- Linux optional instrument report had 17 passed, 2 non-blocking failures (no display and no PulseAudio server), and 15 skipped. Windows capability report had 24 passed, 0 failed, and 12 skipped. These reports do not replace owner-machine checks.

These workflows produce automatic status checks, and `main` requires them: `GET /repos/<owner>/<repo>/branches/main`, read on 2026-11-20, reports `main` as protected with the three required status checks `fast offline gate`, `linux — suite and instruments` and `windows — the machine the claims are about`, at `enforcement_level: non_admins`. A pull request whose checks fail is therefore blocked for everyone who is not an administrator. Administrators are not bound (`enforce_admins` was read back as false on 2026-11-12, see `docs/specifications/SYSTEM_OVERVIEW.md`), so an administrator can push straight to `main` and the checks then only report. That has happened: every `verify` run on `main` from 2026-11-15 to 2026-11-20 (14 failed, 8 cancelled by the next push) is a push event, and GitHub lets a commit reach a branch that requires checks by direct push only when the pusher is exempt from the rule. The audit of 2026-11-11 could not read branch protection (HTTP 403) and recorded the enforcement as unverified; the full protection record (`/branches/main/protection`) still returns 403 to the integration used on 2026-11-20, so `enforce_admins` was not re-read then.

## Lane 1 — fast branch gate

Workflow: **.github/workflows/fast-checks.yml**
Runner: Ubuntu, Python 3.12
Hard job limit: 8 minutes
Local command: **python scripts/fast_verify.py**

The workflow:
1. Checks out the commit with Git history so it can identify the exact update range.
2. Runs **git diff --check** for whitespace and conflict-marker errors.
3. Runs the lint ratchet (`scripts/lint_ratchet.py`): Ruff with rules `E4,E7,E9,F` on every changed Python file, compared with the same file at the base of the change. A file may not have more findings of a rule than it had, and a new file starts at zero; findings a file already had do not fail a change that did not make them. The comparison is a count per file and rule, so a change that fixes one finding and adds another of the same rule passes. It exits 2, and the step fails, if Ruff or Git cannot be run. Before this, every finding in a touched file failed the gate (`ui.py` has 97), so a one-line change there could not pass without cleaning the whole file. Locally: `python scripts/lint_ratchet.py --base origin/main`.
4. Runs the offline fast verification script.
5. Regenerates the module/test map and fails when the committed `docs/MAP.md` is stale.
6. Cancels an older in-progress run for the same branch or pull request when a newer update arrives.

The workflow installs Ruff (the version pinned in `requirements-dev.txt`) for the lint ratchet, plus `requests` and `jsonschema` for imports used by the existing stress suite. These packages are not used to make live provider or model requests.

The Python fast verification script:
- reads tracked and untracked, non-ignored paths through Git's NUL-delimited output;
- rejects malformed, duplicate, missing, symlinked, and path-traversing Python paths;
- parses every discovered Python file without importing it;
- verifies that the generated `docs/MAP.md` matches the current source/test tree;
- tests its own path, syntax, timeout, missing-executable, and nonzero-exit handling;
- runs the policy/confirmation regression tests;
- runs provider quota/routing tests, focused routed-runtime warning-callback and OpenAI usage-opt-in tests, and owner-priced cost-accounting tests; the UI-dependent Gemini Live host integration remains in the full suite;
- checks README path and claim contracts;
- runs the tool dispatch smoke test (`tests/test_dispatch_smoke.py`): every plugin in `plugins/` called
  through the real dispatcher with the arguments a model would send, so a fault on the path every tool
  takes fails here and not only on Windows;
- runs the deterministic repair stress suite.

The existing stress suite covers 1,000 seeded scenarios across input normalization, bounded-output rejection, workspace escape attempts, quarantine after ambiguous failures, abstention on unreviewed inputs, literal filename preservation, cross-workspace abstention, expired reviews, and repeated lifecycle/rollback behavior.

This lane is deliberately offline. It does not call a live model, provider API, or paid service. It does not prove Windows UI behavior or physical hardware behavior.

## Lane 2 — full regression and platform gate

Workflow: **.github/workflows/verify.yml**
Triggers: push to **main**, pull request targeting **main**, or manual dispatch.

It retains the existing deeper checks:
- complete Python syntax and unit/regression suite;
- upstream provider/UI self-tests;
- the seeded stress suite;
- 15 targeted mutation checks;
- module organization checks;
- proof gate on Linux and Windows;
- Windows-native and platform-aware instrument checks;
- machine-dependent skips and limitations recorded in the Actions output and artifacts.

The full suite has not been removed or weakened. It now runs on the integration path, not on every exploratory feature-branch push.

On Windows, the module-isolated regression shards and deterministic 1,000-scenario stress suite run concurrently in separate processes. Assertions, inputs and later verification stages are unchanged. Retain this optimization only with measured wall-time improvement and passing exact-head Linux/Windows checks.

## Lane 3 — fresh install (not a required check)

Workflow: **.github/workflows/install-check.yml**
Triggers: a push to **main** or a pull request that changes `requirements.txt`, `requirements-dev.txt`, `setup.py`, `scripts/bootstrap.py`, `scripts/check_install.py`, `run.bat`, `run.ps1` or the workflow itself; the 15th of every month; manual dispatch.

Why it exists: lanes 1 and 2 install a short list written into the workflow, never `requirements.txt`. A change to that file, or a dependency that shipped a bad release inside its allowed range, was never installed by anything, so a green run said nothing about whether a fresh clone installs. Dependabot's #34 showed it: on Python 3.11 its file could not be installed at all, and every check was green.

- `install`: a clean Windows machine for each Python the launcher accepts (read from `MIN_PY` and `MAX_PY` in `scripts/bootstrap.py`, which a test keeps in step). It runs `scripts/bootstrap.py` exactly as `run.bat` does, then `scripts/check_install.py`, because the launcher lets an optional package fail to install and still exits 0. The job summary lists what a fresh install gets today.
- `suite`: Linux with every package installed (`requirements.txt` and `requirements-dev.txt`), running the whole suite. The short list installs only what the suite imports, so a problem that needs the other packages to show itself is looked for here.

First run on GitHub, 2026-11-25 (run 45648162971): all four jobs passed. Neither job is a required check, on purpose: a slow or failing install must not block an unrelated merge. Read them on any pull request that touches a requirements file, and before merging one.

## Lane 4 — the Rust helper builds (not a required check)

Workflow: **.github/workflows/native-build.yml**
Triggers: a push to **main** or a pull request that changes anything under `native/`, the workflow itself, or the Python end of the pipe (`core/ipc_client.py`, `core/heartbeat.py`, `core/native_core.py`, `tests/test_hybrid_ipc.py`); the 17th of every month; manual dispatch.

Why it exists: `native/ultron-core` is a Rust program that Ultron starts only when the owner switches the freeze watch on (`docs/FREEZE_WATCH.md`), and from its first commit on 2026-11-15 nothing built it (the notes beside it said "NOT COMPILED, NOT RUN"). The owner kept it on 2026-11-27 ("I think it may be needed") and asked for it to be built and for a check that keeps it building.

- `build` (Windows, because the crate uses Win32): `cargo build --locked --release` from the versions in `Cargo.lock`; the crate's own unit tests (`cargo test --locked`); then the program it built is started and `TestHybridIPCE2E` in `tests/test_hybrid_ipc.py` runs against it. One test opens the shared audio ring from Python, connects to the named pipe, sends a heartbeat, checks that the heartbeat comes back, and ends the session. Three more start the program with its options: a client that goes silent is noted once (`[Watch] STALL`) and not disconnected, then `[Watch] RECOVERED` when it speaks again, and the program ends with its one session; a program nobody connects to ends by itself; an option it does not know is refused. They skip without a binary, and a skip fails the job. The program is kept as a download for 14 days (`ultron-core-windows-x64`).

First run on GitHub, 2026-11-27 (run 46031967963): green. Rust 1.100.0 on the `windows-2025-vs2026` image; the release build took 1 min 34 s with no warning, 9 unit tests passed, the end-to-end test ran in about a second and did not skip. The whole job took under 3 minutes. It is not a required check, on purpose. What it does not show: that a frozen Ultron on a real PC is noticed (the tests drive the program with a Python client and do not start Ultron); and anything about the rollback, blue/green swap, job-object limits and sealer, which are compiled and not run.

`tests/test_native_build_check.py` holds the workflow to what it says, and holds the lock file and the ring header to the manifest and to the Python reader, so that a drift fails the fast gate in seconds and not after a Windows build.

## Local use

Run the quick preflight before committing or pushing:

    python scripts/fast_verify.py

Run the complete offline and regression suite before proposing an integration:

    python scripts/verify.py
    python scripts/proof_gate.py

Run the machine verifier on the actual target computer when the change depends on Windows, display, audio, camera, browser, GPU, or installed applications:

    python scripts/verify_all.py

To see whether `requirements.txt` really installed in the environment you are in (it installs nothing):

    python scripts/check_install.py

A fast pass is not a full pass. A skipped hardware check is not a pass. A green CI result proves only the checks that actually ran on that commit and runner.

## Branch and merge policy

- **main** is the only permanent integration branch.
- Main-only work is the default for small, low-risk, non-parallel changes when the owner authorizes it.
- Use a short-lived branch only when isolation, parallel work, or rollback risk provides a clear benefit.
- Every temporary branch must have a narrow scope and target **main**. Never create permanent branches for agents or models.
- A branch push runs the fast gate. A PR to **main** runs both fast and full verification. A push to **main** runs both the fast and full gates.
- Delete temporary branches after successful integration. Preserve protected archive tags and historical project records.

## Merge-blocking status checks

To make the test system a hard merge gate, configure branch protection for `main` to require these exact status checks:

- `fast offline gate`
- `linux — suite and instruments`
- `windows — the machine the claims are about`

The fast gate also runs on every branch push. The full checks run on pull requests to `main` and pushes to `main`. Verify the required-check list in GitHub after changing repository settings; it was read back on 2026-11-12 and on 2026-11-20 (above). It does not stop an administrator pushing a failing commit to `main`, and the red streak of 2026-11-15 shows it happening: turning on "do not allow bypassing the above settings" is the owner's decision.

## Failure handling

- A failed fast check fails the workflow. Read the first failing step and reproduce it locally.
- A timeout is a failure, not a skip.
- A missing executable is a failure, not a pass.
- A malformed or unsafe source inventory is a failure, not an empty test run.
- Do not bypass a failure with **continue-on-error**, a false-positive filter, or a weaker assertion.
- Review the exact commit SHA and workflow run. Do not treat an older green run as evidence for a later push.

## Verification snapshot — 2026-12-29

Evidence gathered for this snapshot (dated; proves those heads only):

- Round-29 draft PR head (malformed-input hardening): verify run
  [52520506754](https://github.com/tanushgargjanuary-bot/Ultron-Jarvis/actions/runs/52520506754)
  — Linux suite, Windows suite and both browser proof jobs passed;
  fast gate run 52520498328 passed.
- Round-30 draft PR head (Groq transport retirement): verify run
  [52525310774](https://github.com/tanushgargjanuary-bot/Ultron-Jarvis/actions/runs/52525310774)
  — same four jobs passed; fast gate run 52525310884 passed.
- Both are PR-head runs against `main` at `d34b426`, not post-merge
  `main` runs; treat them as dated evidence for those heads.
- Branch protection re-read attempted 2026-12-29 via the integration
  identity: still HTTP 403 (as on 2026-11-11). The last successful
  read (2026-11-20) reported `main` protected with the three required
  checks (`fast offline gate`, `linux — suite and instruments`,
  `windows — the machine the claims are about`), `enforcement_level:
  non_admins`, and administrators exempt (`enforce_admins` false, read
  2026-11-12). Unchanged-by-us; re-verify in GitHub settings if in
  doubt.
- Browser proof installs `playwright>=1.48,<2` and runs the bundled
  headless Chromium (`playwright install --with-deps chromium`) —
  the same Playwright library and Chromium engine the app's browser
  action uses. Installed Chrome/Edge channel browsers are NOT
  exercised; they remain owner-machine rows in
  `docs/SUPPORT_MATRIX.md`.
- Fresh-install coverage installs the real `requirements.txt`:
  Windows matrix Python 3.11/3.12/3.13 and a Linux 3.12
  full-install suite job (`install-check.yml`), every requirements
  line checked by `scripts/check_install.py`.
- Skip semantics: Qt/hardware-adjacent tests skip where the runner
  lacks the device/display; a skip is reported as PARTIAL/SKIPPED by
  the proof gate, never counted as a pass. Hosted instrument reports
  remain non-blocking and are not hardware proof.

## Coverage map (summary)

Exact job wiring lives in the workflow files; the per-capability
reading is `docs/SUPPORT_MATRIX.md`. Summary of what each lane proves:

| Lane | Workflow | Proves | Does not prove |
|---|---|---|---|
| Fast branch gate | `fast-checks.yml` (3.12) | Parse/map integrity, lint ratchet, offline unit subset | Platform behaviour |
| Full verify | `verify.yml` (3.12, Linux + Windows) | Full suite, stress, mutations, proof gate on hosted runners | Owner hardware, live providers, real desktop session |
| Browser proof | `verify.yml` browser jobs | Playwright + bundled Chromium claim must be PROVEN | Installed Chrome/Edge channels |
| Fresh install | `install-check.yml` | Real `requirements.txt` installs (Win 3.11–3.13, Linux 3.12 suite) | Runtime behaviour beyond import/suite on 3.12 |
| Native/Rust | `rust.yml`, `native-build.yml`, verify native steps | Rust/sidecar build + tests | Target-PC runtime |

**Documented gap (no new pipeline added):** no full-suite job runs
Python 3.11 or 3.13 — those versions are covered by the fresh-install
lane on Windows only. Recorded here rather than papered over with a
new matrix workflow; closing it is a one-line `verify.yml` matrix
change for the owner to approve.
