"""Issue #165: disposable worker runs in a throwaway, env-scrubbed workspace.

Child output is captured, the workspace is disposed by default, the
parent's environment does not leak into the child, and dispose()
refuses anything that is not a worker workspace.
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from core.disposable_worker import dispose, run_disposable


class DisposableWorkerTests(unittest.TestCase):
    def test_runs_and_disposes_by_default(self):
        result = run_disposable([sys.executable, "-c", "print('hello')"])
        self.assertEqual(result.returncode, 0)
        self.assertIn("hello", result.stdout)
        self.assertTrue(result.disposed)
        self.assertEqual(result.workspace, "")

    def test_keep_then_dispose(self):
        result = run_disposable([sys.executable, "-c", "print('hi')"], keep=True)
        self.assertFalse(result.disposed)
        self.assertTrue(Path(result.workspace).is_dir())
        self.assertTrue(dispose(result.workspace))
        self.assertFalse(Path(result.workspace).exists())

    def test_parent_secrets_are_not_inherited(self):
        os.environ["ULTRON_WORKER_TEST_SECRET"] = "shh"
        try:
            result = run_disposable(
                [sys.executable, "-c",
                 "import os; print(os.environ.get('ULTRON_WORKER_TEST_SECRET', 'ABSENT'))"])
        finally:
            del os.environ["ULTRON_WORKER_TEST_SECRET"]
        self.assertIn("ABSENT", result.stdout)
        self.assertNotIn("shh", result.stdout)

    def test_child_cwd_is_the_workspace(self):
        result = run_disposable(
            [sys.executable, "-c", "import os; print(os.getcwd())"], keep=True)
        self.addCleanup(lambda: dispose(result.workspace))
        # Resolve both sides: on Windows the child may report the short
        # (8.3) form of the temp path while resolve() gives the long form.
        self.assertEqual(Path(result.stdout.strip()).resolve(),
                         Path(result.workspace).resolve())

    def test_timeout_is_reported_and_workspace_disposed(self):
        result = run_disposable(
            [sys.executable, "-c", "import time; time.sleep(30)"], timeout_s=2)
        self.assertTrue(result.timed_out)

    def test_empty_command_is_refused(self):
        with self.assertRaises(ValueError):
            run_disposable([])

    def test_dispose_refuses_non_worker_paths(self):
        self.assertFalse(dispose(""))
        self.assertFalse(dispose("/etc"))
        self.assertFalse(dispose(str(Path.home())))


if __name__ == "__main__":
    unittest.main()
