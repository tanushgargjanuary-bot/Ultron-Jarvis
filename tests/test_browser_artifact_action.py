"""#170: _BrowserSession.save_artifact saves, manifests and re-verifies."""

import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# actions.browser_control raises ImportError at import when playwright is
# absent (CI's lean suite set excludes it) — skip rather than fail to load,
# the same optional-import discipline test_tool_contract uses.
_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None
if _PLAYWRIGHT:
    from actions.browser_control import _BrowserSession
    from core.browser_artifact import read_manifest

HTML = ("<html><head><title>Quarterly Notes</title></head>"
        "<body><h1>Revenue grew</h1><p>Details here.</p></body></html>")


class FakePage:
    url = "https://example.test/notes"

    def is_closed(self):
        return False

    async def content(self):
        return HTML

    async def title(self):
        return "Quarterly Notes"


def _session():
    session = object.__new__(_BrowserSession)
    session._page = FakePage()
    session._context = None

    async def _launch():
        return None

    session._launch = _launch
    return session


@unittest.skipUnless(_PLAYWRIGHT, "playwright is not installed")
class SaveArtifactTests(unittest.TestCase):

    def test_save_writes_artifact_manifest_and_verifies(self):
        session = _session()
        with tempfile.TemporaryDirectory() as tmp:
            reply = asyncio.run(session.save_artifact(
                tmp, expected_sections=("Revenue grew",)))
            self.assertIn("verified on reopen", reply)
            artifact = Path(tmp) / "quarterly-notes.html"
            self.assertTrue(artifact.is_file())
            manifest = read_manifest(artifact)
            self.assertIsNotNone(manifest)
            self.assertEqual(manifest["source_url"],
                             "https://example.test/notes")

    def test_missing_expected_section_reports_unverified(self):
        session = _session()
        with tempfile.TemporaryDirectory() as tmp:
            reply = asyncio.run(session.save_artifact(
                tmp, expected_sections=("No such heading",)))
            self.assertIn("verification failed", reply)
            self.assertIn("No such heading", reply)

    def test_missing_workspace_is_refused_not_invented(self):
        session = _session()
        reply = asyncio.run(session.save_artifact("/no/such/dir-xyz"))
        self.assertIn("Artifact not saved", reply)


if __name__ == "__main__":
    unittest.main()
