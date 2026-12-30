"""Issue #169: dispatched input is never reported as verified success.

Postconditions are judged against fresh ui_tree snapshots: semantic
element existence/value/enabled, absence, and window title. Ambiguous
grounding (two "Save" buttons) is a failure with the reason attached,
and verify_after() is the only path to a VERIFIED status.
"""

from __future__ import annotations

import unittest

from core.desktop_postconditions import (
    DISPATCHED_UNVERIFIED,
    FAILED,
    VERIFIED,
    DesktopPostcondition,
    verify_after,
    verify_postcondition,
)
from core.ui_tree import Node, Snapshot


def _snapshot(window="Report — Editor"):
    return Snapshot.capture(
        Node(role="window", name="Report", children=(
            Node(role="button", name="Save", actions=("invoke",)),
            Node(role="textbox", name="Title", value="Draft",
                 actions=("set_value",)),
            Node(role="button", name="Delete", enabled=False,
                 actions=("invoke",)),
        )),
        app="Editor", window=window)


class DesktopPostconditionTests(unittest.TestCase):
    def test_element_exists(self):
        result = verify_postcondition(
            DesktopPostcondition("element_exists", name="Save", role="button"),
            _snapshot())
        self.assertTrue(result.ok, result.detail)

    def test_element_value_match_and_mismatch(self):
        spec = DesktopPostcondition("element_value", name="Title",
                                    role="textbox", expected="Draft")
        self.assertTrue(verify_postcondition(spec, _snapshot()).ok)
        spec = DesktopPostcondition("element_value", name="Title",
                                    role="textbox", expected="Final")
        self.assertFalse(verify_postcondition(spec, _snapshot()).ok)

    def test_element_enabled(self):
        spec = DesktopPostcondition("element_enabled", name="Delete",
                                    role="button")
        self.assertFalse(verify_postcondition(spec, _snapshot()).ok)
        spec = DesktopPostcondition("element_enabled", name="Save",
                                    role="button")
        self.assertTrue(verify_postcondition(spec, _snapshot()).ok)

    def test_element_absent(self):
        spec = DesktopPostcondition("element_absent", name="Export",
                                    role="button")
        self.assertTrue(verify_postcondition(spec, _snapshot()).ok)
        spec = DesktopPostcondition("element_absent", name="Save",
                                    role="button")
        self.assertFalse(verify_postcondition(spec, _snapshot()).ok)

    def test_window_title_substring(self):
        spec = DesktopPostcondition("window_title", expected="Report")
        self.assertTrue(verify_postcondition(spec, _snapshot()).ok)
        spec = DesktopPostcondition("window_title", expected="Settings")
        self.assertFalse(verify_postcondition(spec, _snapshot()).ok)

    def test_ambiguous_target_fails_with_reason(self):
        snap = Snapshot.capture(
            Node(role="window", children=(
                Node(role="button", name="Save", actions=("invoke",)),
                Node(role="button", name="Save", actions=("invoke",)),
            )), app="Editor", window="W")
        result = verify_postcondition(
            DesktopPostcondition("element_exists", name="Save", role="button"),
            snap)
        self.assertFalse(result.ok)
        self.assertIn("AMBIGUOUS", result.detail)

    def test_missing_element_fails_not_found(self):
        result = verify_postcondition(
            DesktopPostcondition("element_exists", name="Nope"), _snapshot())
        self.assertFalse(result.ok)
        self.assertIn("NOT_FOUND", result.detail)

    def test_verify_after_statuses(self):
        snap = _snapshot()
        spec = DesktopPostcondition("element_exists", name="Save", role="button")
        self.assertEqual(verify_after(dispatched=False, spec=spec,
                                      snapshot_after=snap), FAILED)
        self.assertEqual(verify_after(dispatched=True, spec=None,
                                      snapshot_after=snap), DISPATCHED_UNVERIFIED)
        bad = DesktopPostcondition("element_exists", name="Nope")
        self.assertEqual(verify_after(dispatched=True, spec=bad,
                                      snapshot_after=snap), DISPATCHED_UNVERIFIED)
        self.assertEqual(verify_after(dispatched=True, spec=spec,
                                      snapshot_after=snap), VERIFIED)


if __name__ == "__main__":
    unittest.main()
