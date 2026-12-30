"""Issue #170: browser saves carry provenance and verify by reopening.

Artifacts land in the approved workspace under bare filenames
(traversal refused), with a manifest (source URL, capture time,
sha256); verification reopens the file — a tampered artifact or a
missing expected section is not ok, whatever the write returned.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.browser_artifact import read_manifest, save_browser_artifact, verify_browser_artifact

HTML = "<html><head><title>Report</title></head><body><h1>Findings</h1>42</body></html>"


class BrowserArtifactTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name)

    def test_save_writes_artifact_and_manifest(self):
        manifest = save_browser_artifact(
            html=HTML, url="https://example.invalid/r", workspace=self.ws,
            title="Research Report", captured_at=1000.0)
        self.assertTrue(Path(manifest.path).is_file())
        self.assertEqual(manifest.sha256, manifest.sha256.lower())
        self.assertEqual(manifest.source_url, "https://example.invalid/r")
        sidecar = read_manifest(manifest.path)
        self.assertEqual(sidecar["captured_at"], 1000.0)
        self.assertTrue(sidecar["untrusted_source"])

    def test_default_filename_is_a_slug(self):
        manifest = save_browser_artifact(
            html=HTML, url="u", workspace=self.ws, title="My Research!! 2026")
        self.assertEqual(Path(manifest.path).name, "my-research-2026.html")

    def test_verify_ok_with_expected_sections(self):
        manifest = save_browser_artifact(
            html=HTML, url="u", workspace=self.ws, title="T")
        result = verify_browser_artifact(
            manifest.path, expected_sections=("<h1>Findings</h1>",))
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["sha256_match"])

    def test_tampered_artifact_fails_verification(self):
        manifest = save_browser_artifact(
            html=HTML, url="u", workspace=self.ws, title="T")
        Path(manifest.path).write_text(HTML + "tampered", encoding="utf-8")
        result = verify_browser_artifact(manifest.path)
        self.assertFalse(result["ok"])
        self.assertFalse(result["sha256_match"])

    def test_missing_section_fails_verification(self):
        manifest = save_browser_artifact(
            html=HTML, url="u", workspace=self.ws, title="T")
        result = verify_browser_artifact(
            manifest.path, expected_sections=("<h1>Absent</h1>",))
        self.assertFalse(result["ok"])
        self.assertEqual(result["missing_sections"], ["<h1>Absent</h1>"])

    def test_missing_file_is_not_ok(self):
        result = verify_browser_artifact(self.ws / "nope.html")
        self.assertFalse(result["ok"])
        self.assertFalse(result["exists"])

    def test_path_traversal_filename_rejected(self):
        with self.assertRaises(ValueError):
            save_browser_artifact(html=HTML, url="u", workspace=self.ws,
                                  filename="../escape.html")

    def test_missing_workspace_rejected(self):
        with self.assertRaises(ValueError):
            save_browser_artifact(html=HTML, url="u",
                                  workspace=self.ws / "does-not-exist")


if __name__ == "__main__":
    unittest.main()
