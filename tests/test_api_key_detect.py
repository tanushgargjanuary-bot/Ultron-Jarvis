"""Paste-any-key onboarding: providers/key_detect.py.

Every key below is synthetic (prefix + filler). The contract under test:
distinctive vendor prefixes are certain, shared shapes are likely or
ambiguous (never silently guessed), unsupported platforms are reported
as detected-but-unsupported, and a Detection never carries the full key.
"""

import unittest

from providers.key_detect import application_plan, detect_api_key, masked_key


class CertainPrefixTests(unittest.TestCase):
    def test_gemini_key_goes_to_the_live_brain_slot(self):
        det = detect_api_key("AIza" + "A" * 35)
        self.assertEqual(det.provider_id, "gemini")
        self.assertEqual(det.kind, "gemini_live")
        self.assertEqual(det.confidence, "certain")
        self.assertEqual(application_plan(det)["slot"], "gemini_api_key")

    def test_groq_openrouter_xai_cerebras_prefixes(self):
        cases = {
            "gsk_" + "a" * 40: "groq",
            "sk-or-v1-" + "b" * 40: "openrouter",
            "xai-" + "c" * 40: "xai",
            "csk-" + "d" * 40: "cerebras",
            "sk-proj-" + "e" * 40: "openai",
        }
        for key, provider_id in cases.items():
            with self.subTest(provider=provider_id):
                det = detect_api_key(key)
                self.assertEqual(det.provider_id, provider_id)
                self.assertEqual(det.confidence, "certain")
                plan = application_plan(det)
                self.assertEqual(plan["slot"], "provider")
                self.assertEqual(plan["provider_id"], provider_id)
                self.assertTrue(plan["base_url"].startswith("http"))


class LikelyShapeTests(unittest.TestCase):
    def test_deepseek_sk_hex_is_likely_not_certain(self):
        det = detect_api_key("sk-" + "0123456789abcdef" * 2)
        self.assertEqual(det.provider_id, "deepseek")
        self.assertEqual(det.confidence, "likely")

    def test_long_sk_key_is_likely_openai(self):
        det = detect_api_key("sk-" + "A1" * 24)
        self.assertEqual(det.provider_id, "openai")
        self.assertEqual(det.confidence, "likely")

    def test_64_hex_is_likely_together(self):
        det = detect_api_key("ab" * 32)
        self.assertEqual(det.provider_id, "together")
        self.assertEqual(det.confidence, "likely")

    def test_jwt_shape_is_likely_minimax(self):
        det = detect_api_key("eyJ" + "a" * 40 + "." + "b" * 40 + "." + "c" * 20)
        self.assertEqual(det.provider_id, "minimax")
        self.assertEqual(det.confidence, "likely")


class AmbiguousAndUnknownTests(unittest.TestCase):
    def test_bare_32_hex_is_ambiguous_between_llm_and_tts(self):
        det = detect_api_key("0123456789abcdef" * 2)
        self.assertEqual(det.confidence, "ambiguous")
        kinds = {kind for _pid, _label, kind in det.candidates}
        self.assertEqual(kinds, {"llm", "tts"})
        self.assertEqual(application_plan(det)["slot"], "manual")

    def test_garbage_is_unknown_and_manual(self):
        det = detect_api_key("hello world this is not a key")
        self.assertEqual(det.confidence, "unknown")
        self.assertEqual(application_plan(det)["slot"], "manual")

    def test_empty_input(self):
        det = detect_api_key("   ")
        self.assertEqual(det.confidence, "unknown")
        self.assertEqual(det.masked, "")


class UnsupportedPlatformTests(unittest.TestCase):
    def test_anthropic_is_detected_but_not_silently_configured(self):
        det = detect_api_key("sk-ant-api03-" + "a" * 40)
        self.assertEqual(det.provider_id, "anthropic")
        self.assertEqual(det.confidence, "certain")
        self.assertFalse(det.supported)
        self.assertEqual(application_plan(det)["slot"], "manual")

    def test_huggingface_token_detected_unsupported(self):
        det = detect_api_key("hf_" + "a" * 30)
        self.assertEqual(det.provider_id, "huggingface")
        self.assertFalse(det.supported)


class HygieneTests(unittest.TestCase):
    def test_detection_never_carries_the_full_key(self):
        key = "gsk_" + "z" * 40
        det = detect_api_key(key)
        self.assertNotIn(key, repr(det))
        self.assertNotIn(key[8:], det.masked)

    def test_masked_preview_shape(self):
        self.assertEqual(masked_key("gsk_abcdef"), "gsk_…ef")
        self.assertEqual(masked_key("short"), "••••")
        self.assertEqual(masked_key(""), "")

    def test_paste_artifacts_are_cleaned(self):
        det = detect_api_key('  "Bearer gsk_' + "q" * 40 + '"  ')
        self.assertEqual(det.provider_id, "groq")



class TruncatedKeyTests(unittest.TestCase):
    """Recognised-prefix keys below plausible length are warned, not slotted."""

    def test_short_gemini_prefix_flagged_incomplete(self) -> None:
        det = detect_api_key("AIza" + "A" * 10)
        self.assertEqual(det.provider_id, "gemini")
        self.assertEqual(det.confidence, "certain")
        self.assertTrue(det.incomplete)
        self.assertIn("truncated", det.reason)

    def test_aq_auth_key_detected_as_gemini(self) -> None:
        from providers.key_detect import application_plan

        det = detect_api_key("AQ." + "A" * 50)   # 53 chars, new Google Auth format
        self.assertEqual(det.provider_id, "gemini")
        self.assertEqual(det.confidence, "certain")
        self.assertEqual(det.kind, "gemini_live")
        self.assertFalse(det.incomplete)
        self.assertEqual(application_plan(det)["slot"], "gemini_api_key")

    def test_truncated_aq_key_warns_and_stays_manual(self) -> None:
        from providers.key_detect import application_plan

        det = detect_api_key("AQ." + "A" * 20)   # e.g. the masked list display copied
        self.assertEqual(det.provider_id, "gemini")
        self.assertTrue(det.incomplete)
        self.assertIn("truncated", det.reason)
        self.assertEqual(application_plan(det)["slot"], "manual")

    def test_short_groq_hf_and_anthropic_flagged(self) -> None:
        self.assertTrue(detect_api_key("gsk_" + "a" * 10).incomplete)
        self.assertTrue(detect_api_key("hf_" + "a" * 5).incomplete)
        self.assertTrue(detect_api_key("sk-ant-" + "a" * 10).incomplete)

    def test_full_length_keys_not_incomplete(self) -> None:
        for key in ("AIza" + "A" * 35, "AQ." + "A" * 50, "gsk_" + "a" * 40,
                    "hf_" + "a" * 34):
            self.assertFalse(detect_api_key(key).incomplete, key[:6])

    def test_too_short_to_recognise_stays_unknown(self) -> None:
        det = detect_api_key("AIza")
        self.assertEqual(det.confidence, "unknown")
        self.assertFalse(det.incomplete)

    def test_incomplete_keys_route_to_manual_slot(self) -> None:
        from providers.key_detect import application_plan

        det = detect_api_key("gsk_" + "a" * 10)
        self.assertTrue(det.supported)
        self.assertEqual(application_plan(det)["slot"], "manual")


class AuthKeyScrubTests(unittest.TestCase):
    """New-format AQ. keys are scrubbed like AIza keys wherever secrets are masked."""

    def test_crash_redact_covers_aq_keys(self):
        from core.crash import redact

        key = "AQ." + "Ab3-" * 12
        self.assertNotIn(key, redact(f"failed with {key}"))

    def test_reconnect_credential_scrub_covers_aq_keys(self):
        from core.reconnect_policy import _CREDENTIAL

        key = "AQ." + "Ab3-" * 12
        out = _CREDENTIAL.sub("[redacted]", f"APIError: key {key} refused")
        self.assertNotIn(key, out)

    def test_ship_and_scan_shapes_cover_aq_keys(self):
        from custom_jarvis.ship import _TOKEN_SHAPES
        from scripts.deep_scan import SECRET_SHAPES

        key = "AQ." + "aB3-" * 12
        self.assertTrue(any(p.search(key) for p in _TOKEN_SHAPES))
        self.assertTrue(any(p.search(key) for p, _label in SECRET_SHAPES))


if __name__ == "__main__":
    unittest.main()
