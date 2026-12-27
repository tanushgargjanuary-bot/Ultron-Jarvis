"""Ledger self-check (fractal SYS6, Hub batch D10): verify() receipts.

The debounced Ledger trades a crash window for speed; verify() is the
read-back receipt for that trade. These tests pin: verify flushes pending
rows and matches disk, external corruption is detected and sized (not
assumed away), an untouched empty ledger verifies clean, and verify still
works after close().
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from custom_jarvis.metacog import Ledger  # noqa: E402


class LedgerVerifyTests(unittest.TestCase):
    def _populated(self, directory: str) -> Ledger:
        ledger = Ledger(Path(directory) / "ledger.json")
        ledger.record_prediction("claim one", 0.7)
        ledger.record_prediction("claim two", 0.4)
        ledger.record_lesson("trigger", "mistake", "check before acting")
        ledger.record_attempt("general", "strat", True)
        return ledger

    def test_verify_flushes_and_matches_disk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = self._populated(tmp)
            try:
                result = ledger.verify()
            finally:
                ledger.close()
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["memory_predictions"], 2)
            self.assertEqual(result["disk_predictions"], 2)
            self.assertEqual(result["memory_lessons"], 1)
            self.assertEqual(result["disk_lessons"], 1)
            self.assertEqual(result["memory_strategies"], 1)
            self.assertEqual(result["disk_strategies"], 1)

    def test_verify_detects_external_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = self._populated(tmp)
            try:
                self.assertTrue(ledger.verify()["ok"])
                ledger.path.write_text("{ truncated", encoding="utf-8")
                result = ledger.verify()
            finally:
                ledger.close()
            self.assertFalse(result["ok"], result)
            self.assertEqual(result["memory_predictions"], 2)
            self.assertEqual(result["disk_predictions"], 0)

    def test_verify_empty_ledger_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "empty.json")
            try:
                result = ledger.verify()
            finally:
                ledger.close()
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["memory_predictions"], 0)
            self.assertEqual(result["disk_predictions"], 0)

    def test_verify_after_close_reads_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = self._populated(tmp)
            ledger.close()
            result = ledger.verify()
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["disk_predictions"], 2)


if __name__ == "__main__":
    unittest.main()
