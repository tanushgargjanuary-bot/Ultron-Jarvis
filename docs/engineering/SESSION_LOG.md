# Session Log (Trimmed)

## 2026-12-29 — Malformed tool calls refuse closed (#147); whole-tool exemptions proven at their own gates (#145); tracked logs carry no secret shapes (#158)

**Problem.** Three more AI-filed reviews. #147: policy.decide converts
exceptions into guarded denials, but the layer around it was unproven —
and one hole was live: a non-string file_processor action (5, ["run"],
{...}) missed the boundary guard's execute list and rode its
missing-source pass into a routine allow; with main's upload fill-in the
handler's unknown-action path could then run unconfirmed. Non-mapping
arguments were denied only by accident (guard AttributeError), and a
guarded call whose arguments cannot be JSON-frozen raised out of dispatch
instead of refusing in words. #145: custom_jarvis and system_prompt skip
the tier tables via policy.BYPASS_TOOLS on the claim that each carries its
own gate — comments are not proof. #158: log.txt is tracked by design and
needed a finding to stand on, not a suspicion.

**Done.** #147 at the unprotected boundary (core/custom_gate.py, no
protected file touched): the guard refuses non-mapping arguments and a
non-string action on file_processor in words; dispatch catches the freeze
failure and returns the refusal — every malformed shape executes nothing
and prompts for nothing it cannot freeze. tests/test_policy_malformed.py:
18 denied shapes (unknown/unicode/None tool names, int/list/dict/bytes
actions, list/str args, hostile mapping), decide-never-raises, known-good
tiers pinned, and a tripwire that no runtime authorization path reads
policy.classify (only actions/reasoning.py's informational query does;
nothing executes on it). #145 (tests/test_exemption_gates.py):
ControlledRegistry blocks every mutation and unknown name without an
approving callback — in preview and when cancelled — and runs once when
approved; service.approve refuses with no player, refuses while a banner
is pending, and is decided only by its test override; a forged
channel=panel first confirmation on system_prompt applies nothing and
still needs the button press. The reachable operation inventory under
the exemption is the planner's internal tool registry (read-only set
{read_file, list_dir, find_files, get_active_window, take_screenshot,
background_status, web_search, fetch_web_page}, everything else through
service.approve -> confirm panel) and prompt_editor's two-stage
stage/confirm where the panel re-digests the proposal before applying.
Narrowing BYPASS_TOOLS itself stays an owner decision recorded in the
proposal file; behavior and UX are unchanged either way today. #158
(tests/test_tracked_log_secrets.py): log.txt, CHANGELOG.md and
SESSION_LOG.md are clean under the crash reporter's own redactor;
runtime logs/ is git-ignored; nine synthetic dummy shapes (API key, AQ.
shape, ghp_/pat_, sk-, Bearer, api_key JSON, password=, x-goog-api-key
header) all scrub to <removed>. Classification of the original findings:
false positives — log.txt is the intentional tracked build record and
carries only MARK lines; no real secret was found anywhere and none is
reproduced here.

**Evidence.** New suites test_policy_malformed (13 tests),
test_exemption_gates (13), test_tracked_log_secrets (3) plus neighbours
(prompt gate, self-modify gate, boundary guard): 89 tests OK locally
(Qt-dependent subtests skip off-Windows, run in CI); fast_verify 12/12;
lint ratchet clean vs the round-28 merge.

**Next.** Owner merges this round's draft. #145's exemption question is
the owner's call in POLICY_PATCH_PROPOSAL.md ("held" note). AQ.
Stage-2 diagnostics still await owner-run output — unchanged.

## 2026-12-29 — One confirmation, one execution (#179 receipts); policy drift pinned by tripwires (#176/#180)

**Problem.** The remaining precise reports from today's AI reviews.
Restart/shutdown/toggle_wifi asked twice: the outer gate banner, then the
handler's own gate parked again — after the first CONFIRM nothing had
happened, yet the log already read "Confirmed". The computer_settings
policy table names twelve actions that do not exist while 53 real ones
(volume/brightness/window actions among them) fall through to a
misleading guarded banner, hidden by a test asserting a fabricated
"volume" action. Nine discovered tools sit in no policy table at all, so
read-only calls banner as "unclassified". core/policy.py stays protected:
#176/#180 table fixes are hunks 4-5 of
docs/engineering/POLICY_PATCH_PROPOSAL.md; #179 needed no protected change.

**Done.** Approval receipts: custom_gate.run_approved mints a single-use
token bound to the frozen tool+args digest and carries it on the frozen
call object (never in model args, never shown to the model); main
forwards it through action_ctx; action_loader passes it only to handlers
declaring it; actions/computer_settings consumes it via
custom_gate.consume_receipt (120 s TTL, popped on first use, wrong-args/
replay/expiry all refused) and executes with no second banner. Without a
receipt — direct/internal invocation; the planner registers no
computer_settings (verified in custom_jarvis/) — the handler's own gate
still applies and nothing executes. #176: the fabricated-volume assertion
in tests/test_policy.py replaced with real-name assertions. Drift
tripwires (tests/test_policy_coverage.py) pin the exact invalid-key sets
(computer_settings 12, desktop_control screenshot, video_player
pause/seek) and the exact nine unclassified discovered tools, flipping
deliberately when the proposal hunks land. Proposal gains hunk 4 (full
63-name computer_settings table: 53 routine / 9 guarded / screenshot
sensor, enumerated from ACTION_MAP + _VALUE_ACTIONS) and hunk 5 (#180:
web_read/skill_guide/capability_guide/situation_report/reasoning
observe; media_control routine; curriculum/philosophy/health_center
per-action — done/reset and adopt/blend/reset are reversible state
writes, health_center fix guarded).

**Evidence.** New tests/test_computer_settings_receipt.py (8 tests:
direct call asks once and executes nothing; bogus/replayed/expired/
wrong-args receipts blocked; valid receipt executes once with no second
prompt; end-to-end through custom_gate = one prompt + one execution) and
tests/test_policy_coverage.py (5 tripwire tests). Neighbouring batch
(boundary guard, ui diagnostics, policy, batch gate, architecture
boundaries, ceilings, live probe, file suites, gateway, doc references)
194 tests OK locally (2 Qt skipped, run in CI); fast_verify 12/12 after
MAP regen; TheCeilings at baseline. Round stacked on the #181 commit for
delivery as its own PR once #181 merges (same files).

**Next.** Owner merges #181, then this round's draft; optionally applies
POLICY_PATCH_PROPOSAL hunks 1-5 through self-change and flips the
tripwires. AQ. Stage-2 diagnostics still await owner-run output —
unchanged.

## 2026-12-29 — Policy fallback hole closed at the dispatch boundary (#178/#177); diagnostics worker off Qt signals (#175)

**Problem.** Two AI-filed reviews (issues #175–#180) found that actions
missing from `core/policy.py`'s tier tables fell through to routine-allow
on mixed tools: `file_processor run` executed Python with no confirmation,
save-producing actions and `desktop_control clean/organize` wrote or moved
files unasked, and `file_controller copy` skipped the workspace destination
check every other write verb gets — including a Windows Startup persistence
path. Separately, the new setup diagnostics worker emitted a Qt signal
from a background thread, which AGENTS.md forbids after the 2026-11-25
crash. `core/policy.py` is a protected referee file (never edited directly
by agents), so the central fix needs the owner through
`core/self_change.py`; this round closes the runtime routes without
touching it.

**Done.** `core/custom_gate.py` gains `_decide`: `policy.decide` hardened
by a boundary guard that can only upgrade to the existing
freeze-and-confirm flow — `file_processor run` always confirms;
save/transform actions confirm outside approved workspace roots
(conditional prompt-saves pass with `save` explicitly off or inside the
roots; pure reads — info/word_count/stats/validate/list/explain/review/
test — still run); unknown/empty `file_processor` actions fail closed;
`desktop_control` passes only wallpaper/list/stats/current_wallpaper;
`file_controller copy` confirms when the handler-resolved destination
(shortcut-aware, mirrored locally because the safety kernel may not import
actions) is outside the roots. Both engines already dispatch through this
module, and batch atomicity uses the same `_decide`. `ui.py` setup
diagnostics now report through a plain deque drained by the overlay's own
QTimer (generation-stamped; stale results discarded; the worker is a
staticmethod holding only the deque). `actions/file_controller.py` treats
the Windows Startup folder as sensitive, refused outright even behind a
confirmation. `docs/engineering/POLICY_PATCH_PROPOSAL.md` carries the
minimal central `core/policy.py` correction for owner review via
self-change; `CentralPolicyLimitationTests` pins that `policy.decide`
alone still shows the old verdict until then. Issues #178/#177 stay open
until that patch is integrated; #175 closes with this merge.

**Evidence.** New `tests/test_boundary_guard.py` (17 tests: the exact
#178/#177 reproducers through the real dispatch — handler never runs
before confirmation, exactly once after with frozen args, batch sibling
blocked, Startup copy creates nothing) and `tests/test_ui_diagnostics.py`
(5 tests: no signal remains, static worker touches no Qt, mailbox wiring;
2 functional Qt tests skip in the sandbox and run in CI). Neighbouring
batch (`test_batch_gate`, `test_policy`, file-controller/processor
suites, `test_live_probe`, architecture boundaries, `TheCeilings`) — 133
tests OK locally (2 skipped); `scripts/fast_verify.py` 12/12 (442 files);
ceilings at baseline. The architecture boundary caught one design error
mid-development (the guard first resolved destinations by importing
`actions.file_controller`; it now mirrors only the shortcut expansion) —
the regression harness showed all three dangerous calls executing
handlers pre-fix and parking behind confirmation post-fix.

**Next.** Owner merges the Jarvis draft PR and optionally approves
`docs/engineering/POLICY_PATCH_PROPOSAL.md` through self-change (then
flips `CentralPolicyLimitationTests`). Policy cluster continues with
#176/#179/#180. AQ. Stage-2 diagnostics still await owner-run output from
the previous round — unchanged.

## 2026-12-29 — Live key diagnostics v2: Stage 0/1 of the AQ. key investigation

**Problem.** The owner's real 53-char `AQ.` key is persistently refused by
Gemini Live (1007 "API key not valid") even after the explicit
`x-goog-api-key` header (#138), and the first probe's output for that key was
never retrieved (it ran behind the setup overlay and the owner screenshotted
the panel instead). An external-AI-produced stage-gated plan was handed over
for execution; its Stage 2 gate (sanitized real-key output) cannot be passed
from the sandbox, so this round builds everything that makes that output
familiar and retrievable, and nothing speculative beyond it.

**Done.** `core/live_probe.py` grows up: paginated model listings on **both**
`v1beta` and `v1alpha` (status, totals, `bidiGenerateContent` models named,
Google `error.details[0].reason` surfaced sanitized); a minimal
`generateContent` control call; Live handshakes for the app model **and** one
other listed Live model per version; a diagnostic-only `?key=` presentation
leg (never production, URLs never logged); an env line (Python and
`google-genai` versions, proxy/env-key *presence* only); the Stage-3 decision
tree as `summarise_results` (REST-refused / no-Live-listed / Live-specific /
minimal-works / query-only branches); every DIAG block persisted to
`logs/live_diag.log`. New `scripts/diagnose_live_key.py` (hidden `getpass`
input, exit 0 only on `setupComplete`, exact PowerShell steps in its
docstring). Setup gains a **RUN LIVE DIAGNOSTICS** button that probes the box
key on demand in a thread and emits lines by signal (no widget touches from
the worker). Both Live connect sites log model/version/key-length only.
HTTP libraries' loggers pinned to WARNING during probes so headers can never
reach a shared log. No prefix/length validation added anywhere; transport
unchanged.

**Evidence.** `tests/test_live_probe.py` now 33 tests (pagination, live-model
detection, error reasons, query leg reaches server with no header and never
prints the key, second-model tried, log persistence, all five reading
branches, env-report values never shown, script exit codes, source-scan
wiring) — pass locally with `test_config_safety`, `test_gemini_api_version`,
`test_gemini_resilience`, `test_api_key_detect`, `test_bootstrap` (156 OK
batch) and `TheCeilings` back to baseline (`swallowed-exception` and
`complex-function` refactored away by splitting functions and noting via
`core/failures.py`, ceilings untouched). Fast verify and lint ratchet run
before commit; results in the PR. NOT proven: anything about Google's real
verdict on the owner's `AQ.` key — that is Stage 2, on his machine, via the
button or the script. Qt-touching code (button) is covered by source-scan
tests locally and by the real Qt suites in CI.

**Next.** Owner merges, opens setup, pastes the real key, taps RUN LIVE
DIAGNOSTICS, sends back the DIAG block. Then exactly one Stage-3 branch
applies and the fix (pin, fallback, or setup-payload bisect) follows from
evidence instead of theory.

## 2026-12-29 — clearing the Gemini key in setup actually clears it

**Problem.** The owner's saved Gemini key was refused on Live (1007). He cleared
the GEMINI LIVE box and submitted with Ollama added, expecting provider mode —
but `_apply_first_run_answers` treats a blank key as "not typed" and never
writes it, so the refused key stayed saved, the mode stayed "gemini", and every
launch looped back into the same refusal. There was no way out of Gemini mode
from the setup screen.

**Done.** `apply_first_run(..., clear_gemini_key=True)` removes the saved key;
the default (`False`) keeps the blank-preserves contract for every other
caller. `ui.py` `_on_setup_done` passes it whenever the submitted box is empty
— the box is prefilled with the saved key, so empty at submit is a deliberate
clear, not an omission. With the key gone, the existing save logic selects
pipeline mode and the first added provider as its LLM.

**Evidence.** New tests in `tests/test_config_safety.py`: blank-preserves by
default locked; clear removes the key, selects pipeline mode and sets
`pipeline.llm`; source-scan wiring test for the `ui.py` flag.
`test_config_safety` + `test_live_probe` + `test_gemini_api_version` pass
locally (43 OK); lint ratchet vs `af89df7` clean (0 new findings).
`test_bugfix_pass` skipped locally (no Qt libraries in the sandbox; the module
skips by design) — CI runs it. NOT proven on owner hardware: voice in pipeline
mode still needs a speech engine chosen in ENGINE & PROVIDERS (the app log
says so in so many words); text on a provider works without it.

**Next.** Owner merges, clears the box, INITIALISE → pipeline mode on Ollama
for text. Still open if he wants Gemini Live back: the AQ. key's own DIAG
verdict (REST accepted vs refused) — send-back of the 53-char DIAG lines.

## 2026-12-29 — Live key diagnostic probe (`core/live_probe.py`)

**Problem.** The owner's Google `AQ.` Auth key is refused by the Live API with
close 1007 ("API key not valid") even after the key is sent in the
`x-goog-api-key` header (#138). From the outside, a bad key, a Live-entitlement
problem on an AQ. key, and a version-specific refusal all look identical.

**Done.** On the first key-refusal of each pasted key, the reconnect loop now
runs `core/live_probe.py` as a background task: a REST `/v1beta/models` check
plus raw WebSocket Live handshakes (header auth, smallest legal setup) on both
`v1beta` and `v1alpha`. Results are written to the Activity Log as key-safe
`DIAG:` lines (first4/last4 + length only; server text scrubbed) with a plain
reading of what the three answers jointly mean. Once per distinct key (by
hash); `ULTRON_LIVE_PROBE=0` opts out. Wired at the existing
`close_codes.kind(...) == "key"` branch in `main.py`; no prefix validation was
added or removed.

**Evidence.** `tests/test_live_probe.py` (16 tests) passes locally against a
local WebSocket server and mocked REST transport, including scrubbing a
server echo of the key. Neighbouring suites (`test_gemini_api_version`,
`test_gemini_resilience`, `test_api_key_detect`, `test_bootstrap`) pass
locally. Lint ratchet vs base `0ef9aea`: 0 new findings. The `address-in-constant` ceiling (19) is unchanged: the Gemini host is named once in
`core/live_probe.py` and both URLs are built from it (the `core/updater.py` pattern) — the first draft of this round grew it to 20 and the ceiling test caught that in CI
before merge, which is the gate working as designed. NOT yet proven: a real
Google `setupComplete` with the owner's key — that can only happen on the
owner's machine; the DIAG block in his log is the evidence to collect next.

**Next.** Owner merges, relaunches, and sends back the `DIAG:` lines; the
reading line then points at key/project vs Live entitlement vs app setup.


## 2026-12-04 — ULTRON prototype v0 reaches 81.1% hosted proof coverage

**Candidate.** PR #79, exact head `d2e103209462b626923c019a18e9d93b934816aa`.

**Completed.**
- Owner-approved, narrowly scoped root `run.sh` Linux/Omarchy exception is implemented, documented and regression-tested. Other launcher restrictions remain active.
- PR #88 review hardening is integrated into the prototype branch. All 13/13 inline review threads are resolved.
- PR #85 Chromium proof is integrated as separate Linux and Windows jobs. Both jobs require a `PROVEN` browser verdict against a local fixture.
- PR #87 Windows memory fallback is integrated; Windows current RSS is labelled accurately and not misrepresented as peak RSS.
- The deterministic fake provider now issues a scoped `file_controller` call; the proof validates exact arguments, executes the action, reads back the result and checks the tool-result round trip.
- Provider switching exercises the real post-transcription `RoutedLLM.handle_switch` path, provider-ID persistence, route logging and fail-closed unknown-provider handling.
- The proof refactor was split into focused helpers. Existing complexity and exception-debt ceilings were preserved.

**Exact-head verification.** Run [47309387129](https://github.com/tanushgargjanuary-bot/ULTRON---AGI-like-JARVIS/actions/runs/47309387129) passed fast checks, Reviewdog, full Linux and Windows suites, and both Chromium jobs. Standard proof gate: Linux 27/37 PROVEN; Windows 31/37 PROVEN. Dedicated browser jobs add one proven browser claim per OS, yielding consolidated hosted evidence of 60/74 (81.1%). This is not overall product completion or owner-machine proof.

**Review and delivery.** PR #88 was squash-merged into PR #79's feature branch. PR #85 and #87 were closed as superseded. PR #79 remains open; no merge to `main` was performed.

**Still unproven on owner hardware.** Omarchy/Wayland AT-SPI with a real GTK application, microphone, speaker, camera, UI legibility at owner DPI, visible browser behavior and live-provider answer/tool-selection quality.

**Next.** Run the approved launcher on Omarchy; verify AT-SPI against a real application; test physical audio and camera; then acceptance-test one complete text/voice → plan preview → approval → execution → evidence → response workflow.


## 2026-12-04 — system design baseline

**Goal.** Improve ULTRON's architecture without a risky wholesale rewrite.

**Decision.** Keep a modular monolith with ports-and-adapters boundaries. Do not introduce microservices or move source files for appearance. Preserve the existing desktop process and optional sidecars.

**Delivered.**
- Added `docs/specifications/TARGET_SYSTEM_ARCHITECTURE.md`: system context, component ownership, canonical model-to-tool lifecycle, dependency rules, capability/execution contracts, state separation, threat boundaries, reliability requirements, native integration criteria, migration stages and definition of done.
- Linked the target architecture from `ARCHITECTURE.md`, `docs/INDEX.md` and `docs/STRUCTURE.md`.
- Added `tests/test_architecture_boundaries.py` to enforce that provider adapters do not depend on UI, tools, agent internals or persistence, and that the safety kernel does not depend on providers, capabilities or planners.

**Scope.** This is an architecture baseline and enforceable first set of boundaries, not a claim that the full target gateway or all contracts already exist. Existing action/plugin/bridge entry points remain in place during staged migration.

**Next.** Run the new fitness tests and full exact-head CI. Then inventory actual tool dispatch paths and consolidate them behind one typed descriptor/registry without weakening policy or breaking platform-specific loaders.


---

## 2026-12-04 — Debian/Arch integration and Windows CI correction

**Asked for.** Continue the ULTRON prototype toward the 90% milestone, using DEVKIT guidance and preserving owner decisions.

**Built.** PR #90 was squash-merged into the PR #79 feature branch. The branch now contains read-only Debian/Ubuntu and Arch/Omarchy diagnostics, existing uv-managed Python discovery, Linux compatibility tests, installation guidance and the generated module map. A fresh full CI run exposed three Windows failures in Linux-only shell tests. Marked those tests to skip on Windows; Linux CI remains responsible for executing them.

**Evidence before this correction.** On exact head `2fe64e29af9e981ef8c20c42c1e663ecccf55ac0`, fast gates passed, the Linux full suite passed with 27/37 proof claims PROVEN, and both dedicated Chromium jobs passed. The Windows full suite ran 1,622 tests and 1,000 stress scenarios but failed exactly three Bash-based Linux diagnostic tests; its proof gate did not run. Reviewdog passed. CodeFactor reported 1 major and 3 minor findings, not yet triaged. No local checkout was available for running `scripts/agent_workspace.py` or local tests; hosted CI is the verification path.

**Next.** Verify the Windows skip correction on a new exact head. Then triage CodeFactor's four findings, rerun the full matrix, and close hosted-testable proof gaps without mislabeling owner hardware or live-provider tests. The 90% target is 67/74 OS-specific proof claims on one exact head.
