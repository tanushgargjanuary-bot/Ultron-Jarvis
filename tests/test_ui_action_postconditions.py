"""#169: Session.act verifies postconditions against a FRESH snapshot.

Dispatched is not verified: only a fresh re-observe proving the
postcondition earns verification="verified".
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.desktop_postconditions import DesktopPostcondition
from core.ui_action import Session
from core.ui_tree import Node


def window(*children, name="Notes"):
    return Node(role="Window", name=name, children=tuple(children))


def button(name):
    return Node(role="Button", name=name, actions=("invoke",))


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class MutatingAdapter:
    """Clicking Save makes a 'Saved' status appear in the next snapshot."""

    name = "fake"

    def __init__(self, *, fail_second_snapshot=False):
        self.saved = False
        self.snapshots = 0
        self.fail_second_snapshot = fail_second_snapshot

    def capabilities(self):
        return {"uia"}

    def snapshot(self, app="", root_ref=None, max_depth=None):
        self.snapshots += 1
        if self.fail_second_snapshot and self.snapshots > 1:
            raise RuntimeError("window gone")
        children = [button("Save")]
        if self.saved:
            children.append(Node(role="Text", name="Saved"))
        return window(*children)

    def perform(self, entry, action, value=""):
        if entry.name == "Save":
            self.saved = True

    def probe(self, entry):
        return None


def make_session(adapter):
    clock = FakeClock()
    return Session(adapter, clock=clock, sleeper=clock.sleep)


class ActPostconditionTests(unittest.TestCase):

    def test_no_postcondition_means_no_verification_claim(self):
        session = make_session(MutatingAdapter())
        session.observe("Notes")
        result = session.act("Save")
        self.assertTrue(result.ok)
        self.assertEqual(result.verification, "")
        self.assertNotIn("verification", result.as_dict())

    def test_holding_postcondition_is_verified_on_fresh_snapshot(self):
        adapter = MutatingAdapter()
        session = make_session(adapter)
        session.observe("Notes")
        spec = DesktopPostcondition(kind="element_exists", name="Saved")
        result = session.act("Save", postcondition=spec)
        self.assertEqual(result.verification, "verified")
        self.assertEqual(result.as_dict()["verification"], "verified")
        self.assertGreaterEqual(adapter.snapshots, 2)  # fresh re-observe

    def test_unproven_postcondition_is_dispatched_unverified(self):
        session = make_session(MutatingAdapter())
        session.observe("Notes")
        spec = DesktopPostcondition(kind="element_exists", name="Never")
        result = session.act("Save", postcondition=spec)
        self.assertTrue(result.ok)  # the click DID happen
        self.assertEqual(result.verification, "dispatched_unverified")
        self.assertIn("unverified", result.message)

    def test_fresh_observe_failure_stays_unverified_not_failed(self):
        session = make_session(MutatingAdapter(fail_second_snapshot=True))
        session.observe("Notes")
        spec = DesktopPostcondition(kind="element_exists", name="Saved")
        result = session.act("Save", postcondition=spec)
        self.assertTrue(result.ok)
        self.assertEqual(result.verification, "dispatched_unverified")


if __name__ == "__main__":
    unittest.main()
