# -*- coding: utf-8 -*-
"""Setup overlay: paste-any-key detection wiring (ui.SetupOverlay).

The detector itself is covered by tests/test_api_key_detect.py; this
file covers the Qt glue: a hint while typing, and the key moving into
its detected home (Gemini field or provider field + combo selection)
when the paste-any-key entry finishes editing. Ambiguous keys must
change nothing.
"""

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    import ui
except ImportError as exc:      # pragma: no cover - environment without Qt
    raise unittest.SkipTest(str(exc)) from exc

APP = QApplication.instance() or QApplication([])


class PasteAnyKeyTests(unittest.TestCase):
    def setUp(self):
        self.ov = ui.SetupOverlay()

    def tearDown(self):
        self.ov.close()
        self.ov.deleteLater()

    def test_groq_key_selects_groq_and_moves_the_key(self):
        key = "gsk_" + "z" * 40
        self.ov._any_key_input.setText(key)
        self.ov._apply_any_key()
        combo = self.ov._svc_combo
        self.assertEqual(combo.itemData(combo.currentIndex()), "groq")
        self.assertEqual(self.ov._prov_key_input.text(), key)
        self.assertEqual(self.ov._any_key_input.text(), "")

    def test_gemini_key_goes_to_the_live_brain_field(self):
        key = "AIza" + "A" * 35
        self.ov._any_key_input.setText(key)
        self.ov._apply_any_key()
        self.assertEqual(self.ov._key_input.text(), key)

    def test_hint_names_the_platform_without_moving_anything(self):
        self.ov._any_key_input.setText("gsk_" + "z" * 40)
        self.ov._on_any_key_hint(self.ov._any_key_input.text())
        self.assertIn("Groq", self.ov._any_hint.text())
        # A hint must never disturb the real fields mid-typing.
        self.assertEqual(self.ov._prov_key_input.text(), "")
        self.assertEqual(self.ov._key_input.text(), "")

    def test_ambiguous_key_changes_nothing(self):
        self.ov._any_key_input.setText("0123456789abcdef" * 2)
        self.ov._apply_any_key()
        self.assertEqual(self.ov._prov_key_input.text(), "")
        self.assertEqual(self.ov._key_input.text(), "")
        self.assertEqual(len(self.ov._any_key_input.text()), 32)

    def test_provider_key_mismatch_is_flagged_not_switched(self):
        # Combo starts on the first catalog entry; a Groq key typed into
        # the provider field keeps the user's platform but warns.
        before = self.ov._svc_combo.currentIndex()
        self.ov._prov_key_input.setText("gsk_" + "z" * 40)
        self.assertEqual(self.ov._svc_combo.currentIndex(), before)
        if self.ov._current_entry()["id"] != "groq":
            self.assertIn("Groq", self.ov._any_hint.text())


if __name__ == "__main__":
    unittest.main()
