"""Desktop postconditions: a dispatched click is not a completed task (#169).

Sending an OS input event proves nothing about the resulting UI state.
This module is the verify half of observe -> ground -> act -> observe ->
verify, over the snapshots core/ui_tree already captures:

* grounding reuses Snapshot.find, where ambiguity is an error, not a
  coin toss — two "Save" buttons are reported, never guessed between;
* each postcondition is checked against a FRESH snapshot; refs from an
  older snapshot are refused by ui_tree's STALE_REF discipline and
  surface here as a failed verification with the reason attached;
* verify_after() collapses dispatched + postcondition into one honest
  status: "verified" only when the postcondition actually holds,
  "dispatched_unverified" when the input was sent but nothing proves
  the outcome, "failed" when the action itself failed. A caller may
  not upgrade dispatched to success on its own.

Sensor authorization stays where it belongs: task-scoped grants in
core/auth_context/core/custom_gate (#164/#146) gate the capture that
produces snapshots; this module only judges results.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.ui_tree import UiTreeError

VERIFIED = "verified"
DISPATCHED_UNVERIFIED = "dispatched_unverified"
FAILED = "failed"


@dataclass(frozen=True)
class DesktopPostcondition:
    """What must be true of the UI after an action, checked semantically."""

    kind: str                      # element_exists | element_value | element_absent | element_enabled | window_title
    name: str = ""                 # element name (Snapshot.find semantics)
    role: str = ""                 # element role filter, "" = any
    expected: str = ""             # value for element_value; substring for window_title


@dataclass(frozen=True)
class PostconditionResult:
    ok: bool
    detail: str
    kind: str = ""


def _find(snapshot, spec: DesktopPostcondition):
    """(entry, error_text): exactly one of them is set.

    Snapshot.find raises UiTreeError for NOT_FOUND and AMBIGUOUS alike;
    both are grounding failures, and the distinction is preserved in
    the detail so the caller can say "two Save buttons" instead of
    "not verified".
    """
    try:
        return snapshot.find(spec.name, spec.role), ""
    except UiTreeError as error:
        return None, f"{error.code}: {error}"


def verify_postcondition(spec: DesktopPostcondition, snapshot) -> PostconditionResult:
    """Judge one postcondition against one fresh snapshot."""
    if spec.kind == "window_title":
        window = str(getattr(snapshot, "window", "") or "")
        ok = spec.expected in window
        return PostconditionResult(
            ok, f"window {window!r} {'contains' if ok else 'lacks'} {spec.expected!r}",
            spec.kind)
    entry, error = _find(snapshot, spec)
    if spec.kind == "element_absent":
        if error.startswith("NOT_FOUND"):
            return PostconditionResult(True, "element absent as required", spec.kind)
        if error:
            return PostconditionResult(False, f"could not confirm absence ({error})",
                                       spec.kind)
        return PostconditionResult(False, "element still present", spec.kind)
    if error:
        return PostconditionResult(False, f"grounding failed ({error})", spec.kind)
    if spec.kind == "element_exists":
        return PostconditionResult(True, f"found {entry.ref}", spec.kind)
    if spec.kind == "element_value":
        ok = entry.value == spec.expected
        return PostconditionResult(
            ok, f"value is {entry.value!r}, expected {spec.expected!r}", spec.kind)
    if spec.kind == "element_enabled":
        return PostconditionResult(
            bool(entry.enabled), f"enabled={bool(entry.enabled)} (ref {entry.ref})",
            spec.kind)
    return PostconditionResult(False, f"unknown postcondition kind: {spec.kind}",
                                 spec.kind)


def verify_after(*, dispatched: bool, spec: DesktopPostcondition | None,
                 snapshot_after) -> str:
    """The one honest status for an action just taken.

    dispatched=False -> FAILED (the input never landed).
    dispatched=True with no postcondition, or a postcondition that
    does not hold -> DISPATCHED_UNVERIFIED. Only a holding
    postcondition earns VERIFIED.
    """
    if not dispatched:
        return FAILED
    if spec is None:
        return DISPATCHED_UNVERIFIED
    return VERIFIED if verify_postcondition(spec, snapshot_after).ok \
        else DISPATCHED_UNVERIFIED
