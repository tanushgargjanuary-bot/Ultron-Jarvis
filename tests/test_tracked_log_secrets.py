"""Issue #158: tracked logs carry no credential-shaped content.

log.txt is an intentional, tracked build record (AGENTS.md contract) and
stays tracked; the runtime logs/ folder is git-ignored. What must never
happen is a real secret landing in either. The tracked files are checked
with the crash reporter's own redactor patterns: if redact(text) would
change a tracked file, something in it looked like a credential. The
redactor itself is proven here against synthetic dummy secrets only —
never a real credential.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from core import crash

ROOT = Path(__file__).resolve().parents[1]

TRACKED_LOGS = (
    "log.txt",
    "CHANGELOG.md",
    "docs/engineering/SESSION_LOG.md",
)

# Synthetic shapes only: each marker must vanish under redaction.
DUMMY_SECRETS = [
    "key=AIzaSyDUMMYDUMMYDUMMYDUMMY1",
    "AQ.Ab8RIDUMMYDUMMYDUMMYDUMMYDUMMYDUMMY1",
    "ghp_DUMMYDUMMYDUMMYDUMMY",
    "github_pat_DUMMYDUMMYDUMMY",
    "sk-DUMMYDUMMYDUMMYDUMMY",
    "Authorization: Bearer DUMMYTOKENVALUE123",
    '{"api_key": "DUMMYSECRETVALUE1"}',
    "password=DUMMYHUNTER22",
    "x-goog-api-key: AIzaSyDUMMYDUMMYDUMMYDUMMY1",
]
DUMMY_MARKERS = [
    "DUMMYDUMMYDUMMYDUMMY1", "DUMMYDUMMY", "DUMMYTOKENVALUE123",
    "DUMMYSECRETVALUE1", "DUMMYHUNTER22",
]


class TrackedLogScanTests(unittest.TestCase):
    def test_tracked_logs_have_no_secret_shapes(self):
        for rel in TRACKED_LOGS:
            with self.subTest(file=rel):
                text = (ROOT / rel).read_text(
                    encoding="utf-8", errors="ignore")
                self.assertEqual(
                    crash.redact(text), text,
                    f"{rel} changed under credential redaction — a "
                    "secret-shaped string is present; inspect the line "
                    "without reproducing it")

    def test_runtime_logs_folder_is_gitignored(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("logs/", gitignore)


class CrashRedactorTests(unittest.TestCase):
    def test_dummy_secret_shapes_are_removed(self):
        for dummy in DUMMY_SECRETS:
            with self.subTest(shape=dummy[:18]):
                cleaned = crash.redact(dummy)
                self.assertIn("<removed>", cleaned)
                for marker in DUMMY_MARKERS:
                    self.assertNotIn(marker, cleaned)


if __name__ == "__main__":
    unittest.main()
