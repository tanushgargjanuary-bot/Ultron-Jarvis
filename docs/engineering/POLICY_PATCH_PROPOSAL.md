# Proposed central correction to `core/policy.py` (owner review artifact)

**Status:** proposed 2026-12-29, **not applied**. `core/policy.py` is a
protected referee file (AGENTS.md): agents must never write it directly. This
document is the minimal central correction prepared for the owner to apply
through the five-stage `core/self_change.py` path (propose, rehearse in a
copy, the owner's yes, the owner's CONFIRM press, apply — revert available).
Until it is applied, `policy.decide` alone still returns the old verdicts
this proposal fixes; `tests/test_boundary_guard.py`
(`CentralPolicyLimitationTests`) pins that fact so integration cannot happen
silently. Issues #178 and #177 stay open until this lands. Hunks 4-5 below
(added 2026-12-29) cover the sibling reports #176 and #180 the same
way. Issue #179 (double confirmation) needed no policy change —
its approval-receipt plumbing shipped in code — so it is not part
of this proposal.

**Re-verified 2026-12-31 against main `670ecfc`:** hunks 4–5 were
re-enumerated from the live tools and match exactly, no drift since
2026-12-29 — `computer_settings` real actions 63 = proposed table 63
(zero names on either side unmatched); `curriculum` 13/13,
`philosophy` 7/7 and `health_center` 9/9 declared action names match
the proposed tiers; `media_control`'s `_VK_MAP` keys match its
proposed routine list; `video_player` declares exactly
play/stop/mute/unmute. `tests/test_policy_coverage.py` (with
`tests/test_policy.py`, 36 tests) passes and still pins the drift in
`core/policy.py`. Hunks 4–5 need no edits before owner application
through self-change; hunks 1–3 and 7 were not re-audited in this pass.

## Why a separate proposal

The runtime routes are already closed by the boundary guard in
`core/custom_gate.py` (`_decide`, shipped 2026-12-29): both voice engines
dispatch native tools through that module, and the guard upgrades the calls
below to the existing freeze-and-confirm flow. What remains is the central
truth: `policy.decide` is also consulted by status output and future
callers, and its tables should classify these actions correctly in their
own right. The guard can only *upgrade* (allow -> ask); some hunks below
(complete `desktop_control` reads) would *loosen* routine-allowed reads
that the guard currently confirms — that loosening is the owner's call,
which is exactly why it belongs in self-change review.

## Hunk 1 — `file_controller copy` gets the workspace destination rule (#177)

Current (`_escalate`, the unconditional line):

```python
    if name == "file_controller" and action in ("copy",):
        return Decision(Tier.ROUTINE, True, "copy leaves the original in place")
```

Proposed, mirroring the write-verb rule directly above it:

```python
    if name == "file_controller" and action in ("copy",):
        # A copy is a write at the destination: routine only inside the
        # approved workspace, guarded anywhere else — the same rule the
        # write verbs above already follow.
        for key in ("destination", "dest", "target"):
            if key in args and _path_inside_workspace(args[key]):
                return Decision(
                    Tier.ROUTINE, True, "'copy' inside the approved workspace")
        return Decision(
            Tier.GUARDED, False, "'copy' outside the approved workspace")
```

Note: with no destination argument present this returns GUARDED where the
boundary guard passes through to the handler's own refusal. Either is safe;
the proposal keeps one simple rule ("no verifiable inside-workspace
destination -> ask") and the handler still refuses a missing destination
after any confirmation.

## Hunk 2 — complete the `desktop_control` table (#178)

Current table lists only `wallpaper` (routine) and a `screenshot` entry
that names no real action (see #176 for the naming drift). Proposed
additions to `_ACTION_TIERS["desktop_control"]`:

```python
    "desktop_control": {
        "wallpaper": Tier.ROUTINE,
        "current_wallpaper": Tier.ROUTINE,
        "list": Tier.ROUTINE,
        "stats": Tier.ROUTINE,
        "wallpaper_url": Tier.GUARDED,
        "organize": Tier.GUARDED,
        "clean": Tier.GUARDED,
    },
```

`list`/`stats`/`current_wallpaper` are pure reads (no file moves). Dropping
the fake `screenshot` sensor entry belongs with #176; it is harmless here
either way because no such action exists in `actions/desktop.py`.

## Hunk 3 — `file_processor` execution and unconditional-save actions (#178)

Current table lists only `read`/`summarise`/`summarize` (observe). Proposed
additions — execution always guarded, and every action whose handler
unconditionally writes an output file:

```python
        "run": Tier.GUARDED,
        "resize": Tier.GUARDED, "compress": Tier.GUARDED,
        "convert": Tier.GUARDED, "to_word": Tier.GUARDED,
        "to_csv": Tier.GUARDED, "to_excel": Tier.GUARDED,
        "to_json": Tier.GUARDED, "filter": Tier.GUARDED,
        "sort": Tier.GUARDED, "format": Tier.GUARDED,
        "trim": Tier.GUARDED, "extract_audio": Tier.GUARDED,
        "extract_frame": Tier.GUARDED, "extract": Tier.GUARDED,
        "extract_text": Tier.GUARDED,
```

Deliberately **not** in the static table: the conditional prompt-saves
(`describe`, `ocr`, `analyze`, `read`, `reformat`, `translate_hint`,
`to_bullet`, `transcribe`, `fix`, `optimize`, `document`, plus the empty
default action). A static tier cannot express "writes only when `save` is
not off" or "output lands beside a source that is inside the approved
workspace" — the boundary guard in `core/custom_gate.py` already carries
that nuance (pass when `save` is explicitly off, or when the source is
inside the workspace roots). If the owner prefers the simpler static rule
instead (table them all GUARDED), the guard's workspace/save exceptions
should be removed in the same change so the two layers agree.

`extract_text` caveat: for a plain `.txt`/`.md` source the handler returns
the content without writing (the guard passes those); the static GUARDED
tier would ask anyway. Acceptable simplification, or keep the guard's
suffix exception — owner's choice, noted here so it is a choice.

## What is NOT proposed: blanket fail-closed in `classify`

Making every ROUTINE_TOOLS action that is missing from its table GUARDED
looks tidy but is wrong for this codebase: several tables are
*exception lists*, not complete classifications (`browser_control` and
`computer_control` list only their guarded/sensor actions; `file_controller`
write verbs are deliberately absent because `_escalate` path-checks them).
A blanket rule would banner ordinary browser/computer actions the owner
explicitly approved as routine. The correct central direction is per-tool
table completion (issue #180 covers the nine tools missing from every
table), with the boundary guard failing closed on the proven mixed tools
meanwhile.

## Hunk 4 — real `computer_settings` action names (#176)

The current table names twelve actions the tool does not have (`volume`,
`set_volume`, `brightness`, `night_light`, `do_not_disturb`, `wallpaper`,
`reboot`, `sleep`, `hibernate`, `lock`, `sign_out`, `uninstall`) while 53
real routine actions fall through to the misleading tool-level guarded
verdict. Enumerated 2026-12-29 from `ACTION_MAP` plus `_VALUE_ACTIONS`
(63 real names). Proposed replacement table:

```python
    "computer_settings": {
        # Reversible settings, media and window actions.
        "volume_up": Tier.ROUTINE, "volume_down": Tier.ROUTINE,
        "volume_set": Tier.ROUTINE, "mute": Tier.ROUTINE,
        "unmute": Tier.ROUTINE, "toggle_mute": Tier.ROUTINE,
        "brightness_up": Tier.ROUTINE, "brightness_down": Tier.ROUTINE,
        "dark_mode": Tier.ROUTINE, "pause_video": Tier.ROUTINE,
        "play_pause": Tier.ROUTINE, "full_screen": Tier.ROUTINE,
        "fullscreen": Tier.ROUTINE, "minimize": Tier.ROUTINE,
        "maximize": Tier.ROUTINE, "snap_left": Tier.ROUTINE,
        "snap_right": Tier.ROUTINE, "switch_window": Tier.ROUTINE,
        "show_desktop": Tier.ROUTINE, "task_manager": Tier.ROUTINE,
        "focus_search": Tier.ROUTINE, "refresh_page": Tier.ROUTINE,
        "reload": Tier.ROUTINE, "reload_n": Tier.ROUTINE,
        "close_tab": Tier.ROUTINE, "new_tab": Tier.ROUTINE,
        "next_tab": Tier.ROUTINE, "prev_tab": Tier.ROUTINE,
        "go_back": Tier.ROUTINE, "go_forward": Tier.ROUTINE,
        "zoom_in": Tier.ROUTINE, "zoom_out": Tier.ROUTINE,
        "zoom_reset": Tier.ROUTINE, "find_on_page": Tier.ROUTINE,
        "scroll_up": Tier.ROUTINE, "scroll_down": Tier.ROUTINE,
        "scroll_top": Tier.ROUTINE, "scroll_bottom": Tier.ROUTINE,
        "page_up": Tier.ROUTINE, "page_down": Tier.ROUTINE,
        "copy": Tier.ROUTINE, "paste": Tier.ROUTINE, "cut": Tier.ROUTINE,
        "undo": Tier.ROUTINE, "redo": Tier.ROUTINE,
        "select_all": Tier.ROUTINE, "enter": Tier.ROUTINE,
        "escape": Tier.ROUTINE, "press_key": Tier.ROUTINE,
        "type_text": Tier.ROUTINE, "open_settings": Tier.ROUTINE,
        "file_explorer": Tier.ROUTINE, "open_run": Tier.ROUTINE,
        # Can lose work or cut the owner off from the machine: ask first.
        "close_app": Tier.GUARDED, "close_window": Tier.GUARDED,
        "save": Tier.GUARDED, "lock_screen": Tier.GUARDED,
        "sleep_display": Tier.GUARDED, "screen_off": Tier.GUARDED,
        "toggle_wifi": Tier.GUARDED, "restart": Tier.GUARDED,
        "shutdown": Tier.GUARDED,
        # A screen capture, like computer_control's screenshot.
        "screenshot": Tier.SENSOR,
    },
```

Notes for the reviewer: `type_text`/`press_key`/`cut` are keyboard actions
on whatever has focus — ROUTINE follows the `computer_control` precedent
(whole tool routine, sensor/guarded only where its table says so). If the
owner wants typing treated stricter, move those three to GUARDED in the
same edit. `save` (Ctrl+S in the focused app) is GUARDED here because it
can overwrite through an unknown dialog. The fabricated-`volume` test
assertion is already replaced in `tests/test_policy.py`; the tripwire sets
in `tests/test_policy_coverage.py` pin the drift until this hunk lands.

## Hunk 5 — classify the nine unclassified discovered tools (#180)

Verified 2026-12-29 against each tool's schema and handler (no file
writes found except where noted). Proposed:

- `OBSERVE_TOOLS` += `"web_read"`, `"skill_guide"`,
  `"capability_guide"`, `"situation_report"`, `"reasoning"` — public-page
  reader, doc list/read, capability lookup, situation read, pure compute
  over supplied facts. Whole-tool observe means a *future* action on
  these tools also inherits observe; the coverage tripwire catches new
  tools, not new actions. Per-action tables instead if the owner prefers
  tighter.
- `ROUTINE_TOOLS` += `"media_control"` — `play_pause`, `next`,
  `previous`, `stop`, `mute`, `volume_up`, `volume_down`: reversible
  media keys (its TOOL `"tier": "routine"` string is action-loader budget
  metadata and grants nothing by itself).
- `_ACTION_TIERS["curriculum"]`: `subjects`, `show`, `units`, `topics`,
  `plan`, `next`, `resources`, `progress`, `search`, `running`, `check`
  OBSERVE; `done`, `reset` ROUTINE (they write the owner's own learning
  progress; reversible bookkeeping).
- `_ACTION_TIERS["philosophy"]`: `show`, `list`, `abilities`, `rules`
  OBSERVE; `adopt`, `blend`, `reset` ROUTINE (voice-weight state,
  reversible via `reset`).
- `_ACTION_TIERS["health_center"]`: `status`, `scan`, `scan_bridges`,
  `jobs`, `job` OBSERVE; `ignore`, `dismiss`, `restore` ROUTINE (issue
  bookkeeping, reversible, no code changed — the handler says so itself);
  `fix` GUARDED (starts a background repair job).
- Same-patch drift cleanup from the #176 inventory: `video_player` table
  names `pause`/`seek`, which do not exist, and omits `mute`/`unmute`;
  replace with `play`/`stop`/`mute`/`unmute` ROUTINE. (`desktop_control`'s
  fake `screenshot` entry is covered by hunk 2.)

## Hunk 7 — route `self_change.rehearse()` through the hardened sandbox (#165)

Verified 2026-12-30. `core/self_change.py` is protected; this hunk is
a proposal for owner application via the five-stage self-change, not
an edit made by the agent. `rehearse()` currently runs the candidate
check with a plain `subprocess.run(command, cwd=folder, ...)` — the
child inherits the full parent environment (API keys included) and a
timeout raises `TimeoutExpired` while grandchildren may survive.
`core/sandbox.run_sandboxed` (hardened in the round-33 slice: scrubbed
default env, POSIX process-group kill, Windows Job Object) is the
boundary rehearsal should use. Proposed change inside `rehearse()`,
outcome shape unchanged:

- Replace the `subprocess.run(...)` call with
  `run_sandboxed(command, cwd=str(folder), timeout_s=timeout)` and
  read `result.returncode` / `result.stdout` / `result.stderr` from
  the `SandboxResult`.
- Replace the `except subprocess.TimeoutExpired` outcome with a
  `result.timed_out` check producing the same
  `{"ok": False, "tail": "the rehearsal did not finish in time", ...}`
 dict (process-group kill means no orphaned grandchildren to clean
  up afterwards).
- The disposable-workspace lifetime already matches
  `core/disposable_worker.py`; rehearse keeps its own copy-tree
  because it must apply the proposal bytes before running — only the
  execution boundary changes.

After applying: `tests/test_self_change_lifecycle.py` (round 32)
must stay green unchanged, and a rehearsal of a `verify.py` command
should be re-run by hand on the owner machine (Windows Job Object
path) before the change is trusted.

## After applying (owner, via self-change)

1. Flip `CentralPolicyLimitationTests` in `tests/test_boundary_guard.py` to
   assert the new guarded verdicts (the test says so itself).
2. Add `test_policy.py` rows: `file_processor run` guarded,
   `desktop_control clean` guarded, `desktop_control list` routine,
   `file_controller copy` inside-workspace routine / outside guarded.
   Plus, for hunks 4-5: the real `computer_settings` routine names
   allowed, `web_read`/`media_control` allowed, `health_center fix`
   guarded — and the tripwire sets in
   `tests/test_policy_coverage.py` emptied to the new truth in the
   same commit.
3. Re-run `scripts/fast_verify.py` and the full hosted Linux/Windows suite
   on the exact head; only then close #178 and #177.
4. Rollback: the self-change revert entry, or `git revert -m 1` of the
   merge commit.
