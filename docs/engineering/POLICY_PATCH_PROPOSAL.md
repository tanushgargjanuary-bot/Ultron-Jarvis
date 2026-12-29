# Proposed central correction to `core/policy.py` (owner review artifact)

**Status:** proposed 2026-12-29, **not applied**. `core/policy.py` is a
protected referee file (AGENTS.md): agents must never write it directly. This
document is the minimal central correction prepared for the owner to apply
through the five-stage `core/self_change.py` path (propose, rehearse in a
copy, the owner's yes, the owner's CONFIRM press, apply — revert available).
Until it is applied, `policy.decide` alone still returns the old verdicts
this proposal fixes; `tests/test_boundary_guard.py`
(`CentralPolicyLimitationTests`) pins that fact so integration cannot happen
silently. Issues #178 and #177 stay open until this lands.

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

## After applying (owner, via self-change)

1. Flip `CentralPolicyLimitationTests` in `tests/test_boundary_guard.py` to
   assert the new guarded verdicts (the test says so itself).
2. Add `test_policy.py` rows: `file_processor run` guarded,
   `desktop_control clean` guarded, `desktop_control list` routine,
   `file_controller copy` inside-workspace routine / outside guarded.
3. Re-run `scripts/fast_verify.py` and the full hosted Linux/Windows suite
   on the exact head; only then close #178 and #177.
4. Rollback: the self-change revert entry, or `git revert -m 1` of the
   merge commit.
