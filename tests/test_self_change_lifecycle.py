"""Issue #152: self-change lifecycle proofs against the public API.

core/self_change.py is protected, so this file proves behaviour at its
public seams (propose / rehearse / confirm / apply / revert) without
editing it: stale-digest TOCTOU in both directions, confirmation replay,
the second-apply digest block, restart (module reload — proposals live
in the store file) between every stage, and the symlink-alias refusal
`_inside` already implements. Any future defect found here becomes a
proposal hunk instead of an edit.
"""

from __future__ import annotations

import importlib
import os
import tempfile
import unittest
from pathlib import Path

from core import self_change as sc

ORIGINAL = "x = 'hi'\nhello = True\n"


class SelfChangeLifecycleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.project = base / "project"
        (self.project / "core").mkdir(parents=True)
        (self.project / "core" / "policy.py").write_text("# referee\n")
        # write_bytes, not write_text: on Windows write_text translates
        # \n to \r\n, which would make the byte-exact revert assertion
        # compare against the wrong "original".
        (self.project / "app.py").write_bytes(ORIGINAL.encode())
        self.store = base / "store"
        sc.set_root(self.project)
        sc.set_store(self.store)
        self.addCleanup(self._reset)

    def _reset(self):
        sc.set_root(None)
        sc.set_store(None)
        self._tmp.cleanup()

    def _fully_confirm(self, pid):
        sc.confirm(pid, "voice")
        sc.confirm(pid, "panel")

    def _applied(self, find="'hi'", replace="'hey'"):
        proposal = sc.propose("app.py", "test change",
                              find=find, replace=replace)
        sc.rehearse(proposal["id"])
        self._fully_confirm(proposal["id"])
        sc.apply(proposal["id"])
        return proposal["id"]

    # --- confirmation replay -------------------------------------------
    def test_apply_needs_two_confirmations_from_two_places(self):
        proposal = sc.propose("app.py", "x", find="'hi'", replace="'hey'")
        sc.rehearse(proposal["id"])
        with self.assertRaises(ValueError):
            sc.apply(proposal["id"])
        sc.confirm(proposal["id"], "voice")
        with self.assertRaises(ValueError):
            sc.apply(proposal["id"])

    def test_same_channel_cannot_confirm_twice(self):
        proposal = sc.propose("app.py", "x", find="'hi'", replace="'hey'")
        sc.confirm(proposal["id"], "voice")
        again = sc.confirm(proposal["id"], "voice")
        self.assertIn("already recorded", again)
        with self.assertRaises(ValueError):
            sc.apply(proposal["id"])

    def test_unknown_channel_is_refused(self):
        proposal = sc.propose("app.py", "x", find="'hi'", replace="'hey'")
        result = sc.confirm(proposal["id"], "carrier-pigeon")
        self.assertIn("not one of them", result)

    def test_apply_needs_a_passing_rehearsal(self):
        proposal = sc.propose("app.py", "x", find="'hi'", replace="'hey'")
        self._fully_confirm(proposal["id"])
        with self.assertRaises(ValueError):
            sc.apply(proposal["id"])

    # --- stale digest / TOCTOU ------------------------------------------
    def test_edit_after_propose_blocks_apply_and_survives(self):
        proposal = sc.propose("app.py", "x", find="'hi'", replace="'hey'")
        sc.rehearse(proposal["id"])
        self._fully_confirm(proposal["id"])
        (self.project / "app.py").write_text("someone else was here\n")
        with self.assertRaises(ValueError):
            sc.apply(proposal["id"])
        self.assertEqual((self.project / "app.py").read_text(),
                         "someone else was here\n")

    def test_edit_after_apply_blocks_revert_and_survives(self):
        pid = self._applied()
        (self.project / "app.py").write_text("edited after apply\n")
        result = sc.revert(pid)
        self.assertIn("changed after", result)
        self.assertEqual((self.project / "app.py").read_text(),
                         "edited after apply\n")

    def test_duplicate_proposals_second_apply_is_digest_blocked(self):
        first = sc.propose("app.py", "one", find="'hi'", replace="'hey'")
        second = sc.propose("app.py", "two", find="hello", replace="goodbye")
        for p in (first, second):
            sc.rehearse(p["id"])
            self._fully_confirm(p["id"])
        sc.apply(first["id"])
        with self.assertRaises(ValueError):
            sc.apply(second["id"])

    def test_second_apply_of_same_proposal_is_refused(self):
        pid = self._applied()
        with self.assertRaises(ValueError):
            sc.apply(pid)

    def test_second_revert_has_nothing_to_put_back(self):
        pid = self._applied()
        sc.revert(pid)
        result = sc.revert(pid)
        self.assertIn("never applied", result)

    # --- restart (module reload) between stages --------------------------
    def test_restart_between_every_stage(self):
        proposal = sc.propose("app.py", "x", find="'hi'", replace="'hey'")
        pid = proposal["id"]

        def restart():
            importlib.reload(sc)
            sc.set_root(self.project)
            sc.set_store(self.store)

        restart()                       # after propose
        sc.rehearse(pid)
        restart()                       # after rehearse
        sc.confirm(pid, "voice")
        restart()                       # mid-confirmations
        sc.confirm(pid, "panel")
        sc.apply(pid)
        self.assertEqual((self.project / "app.py").read_text(),
                         "x = 'hey'\nhello = True\n")
        restart()                       # after apply
        sc.revert(pid)
        self.assertEqual((self.project / "app.py").read_text(), ORIGINAL)

    # --- protected paths and symlink alias --------------------------------
    def test_protected_file_refused_directly(self):
        with self.assertRaises(ValueError):
            sc.propose("core/policy.py", "x", find="referee", replace="owned")

    def test_symlink_alias_to_protected_file_refused(self):
        link = self.project / "alias.py"
        try:
            os.symlink(self.project / "core" / "policy.py", link)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"cannot create symlinks here: {exc}")
        with self.assertRaises(ValueError):
            sc.propose("alias.py", "x", find="referee", replace="owned")
        self.assertEqual(
            (self.project / "core" / "policy.py").read_text(), "# referee\n")

    # --- rollback byte-exactness -------------------------------------------
    def test_revert_is_byte_exact(self):
        pid = self._applied()
        sc.revert(pid)
        actual = (self.project / "app.py").read_bytes()
        self.assertEqual(actual, ORIGINAL.encode())


if __name__ == "__main__":
    unittest.main()
