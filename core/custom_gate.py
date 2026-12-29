"""Human-only, fail-closed action gate for both MARK voice engines.

No Qt imports. The existing confirmation UI schedules work off its GUI thread.
This gates top-level tools, not arbitrary filesystem or plugin Python internals.

CHANGED 2026-11-05 — risk tiers instead of a four-name allowlist
    The gate used to allow exactly four observational tools and put everything
    else behind the HUD banner, so opening a browser cost the same confirmation
    as powering the machine down. Asking that often destroys the value of the
    prompt: the user starts pressing CONFIRM without reading it.

    `core/policy.py` now classifies every call into observe / routine / guarded /
    sensor. Routine calls — the reversible ones the user just asked for — run
    straight through. Guarded and sensor calls keep the original path: frozen
    arguments, a real HUD confirmation, a token only the interface can issue.

    Unknown tools are still guarded. Adding a tool does not add trust.

CHANGED 2026-11-21 — nothing but a read runs while the owner is being asked something
    A confirmation banner is a button, and a button is pressed by a click, or by a key press, or by a
    typed space once it has the focus. `computer_control` sends all three and is a routine tool: it
    runs with no banner of its own. So a model that wanted a banner answered could send the answer
    itself, two calls long, and every promise that "only a person can press it" rested on the model
    not trying. While a confirmation is waiting, a call that is allowed to run is now allowed only if
    it is read-only; any other call is refused with a sentence, and runs when it is asked again after
    the owner has answered. Not covered: a call sent in the same message as the call that raised the
    banner (it is dispatched before the banner exists), and anything that does not come through
    `dispatch` below.

CHANGED 2026-12-29 — boundary guard for the policy table-fallback hole (#178/#177)
    core/policy.py is protected (AGENTS.md) and must not be edited directly; its
    missing-action fallback allowed file_processor `run` and save actions, and
    desktop_control clean/organize, with no confirmation, and file_controller
    copy to any destination. `_decide` below closes that at this shared boundary
    (both engines dispatch through here) by upgrading those calls to the same
    freeze-and-confirm flow guarded calls already use. It never loosens a policy
    verdict. The central policy correction is proposed for owner review in
    docs/engineering/POLICY_PATCH_PROPOSAL.md.

CHANGED 2026-12-29 — approval receipts, one confirmation one execution (#179)
    run_approved mints a single-use receipt bound to the frozen tool+args
    digest and carries it on the frozen call object to the handler.
    computer_settings restart/shutdown/toggle_wifi consume it instead of
    parking a second banner; without a receipt they keep their own gate.

CHANGED 2026-12-29 — task-bound sensor grants (#146)
    policy.grant("sensor", ...) is process-global: one grant opened every
    sensor tool for every task. A SENSOR allowance from policy is now
    necessary but not sufficient at this gate — execution also needs a
    (task_id, tool) grant record (grant_sensor_task), else the call parks
    behind the usual per-call confirmation. Production behaviour is
    unchanged (nothing called policy.grant); the latent cross-task
    bypass is closed. task_id travels on the app-built call object,
    never in model arguments.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import threading
import time
from pathlib import Path

from core import confirm, display_text, policy
from core import undo as undo_mod

# Only explicitly named observational tools bypass a confirmation. Kept for the
# callers that still import it; `policy` is the authority now.
READ_ONLY = policy.OBSERVE_TOOLS


# ---------------------------------------------------------------------------
# Boundary guard (issues #178 and #177)
#
# core/policy.py is a protected referee file (AGENTS.md): agents must never
# write it directly, so the hole in its action-table fallback is closed here
# instead. Both voice engines reach native tools only through this module
# (main.py `_execute_tool` and the Live handler both dispatch via
# dispatch/dispatch_batch with `_execute_tool_approved` as the handler), so
# upgrading a call here upgrades it on every conversational route. The guard
# can only turn an allow into a confirmation; it never loosens a verdict
# from core.policy, and confirmed calls reuse the freeze-and-confirm flow
# below — no second approval system. The matching central correction to
# core/policy.py is prepared for owner review in
# docs/engineering/POLICY_PATCH_PROPOSAL.md (via core/self_change.py); until
# the owner applies it, policy.decide alone still shows the old verdict.
# ---------------------------------------------------------------------------

_FP_EXECUTE = frozenset({"run"})
_FP_READ = frozenset({
    "info", "word_count", "stats", "validate", "list",
    "explain", "review", "test",
})
_FP_SAVE = frozenset({
    "resize", "compress", "convert", "to_word", "to_csv", "to_excel",
    "to_json", "filter", "sort", "format", "trim", "extract_audio",
    "extract_frame", "extract",
})
_FP_SAVE_UNLESS_OFF = frozenset({
    "describe", "ocr", "analyze", "read", "summarize", "summarise",
    "reformat", "translate_hint", "to_bullet", "transcribe",
    "fix", "optimize", "document",
})
_FP_SAVE_CLASS = _FP_SAVE | _FP_SAVE_UNLESS_OFF | {""}
_DESKTOP_PASS = frozenset({
    "wallpaper", "current_wallpaper", "list", "stats",
})


def _action_of(args) -> str:
    return str((args or {}).get("action") or "").strip().lower()


def _inside_workspace(raw) -> bool:
    """True when a path resolves inside an owner-approved workspace root."""
    try:
        candidate = Path(str(raw)).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    for root in policy.workspace_roots():
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        return True
    return False


_COPY_SHORTCUTS = {
    "desktop": "Desktop", "downloads": "Downloads",
    "documents": "Documents", "pictures": "Pictures",
    "music": "Music", "videos": "Videos",
}


def _resolved_destination(raw: str) -> Path:
    """Resolve a copy destination the way the file controller will.

    The controller understands shortcuts such as "desktop/notes"; resolving
    the raw string here would quietly point at the process folder instead.
    Only the first-segment shortcut expansion is mirrored (the safety
    kernel may not import actions — test_architecture_boundaries); the
    handler stays authoritative, and a redirected-folder miss here errs
    toward requiring confirmation, never toward waving a copy through.
    """
    parts = [seg for seg in raw.replace("\\", "/").split("/")
             if seg not in ("", ".")]
    if parts and parts[0].lower() == "home":
        return Path.home().joinpath(*parts[1:])
    if parts and parts[0].lower() in _COPY_SHORTCUTS:
        folder = Path.home() / _COPY_SHORTCUTS[parts[0].lower()]
        return folder.joinpath(*parts[1:])
    return Path(raw).expanduser()


def _fp_guard(args) -> str | None:
    action = _action_of(args)
    if action in _FP_EXECUTE:
        return f"'{action}' executes a script — owner confirmation required"
    if action in _FP_READ:
        return None
    source = str(args.get("file_path") or args.get("path") or "")
    if not source.strip():
        return None  # the handler refuses a missing path; nothing to gate
    if action in _FP_SAVE_UNLESS_OFF and "save" in args and not args.get("save"):
        return None  # with save off these handlers only return text
    if action == "extract_text" and Path(source).suffix.lower() in (".txt", ".md"):
        return None  # extracting a plain-text file just returns its content
    if action not in _FP_SAVE_CLASS and action != "extract_text":
        return (f"unclassified file_processor action '{action}' "
                "— owner confirmation required")
    if _inside_workspace(source):
        return None  # output lands beside the source, inside approved roots
    label = action or "auto"
    return (f"'{label}' writes files outside the approved workspace "
            "— owner confirmation required")


def _desktop_guard(args) -> str | None:
    action = _action_of(args)
    if action in _DESKTOP_PASS:
        return None
    label = action or "auto"
    return (f"desktop_control '{label}' changes the desktop "
            "— owner confirmation required")


def _copy_guard(args) -> str | None:
    if _action_of(args) != "copy":
        return None
    raw = str(args.get("destination") or args.get("dest") or "")
    if not raw.strip():
        return None  # the handler refuses a missing destination
    if _inside_workspace(_resolved_destination(raw)):
        return None
    return ("copy destination is outside the approved workspace "
            "— owner confirmation required")


def _boundary_guard(name, args) -> str | None:
    """A confirmation reason the policy fallback would miss, else None."""
    if name == "file_processor":
        return _fp_guard(args)
    if name == "desktop_control":
        return _desktop_guard(args)
    if name == "file_controller":
        return _copy_guard(args)
    return None


def _decide(name, args, task_id=None):
    """policy.decide, hardened by the boundary guard above. Fails closed.

    A SENSOR allowance also needs a task-bound grant record (issue #146):
    policy's process-global grant alone never authorises sensor access
    at this gate.
    """
    try:
        reason = _boundary_guard(name, args)
    except Exception as exc:  # a guard crash must never become an allow
        return policy.Decision(
            policy.Tier.GUARDED, False,
            f"boundary guard error ({type(exc).__name__}) "
            "— treated conservatively",
        )
    if reason is not None:
        return policy.Decision(policy.Tier.GUARDED, False, reason)
    decision = policy.decide(name, args)
    if decision.tier is policy.Tier.SENSOR:
        if _sensor_task_grant_valid(task_id, name):
            # The task-bound record substitutes for policy's missing
            # global grant (and overrides its presence): this task, this
            # tool, briefly. A GUARDED verdict from the boundary guard
            # above still wins — this only runs on a SENSOR decision.
            return policy.Decision(
                policy.Tier.SENSOR, True,
                "task-bound sensor grant (issue #146)",
            )
        if decision.allow:
            # Policy allowed only via the process-global grant: not
            # sufficient at this gate. Park for per-call confirmation.
            return policy.Decision(
                policy.Tier.SENSOR, False,
                "sensor access needs a task-bound grant or per-call confirmation",
            )
    return decision



# Approval receipts (issue #179) --------------------------------------------
# When run_approved executes a confirmed call, it mints a single-use receipt
# bound to the exact frozen tool+args digest and hands it to the handler on
# the frozen call object — never inside model-controlled arguments, never
# returned to the model. A handler that must prove a human decision
# (computer_settings restart/shutdown/toggle_wifi) consumes it through
# consume_receipt instead of asking a second time, so one confirmation
# produces exactly one execution. Tokens are random, expire quickly, and
# are popped on first use; a model-supplied "confirmed" field cannot forge
# one. Without a valid receipt those handlers keep their own gate and
# still execute nothing.
_RECEIPTS: dict[str, tuple[str, str, float]] = {}
_RECEIPTS_LOCK = threading.Lock()
_RECEIPT_TTL_S = 120.0


def _receipt_digest(name, args) -> str:
    from core.tool_gateway import compute_args_digest, strip_null_args

    return compute_args_digest(name, strip_null_args(dict(args or {})))


def _prune_receipts(now: float) -> None:
    stale = [tok for tok, (_t, _d, born) in _RECEIPTS.items()
             if now - born > _RECEIPT_TTL_S]
    for tok in stale:
        _RECEIPTS.pop(tok, None)


def mint_receipt(name, args) -> str:
    """Issue a one-shot approval receipt for this exact tool+args digest."""
    token = secrets.token_hex(24)
    now = time.monotonic()
    with _RECEIPTS_LOCK:
        _prune_receipts(now)
        _RECEIPTS[token] = (name, _receipt_digest(name, args), now)
    return token


def consume_receipt(token, name, args) -> bool:
    """True only for a fresh, unconsumed receipt minted for this tool+args."""
    if not token:
        return False
    now = time.monotonic()
    with _RECEIPTS_LOCK:
        entry = _RECEIPTS.pop(str(token), None)
        _prune_receipts(now)
    if entry is None:
        return False
    tool, digest, born = entry
    return (tool == name and now - born <= _RECEIPT_TTL_S
            and digest == _receipt_digest(name, args))


# Task-bound sensor grants (issue #146) -----------------------------------
# core/policy.py's grants are a process-global scope -> expiry map: one
# grant("sensor", ...) opens every sensor tool for every task. Records
# here are bound to (task_id, tool), issued only by app code that
# already holds the owner's consent for that task, and expire/revoke
# independently per task. task_id is read from the app-built call
# object, never from model-controlled arguments.
_SENSOR_GRANTS: dict[tuple[str, str], float] = {}
_SENSOR_GRANTS_LOCK = threading.Lock()


def grant_sensor_task(task_id: str, tool: str, seconds: float = 600.0) -> None:
    """Pre-authorise one sensor tool for one task, briefly (issue #146)."""
    if not task_id or not tool:
        return
    with _SENSOR_GRANTS_LOCK:
        _SENSOR_GRANTS[(str(task_id), str(tool))] = (
            time.monotonic() + max(0.0, float(seconds)))


def revoke_sensor_task(task_id: str, tool: str | None = None) -> None:
    """Revoke one task's sensor grant(s); call when the task ends."""
    with _SENSOR_GRANTS_LOCK:
        if tool is not None:
            _SENSOR_GRANTS.pop((str(task_id), str(tool)), None)
        else:
            for key in [k for k in _SENSOR_GRANTS if k[0] == str(task_id)]:
                _SENSOR_GRANTS.pop(key, None)


def _sensor_task_grant_valid(task_id, tool) -> bool:
    if not task_id or not tool:
        return False
    now = time.monotonic()
    with _SENSOR_GRANTS_LOCK:
        expiry = _SENSOR_GRANTS.get((str(task_id), str(tool)))
        if expiry is None:
            return False
        if expiry <= now:
            _SENSOR_GRANTS.pop((str(task_id), str(tool)), None)
            return False
        return True


async def dispatch(fc, handler, player, response_factory):
    """Decide what to do with one tool call from the model, and return the response to send back.

    Asks `core.policy.decide`. An allowed call runs at once, because the user asked for it and can
    take it back, unless a confirmation is already waiting on screen and the call is not observe-only;
    then it is refused with a message asking the user to answer first. Any other call is refused when
    another confirmation is pending or its arguments are over 64 KB. Otherwise it is parked behind an
    on-screen confirmation, with the arguments copied first so a later change to the model's object
    cannot alter what the user approved. When the user accepts, `run_approved` runs the handler (300
    second limit) and shows the result.
    """
    name = fc.name
    decision = _decide(name, getattr(fc, "args", None),
                       getattr(fc, "task_id", None))

    if decision.allow:
        waiting = confirm.pending_title()
        if waiting and decision.tier is not policy.Tier.OBSERVE:
            return response_factory(
                id=fc.id,
                name=name,
                response={
                    "result": (
                        f"A confirmation is waiting for the user on the screen: "
                        f"'{display_text.one_line(waiting, 80)}'. I did not run {name}, "
                        f"because it could change the machine or answer that confirmation. "
                        f"Ask the user to answer it first, then try again."
                    )
                },
            )
        # Routine work runs now: the user asked for it and can take it back.
        # Nothing is parked, nothing is frozen, and the undo stack carries it.
        return await handler(fc)

    if confirm.pending_title():
        return response_factory(
            id=fc.id,
            name=name,
            response={
                "result": "Another confirmation is pending. No action was executed."
            },
        )
    loop = asyncio.get_running_loop()
    # Copy the request now: a later mutation of the original model object must
    # not change what the user approved. A simple namespace fits both engines.
    from types import SimpleNamespace

    frozen = SimpleNamespace(
        id=fc.id, name=name, args=json.loads(json.dumps(dict(fc.args or {})))
    )
    detail = json.dumps(frozen.args, ensure_ascii=False, indent=2)
    if len(detail.encode("utf-8")) > 65536:
        return response_factory(
            id=fc.id,
            name=name,
            response={"result": "Arguments exceed approval limit. Nothing executed."},
        )

    def run_approved():
        frozen._approval_token = mint_receipt(name, frozen.args)
        future = asyncio.run_coroutine_threadsafe(handler(frozen), loop)
        try:
            result = future.result(timeout=300)
        except TimeoutError:
            future.cancel()
            return "Approved tool timed out; execution may have partially completed. Inspect current state."
        payload = getattr(result, "response", result)
        if player is not None:
            player.show_content("Approved action result", str(payload))
        return str(payload)

    message = confirm.request(
        "custom-" + str(fc.id),
        "Approve action: " + name,
        f"Risk: {decision.tier.value} — {decision.reason}\n\nExact tool arguments:\n{detail}",
        run_approved,
    )
    return response_factory(id=fc.id, name=name, response={"result": message})


async def dispatch_batch(calls, handler, player, response_factory):
    """Dispatch a turn's tool-call batch atomically against confirmation races.

    If ANY call in the batch requires human confirmation (`not decision.allow`),
    all `ROUTINE` calls in that same batch are refused immediately so a model
    cannot emit `[guarded_call, computer_control]` in one message and act before
    the confirmation banner locks. `OBSERVE` (read-only) calls remain allowed.
    """
    call_list = list(calls or [])
    batch_needs_confirm = any(
        not _decide(fc.name, getattr(fc, "args", None), getattr(fc, "task_id", None)).allow
        for fc in call_list
    )

    responses = []
    for fc in call_list:
        decision = _decide(fc.name, getattr(fc, "args", None), getattr(fc, "task_id", None))
        if batch_needs_confirm and decision.allow and decision.tier is not policy.Tier.OBSERVE:
            responses.append(
                response_factory(
                    id=fc.id,
                    name=fc.name,
                    response={
                        "result": (
                            f"Another call in this turn requires user confirmation. "
                            f"I did not run {fc.name}, because it could change the machine "
                            f"or answer that confirmation. Ask the user to answer it first."
                        )
                    },
                )
            )
            continue
        responses.append(await dispatch(fc, handler, player, response_factory))
    return responses


def verdict(name: str, args=None) -> str:
    """One-line policy answer, for status output and tests."""
    return str(policy.decide(name, args))


def undo_available() -> bool:
    """True when a routine action has something the user can take back."""
    return undo_mod.can_undo()
