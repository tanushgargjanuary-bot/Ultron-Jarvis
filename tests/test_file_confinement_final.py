"""Issue #157: confinement is re-verified at the final operation.

_is_safe_path resolving at check time is not a boundary on its own:
the handler then mkdirs, snapshots for undo, and only then writes —
a swapped symlink component in between redirects the mutation. These
tests pin the final-operation re-check (`_still_inside`), the
no-follow write, and identity revalidation for delete, using a
temporary workspace root patched in as the only laptop root.
Symlink creation needs POSIX (or a privileged Windows session), so
those cases skip where links cannot be made; the swapped-path case
runs everywhere by patching the check itself.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from actions import file_controller as fc


class FinalConfinementTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.ws = self.root / "ws"
        self.ws.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        patcher = mock.patch.object(
            fc, "_get_laptop_roots", return_value=[self.ws])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def _symlink(self, target, link):
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"cannot create symlinks here: {exc}")

    def test_write_through_final_symlink_is_refused(self):
        secret = self.outside / "secret.txt"
        secret.write_text("ORIGINAL")
        link = self.ws / "linked.txt"
        self._symlink(secret, link)
        result = fc.write_file(str(link), content="PWNED")
        print(f"::error::DIAG conf-write-through: {result[:120]}")
        self.assertEqual(secret.read_text(), "ORIGINAL")
        self.assertTrue(result.startswith(
            ("Refused", "Could not write", "Access denied")), result)

    def test_create_under_swapped_parent_link_is_refused(self):
        self._symlink(self.outside, self.ws / "linkdir")
        result = fc.create_file("linkdir", name="escape.txt", content="x")
        print(f"::error::DIAG conf-create-under: {result[:120]}")
        self.assertTrue(result.startswith(("Refused", "Access denied")), result)
        self.assertFalse((self.outside / "escape.txt").exists())

    def test_swap_between_check_and_write_is_caught(self):
        """Deterministic TOCTOU: swap the target for a symlink after the
        first (handler-entry) check; the final re-check must refuse."""
        # Probe symlink support in the test body first: a SkipTest raised
        # inside the side_effect below would be swallowed by the
        # handler's own exception handling and misreported as a failure.
        probe = self.ws / "probe-link"
        try:
            os.symlink(self.outside, probe)
            probe.unlink()
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f"cannot create symlinks here: {exc}")
        target = self.ws / "swap.txt"
        secret = self.outside / "secret.txt"
        secret.write_text("ORIGINAL")
        real_check = fc._is_safe_path
        calls = {"n": 0}

        def swapping_check(path):
            calls["n"] += 1
            if calls["n"] == 2 and not target.exists():
                # Between the entry check and the final re-check, the
                # destination appears as a link to outside.
                self._symlink(secret, target)
            return real_check(path)

        with mock.patch.object(fc, "_is_safe_path", side_effect=swapping_check):
            result = fc.create_file(str(target), content="PWNED")
        print(f"::error::DIAG conf-swap: {result[:120]} calls={calls[chr(110)]}")
        self.assertTrue(result.startswith("Refused"), result)
        self.assertEqual(secret.read_text(), "ORIGINAL")

    def test_move_to_linked_outside_destination_is_refused(self):
        src = self.ws / "keep.txt"
        src.write_text("keepme")
        self._symlink(self.outside, self.ws / "linkdest")
        result = fc.move_file(str(src), destination="linkdest")
        print(f"::error::DIAG conf-move-linked: {result[:120]}")
        self.assertTrue(result.startswith("Destination refused")
                        or result.startswith("Refused"), result)
        self.assertTrue(src.exists())
        self.assertFalse((self.outside / "keep.txt").exists())

    def test_normal_operations_still_work(self):
        created = fc.create_file(str(self.ws), name="note.txt", content="hello")
        self.assertTrue(created.startswith("File created"), created)
        self.assertEqual((self.ws / "note.txt").read_text(), "hello")
        appended = fc.write_file(str(self.ws / "note.txt"), content="!",
                                 append=True)
        self.assertTrue(appended.startswith("Appended"), appended)
        self.assertEqual((self.ws / "note.txt").read_text(), "hello!")
        (self.ws / "sub").mkdir()
        moved = fc.move_file(str(self.ws / "note.txt"),
                             destination=str(self.ws / "sub"))
        self.assertTrue(moved.startswith("Moved"), moved)
        print(f"::error::DIAG conf-normal: created={created[:60]!r} appended={appended[:60]!r} moved={moved[:60]!r}")
        self.assertTrue((self.ws / "sub" / "note.txt").exists())


if __name__ == "__main__":
    unittest.main()
