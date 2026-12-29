# Worker inventory — owners, shutdown, proof (issue #155)

Every long-lived thread, task, timer, executor and child process in
the runtime paths, traced 2026-12-29. "Proof" points at the test or
structural property that backs the shutdown claim; anything without
one is listed as a gap, not a claim. Bounded-shutdown tests for the
non-Qt primitives live in `tests/test_worker_lifecycle.py`; the
sandbox timeout behaviour of subprocess children is in
`tests/test_sandbox.py`.

## Asyncio tasks (event-loop owned)

| Site | Owner | Shutdown | Cancellation / deadline | Error channel | Side effects | Proof |
|---|---|---|---|---|---|---|
| Session `TaskGroup` (`main.py` ~3352: reconnect, stall watch, send/receive/play audio, monitors, warmup, briefing) | The group itself | Group exit cancels children | Structured cancellation; no per-task deadline | Group propagates | Yes (tools, audio) | Structural (TaskGroup semantics) |
| Held loops `digest`, `process-watch`, `freeze-watch` (`main.py` ~3205) via `core/background_tasks.hold` | Caller's set + `core.failures` note | Cancelled with session shutdown | Cooperative cancel; set membership until done | `failures.note` on error | Watchers observe; digest writes session files | `test_worker_lifecycle.HoldOwnershipTests` |
| Heartbeat emitter loop (`core/heartbeat.py`) | `HeartbeatEmitter._task` | `stop()` cancels + gathers | Bounded: cancel awaited, caller-cancel not swallowed | `failures.note` (outage start/end only) | IPC pings only | `test_worker_lifecycle.HeartbeatLifecycleTests` (incl. idempotent stop, unreachable-supervisor start = False) |
| Fire-and-forget `create_task`: shutdown helper (`main.py` ~392), `_do_shutdown` (~1775), camera close (~2262), news delivery (~2562), session-summary save (~3589) | **Nobody** — bare loop references | Loop keeps only a weak reference; may be GC'd or outlive its intent | None recorded | "Task exception was never retrieved" at loop close | Camera close, save = yes | **Gap G1** |

## Threads

| Site | Owner | Shutdown | Deadline | Side effects | Proof / gap |
|---|---|---|---|---|---|
| Voice runner (`main.py` ~3651, daemon thread running `asyncio.run(jarvis.run())`) | Process lifetime | Daemon: dies with interpreter exit; window close path calls `_boot_guard("mark_healthy")` after `mainloop` returns | None (no join) | Yes — owns the session loop | Structural; abrupt-exit behaviour is #148-adjacent |
| Tool executor `ThreadPoolExecutor(max_workers=32, "jarvis")` (`main.py` ~1164) behind `core/tool_gateway.py` | `ToolGateway` | Executor lifecycle with the app; **a timed-out call's thread keeps running** — `wait_for` cancels the await, not the thread | Per-call timeout only (thread unbounded) | Yes — sync handlers | **Gap → issue #148** (unknown-outcome semantics owed there) |
| UI daemon threads (`ui.py` ~1544, 2318 health-check, 2852 audio-volume, 2913 audio-test, 3548, 3574, 4423, 4831) | Each feature | Daemon threads; **never joined**, never touch Qt (mailbox/counter pattern, AGENTS.md rule) | Work itself is bounded by its operation | Reads/providers; none may touch widgets | No-Qt-touch is rule + review; teardown-under-thread is the historical crash class (see SYSTEM_OVERVIEW §8) — Qt suites in CI, not local proof |
| Confirmation worker (`core/confirm.py` ~151, daemon per banner) | `confirm.request` caller | Ends when the banner resolves or times out | Human-paced; `TIMEOUT_SECONDS` in the caller | None (callbacks run guarded by caller) | Behavioural suites (`test_prompt_gate`, boundary guard) |
| Custom Jarvis job thread (`custom_jarvis/service.py` ~403, daemon, `busy` lock) | `CustomService` | Daemon; serialized by `busy` lock, state queryable via `background_status` | Planner-internal | Yes — gated tool execution | `test_exemption_gates` (approval paths) |
| Health-repair thread (`custom_jarvis/health_center.py` ~310, daemon, named per job) | `HealthCenter` job record | Daemon; job status persisted (`queued → …`) | Repair-internal | File writes **after approval gate** | Job-state machine; thread itself unjoined (gap G2, low risk: status is durable) |
| "ultron-ship" thread (`custom_jarvis/service.py` ~267, daemon) | `CustomService` | Daemon | Internal | Ship/publish path behind approval | Unjoined (gap G2) |
| MCP pipe readers ×2 + closer + writer (`custom_jarvis/mcp_client.py` ~419/467/589, daemon) | `MCPClient` | `close()` joins via closer thread and closes streams | Stream-bound | MCP server I/O | `close_all` exists; teardown timing untested locally |
| Browser control thread (`actions/browser_control.py` ~566, daemon, own event loop) | `BrowserController` | `close()` stops loop; start waits ≤20 s for readiness | 20 s readiness bound | Browser processes | `close`/`close_all` present; loop-thread join by close path |
| TTS provider threads (`providers/tts_piper.py` ~174, `providers/tts_system.py` ~152, daemon) | Provider instance | Daemon speech workers | Utterance-bound | Audio out | Unjoined (gap G2) |

## Qt timers (main-thread owned)

`ui.py` timers (~438, ~595 animation, ~874, ~944 diagnostics,
~3306 live panel, ~4548 dismiss, ~5099 clock, ~5105 metrics) are
children of their widgets/panels: destroyed with the parent or the
`QApplication`, they can only fire on the UI thread, and the
diagnostics timer demonstrably relies on that ownership. No worker
thread may emit into them (AGENTS.md; the #175 mailbox drains on the
UI thread). Proof: structural + hosted Qt suites; not runnable in
the offline sandbox.

## Child processes

| Site | Owner | Shutdown | Side effects | Proof / gap |
|---|---|---|---|---|
| Sidecar feed (`core/sidecar.py`, `SidecarFeed.stop`) | `main` process-watch | `terminate()` → wait 5 s → `kill()` | Watches processes | `test_worker_lifecycle.SidecarStopTests` (bounded, idempotent) |
| Sandboxed candidate runs (`core/sandbox.run_sandboxed`) | `code_checks` | Timeout kills direct child; **POSIX grandchildren survive** | Candidate code | `tests/test_sandbox.py` incl. isolation tripwires → `docs/SANDBOX_AUDIT.md`, fix in #165 |
| Self-change rehearsal (`core/self_change.py` ~446/485 `subprocess.run`) | `self_change` | `subprocess.run` timeout; direct child only | Candidate code, **no sandbox wrapper** | Gap recorded in SANDBOX_AUDIT |
| MCP servers (`custom_jarvis/mcp_client.py` ~404) | `MCPClient` | `close()` / `close_all()` | External servers, inherited env (SYSTEM_OVERVIEW §8.3) | Unjoined readers above |
| Browser launches (`actions/browser_control.py` ~484/505; `custom_jarvis/tools.py` ~1054 app launches) | Browser/app tools | `close_all` for browsers; launches are fire-and-forget by design | Opens apps/browsers | Launch ≠ ownership; recorded so nobody assumes reaping |
| `ollama serve` (`core/llm_client.py` ~117) | App lifecycle (detached) | Left running by design (local model server) | Local inference | Intentional; document, don't reap |
| Native supervisor (`core/native_core.py` ~133), local fallback probe (`custom_jarvis/local_fallback.py` ~166, no shell) | App lifecycle | Supervisor is the parent; fallback probe is short-lived | Heartbeat IPC / detection | — |
| Shell/tool commands (`custom_jarvis/tools.py` ~508) | Tool call | Bounded `Popen` + communicate timeouts in the tool path | Commands (gated upstream) | Timeout-thread caveat = #148 |

## Gaps found (ranked)

- **G1 — unowned fire-and-forget tasks** (`main.py` ~392/2262/2562/3589):
  bare `asyncio.create_task` loses its strong reference and its error
  channel. Fix direction: route through `background_tasks.hold` like
  the digest/watch loops. Not done here — behaviour-adjacent, needs
  its own change with tests.
- **G2 — unjoined daemon threads** (health-repair, ultron-ship, TTS,
  UI feature workers): daemon exit + no-Qt-touch rules bound the
  blast radius, but nothing *proves* a named thread finished before
  interpreter teardown. Acceptable today only because results are
  durable (job records) or read-only (probes).
- **G3 — gateway timeout ≠ stopped thread** (executor above):
  tracked as issue #148; this inventory deliberately does not
  redesign it.
- **G4 — POSIX grandchild survival** on timeout: tracked as #165
  via `docs/SANDBOX_AUDIT.md`.

No global refactor is proposed from this inventory; each gap goes
through its issue with a failing test first.
