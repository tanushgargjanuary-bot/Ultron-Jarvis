"""Reliability OS round 44: real sandbox boundary checks.

Existing suites (test_sandbox, test_sandbox_hardening,
test_disposable_worker) already cover scrubbing, timeouts and disposal.
These tests pin only what the Reliability OS adds: sandboxed suite
execution with trustworthy counts, crash cleanup, and the honest
limitation that the sandbox is NOT a filesystem jail.
"""

import glob
import sys
import tempfile
import unittest
from pathlib import Path

from core.disposable_worker import run_disposable
from core.sandbox import run_sandboxed
from custom_jarvis.reliability_engine import REPO_ROOT, subprocess_suite


class SandboxIntegrationTests(unittest.TestCase):
    def test_sandboxed_suite_reports_real_counts(self):
        result = subprocess_suite(("tests.test_e2e_capture",),
                                  use_sandbox=True)(REPO_ROOT)
        self.assertTrue(result.ok)
        self.assertIsNotNone(result.executed)
        self.assertGreaterEqual(result.executed, 6)

    def test_sandbox_is_not_a_filesystem_jail_documented_limitation(self):
        """Pins the truth: absolute-path reads outside cwd succeed.

        The sandbox enforces env scrubbing, memory/process limits and
        timeout kills. It does not jail the filesystem or the network;
        documentation must never claim otherwise.
        """
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside.txt"
            outside.write_text("outside-marker", encoding="utf-8")
            code = f"print(open(r'{outside}').read())"
            result = run_sandboxed([sys.executable, "-c", code],
                                   cwd=tmp, timeout_s=30)
        self.assertEqual(result.returncode, 0)
        self.assertIn("outside-marker", result.stdout)

    def test_crashed_child_workspace_is_still_disposed(self):
        before = set(glob.glob(str(Path(tempfile.gettempdir())
                                   / "ultron-worker-*")))
        result = run_disposable(
            [sys.executable, "-c", "import os; os._exit(3)"],
            timeout_s=30)
        after = set(glob.glob(str(Path(tempfile.gettempdir())
                                  / "ultron-worker-*")))
        self.assertEqual(result.returncode, 3)
        self.assertTrue(result.disposed)
        self.assertEqual(result.workspace, "")
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
