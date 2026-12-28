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


class ReopenedSetupTests(unittest.TestCase):
    """A setup panel reopened after a refusal must show what is saved and
    name the box that was refused — blank boxes read as a wiped setup."""

    def setUp(self):
        self.ov = ui.SetupOverlay()
        self.ov.show()
        APP.processEvents()

    def tearDown(self):
        self.ov.close()
        self.ov.deleteLater()

    def test_constructor_prefills_saved_setup(self):
        ov = ui.SetupOverlay(saved_gemini_key="AIza" + "E" * 35)
        try:
            self.assertEqual(ov._key_input.text(), "AIza" + "E" * 35)
        finally:
            ov.close()
            ov.deleteLater()

    def test_prefill_shows_saved_key_and_providers(self):
        entry = self.ov._catalog[0]
        self.ov.prefill(
            "AIza" + "A" * 35,
            [{"id": f"openai_compat@{entry['id']}",
              "values": {"base_url": "http://127.0.0.1:11434/v1",
                         "model": "some-model"}}],
        )
        self.assertEqual(self.ov._key_input.text(), "AIza" + "A" * 35)
        self.assertEqual(len(self.ov._added), 1)
        self.assertEqual(self.ov._added[0]["label"], entry["label"])
        self.assertEqual(self.ov._added[0]["model"], "some-model")

    def test_prefill_never_overwrites_typed_text(self):
        self.ov._key_input.setText("typed-by-owner")
        self.ov.prefill("AIza" + "B" * 35, [])
        self.assertEqual(self.ov._key_input.text(), "typed-by-owner")

    def test_mark_key_rejected_names_the_gemini_box(self):
        self.ov._key_input.setText("AIza" + "C" * 35)
        self.ov.mark_key_rejected()
        APP.processEvents()
        self.assertTrue(self.ov._key_banner.isVisible())
        self.assertIn("AIza", self.ov._key_banner.text())
        self.assertIn("GEMINI LIVE", self.ov._key_banner.text())
        self.assertTrue(self.ov._key_bad)

    def test_typing_a_replacement_clears_the_rejected_state(self):
        self.ov._key_input.setText("AIza" + "C" * 35)
        self.ov.mark_key_rejected()
        self.ov._key_input.setText("AIza" + "D" * 35)
        self.assertFalse(self.ov._key_banner.isVisible())
        self.assertFalse(self.ov._key_bad)

    def test_submit_refuses_the_unchanged_rejected_key(self):
        self.ov._key_input.setText("AIza" + "C" * 35)
        self.ov.mark_key_rejected()
        emitted = []
        self.ov.done.connect(emitted.append)
        self.ov._submit()
        self.assertEqual(emitted, [])
        self.assertIn("same key Google just refused", self.ov._error.text())


class WrongSlotKeyTests(unittest.TestCase):
    """A key shaped like another platform's, sitting in the GEMINI LIVE box,
    is refused at submit by name — however correct or unexpired it is, it
    cannot open the voice session, and saving it loops Google's refusal."""

    def setUp(self):
        self.ov = ui.SetupOverlay()
        self.ov.show()
        APP.processEvents()
        self.emitted = []
        self.ov.done.connect(self.emitted.append)

    def tearDown(self):
        self.ov.close()
        self.ov.deleteLater()

    def test_groq_shaped_key_in_gemini_box_is_refused_by_name(self):
        self.ov._key_input.setText("gsk_" + "z" * 40)
        self.ov._submit()
        self.assertEqual(self.emitted, [])
        self.assertIn("Groq", self.ov._error.text())
        self.assertIn("provider row", self.ov._error.text())
        self.assertTrue(self.ov._key_bad)

    def test_gemini_shaped_key_submits(self):
        key = "AIza" + "A" * 35
        self.ov._key_input.setText(key)
        self.ov._submit()
        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(self.emitted[0]["gemini_api_key"], key)

    def test_unrecognised_shape_is_not_blocked_locally(self):
        # Format detection must never false-block: an unrecognised shape goes
        # through and Google arbitrates, exactly as before this guard.
        self.ov._key_input.setText("not-a-key-shape")
        self.ov._submit()
        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(self.emitted[0]["gemini_api_key"], "not-a-key-shape")


class AqKeyTests(unittest.TestCase):
    """New-format Google Auth keys (AQ.…): detected and routed like AIza
    keys, never refused as another platform's, and a truncated paste warns
    instead of routing."""

    def setUp(self):
        self.ov = ui.SetupOverlay()
        self.ov.show()
        APP.processEvents()
        self.emitted = []
        self.ov.done.connect(self.emitted.append)

    def tearDown(self):
        self.ov.close()
        self.ov.deleteLater()

    def test_aq_key_routes_from_paste_any_key_into_gemini_box(self):
        key = "AQ." + "A" * 50
        self.ov._any_key_input.setText(key)
        APP.processEvents()
        self.assertIn("Google Gemini", self.ov._any_hint.text())
        self.ov._apply_any_key()
        self.assertEqual(self.ov._key_input.text(), key)
        self.assertIn("voice brain set", self.ov._any_hint.text())

    def test_aq_key_in_gemini_box_submits(self):
        key = "AQ." + "B" * 50
        self.ov._key_input.setText(key)
        self.ov._submit()
        self.assertEqual(len(self.emitted), 1)
        self.assertEqual(self.emitted[0]["gemini_api_key"], key)

    def test_truncated_aq_key_warns_and_does_not_route(self):
        self.ov._any_key_input.setText("AQ." + "A" * 20)
        APP.processEvents()
        self.assertIn("truncated", self.ov._any_hint.text())
        self.ov._apply_any_key()
        self.assertEqual(self.ov._key_input.text(), "")


class KeyPreviewTests(unittest.TestCase):
    """Each key field shows first4…last4 + length (owner request), while
    the field itself keeps Password echo and its text is never altered."""

    def setUp(self):
        self.ov = ui.SetupOverlay()
        self.ov.show()
        APP.processEvents()

    def tearDown(self):
        self.ov.close()
        self.ov.deleteLater()

    def test_gemini_field_previews_first_and_last_four(self):
        key = "AIza" + "A" * 31 + "wxyz"   # 39 chars, like a real Gemini key
        self.ov._key_input.setText(key)
        APP.processEvents()
        self.assertEqual(self.ov._key_preview.text(), "AIza…wxyz · 39 chars")
        self.assertEqual(self.ov._key_input.text(), key)

    def test_short_key_shows_only_length(self):
        self.ov._prov_key_input.setText("gsk_short")
        APP.processEvents()
        self.assertEqual(self.ov._prov_key_preview.text(), "•••• · 9 chars")

    def test_empty_key_shows_nothing(self):
        self.ov._any_key_input.setText("x")
        self.ov._any_key_input.clear()
        APP.processEvents()
        self.assertEqual(self.ov._any_key_preview.text(), "")

    def test_preview_text_helper_bounds(self):
        show = ui.SetupOverlay._key_preview_text
        self.assertEqual(show(""), "")
        self.assertEqual(show("12345678901"), "•••• · 11 chars")
        self.assertEqual(show("gsk_" + "z" * 40), "gsk_…zzzz · 44 chars")


if __name__ == "__main__":
    unittest.main()
