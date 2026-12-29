# Sandbox audit — resource containment is not isolation (issue #153)

Measured 2026-12-29 on Linux (the CI/dev platform available here).
Windows rows are from code reading of the Job Object path and are
marked as such; nothing Windows-only was executed for this audit.
Every escape below is pinned by a live test in
`tests/test_sandbox.py::SandboxIsolationTests` — when the #165 work
lands, those tests are the tripwires that must flip.

## The blunt version

`core/sandbox.py::run_sandboxed` bounds **resources** (memory,
process count on Windows, wall-clock timeout). It does not confine
**authority**: sandboxed code runs as the same user, can read and
write the whole filesystem the user can, inherits the environment,
and can use the network. Calling rehearsal or candidate-test
execution "sandboxed" without that sentence next to it overclaims.
`README.md` already carries the sentence for rehearsal; this file is
the evidence behind it and the gap list for issue #165.

## What exists, entry point by entry point

| Entry point | Boundary applied | Evidence |
|---|---|---|
| `core/code_checks.py::run_tests` (candidate test runs) | `run_sandboxed` with `env=dict(os.environ, CI=1, PYTHONDONTWRITEBYTECODE=1, QT_QPA_PLATFORM=offscreen, PYTHONIOENCODING=utf-8)` | Full owner environment inherited plus four overrides — any key/secret in the parent env is visible to candidate tests |
| `core/self_change.py::rehearse` | **None** — `subprocess.run(...)` directly in a temporary copy | Rehearsal code runs with full user rights; the temp copy is hygiene, not confinement |
| `core/sandbox.py::run_sandboxed` (POSIX) | `RLIMIT_AS` via `preexec_fn`; timeout `kill()`s the direct child | No `setsid`/process-group: grandchildren survive a timeout (measured below) |
| `core/sandbox.py::JobSandbox` (Windows) | Job Object: `KILL_ON_JOB_CLOSE`, `ACTIVE_PROCESS` limit, `JOB_MEMORY` limit; child assigned **after** `Popen` | Tree dies on job close, but there is a spawn→assign window; no FS/network/env control (by inspection) |

Other `subprocess.run`/`Popen` sites in `core/` (app resolution,
installers, Ollama serve, sidecar, AT-SPI sidecar) run fixed,
app-chosen commands — they are not candidate-code paths and are not
claimed as sandboxed anywhere.

## Capability matrix (measured on Linux, 2026-12-29)

| Control | Linux result | Windows result |
|---|---|---|
| Wall-clock timeout kills direct child | Proven (`timed_out=True`, rc −1) | Same code path (by inspection) |
| Whole process-tree cleanup on timeout | **Fails**: grandchild outlives the killed child and completes its side effect | Job Object `KILL_ON_JOB_CLOSE` should reap the tree on context exit (by inspection, unmeasured) |
| Memory bound | Proven: 512 MiB allocation under a 64 MiB cap dies with `MemoryError` | `JOB_MEMORY` configured (by inspection) |
| Process-count bound | **Absent** on POSIX | `ACTIVE_PROCESS` limit configured (by inspection) |
| Filesystem visibility / writes outside workspace | **No confinement**: child read `../secret.txt` and wrote `../escape.txt` outside its cwd | No confinement by inspection |
| Environment / credentials | **Inherited**: parent marker env var visible to child with `env=None`; `code_checks` passes the full environment explicitly | Inherited likewise (by inspection) |
| Network | **No policy**: child connected to a loopback listener | No policy by inspection |
| Separate user identity | None | None |
| Cleanup after parent crash | POSIX: orphaned grandchildren persist (same mechanism as the timeout escape) | Job close kills the tree only if the handle is closed; a crashed parent leaks the handle until the OS reaps it (by inspection) |

## Threat model (one paragraph)

The realistic adversary is generated/candidate code (self-change
rehearsal, candidate test runs) that is wrong or hostile. Today such
code can read any file the owner can (including credential stores),
write anywhere, exfiltrate over the network, and — on POSIX — leave
behind processes that survive the timeout. Resource caps stop
accidents (runaway memory, infinite loops at the top level); they do
not stop a deliberate escape. The Windows Job Object is stronger on
tree cleanup and process count, equal on FS/network/env.

## Smallest honest design (feeds issue #165; no new dependency)

1. Disposable worker process with a **sanitized environment**
   (allowlist, never `os.environ` wholesale) — fixes the credential
   inheritance in both `run_sandboxed` callers.
2. **Process-group kill on POSIX** (`start_new_session=True` +
   `os.killpg`) and keep Job Object tree-kill on Windows; measure
   spawn→assign race or assign via `PROC_THREAD_ATTRIBUTE_JOB_LIST`
   if it matters for the chosen threat level.
3. Run candidate code with **cwd in the copied workspace and a
   deny-by-default write policy** enforced by the OS where available
   (Windows restricted token / POSIX `unshare` mount namespace);
   where the platform cannot provide it, **fail closed**: refuse to
   execute generated code and say why, instead of describing limits
   as isolation.
4. Network: deny by default at the worker boundary where the OS
   allows; loopback-only exceptions enumerated, not assumed.
5. Flip the six `SandboxIsolationTests` tripwires one by one as each
   control lands; the audit is done when they assert confinement.

Until then, every user-facing sentence about rehearsal/sandboxing
must carry the qualification already present in `README.md`:
candidate code runs with the current user's OS permissions.
