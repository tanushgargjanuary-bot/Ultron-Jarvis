"""Reliability OS round 44: real sandbox boundary checks.

Existing suites (test_sandbox, test_sandbox_hardening,
test_disposable_worker) already cover scrubbing, timeouts and disposal.
These tests pin only what the Reliability OS adds: sandboxed suite
execution with trustworthy counts, crash cleanup, and the honest
limitation that the sandbox is NOT a filesystem jail.
"""

import sys
import tempfile
import unittest
from pathlib import Path

from core.disposable_worker import run_disposable
from core.sandbox import run_sandboxed
from custom_jarvis.reliability_engine import REPO_ROOT, subprocess_suite


def _diag(message):
    """Emit a GitHub ::error annotation (visible even when logs are not).

    Silent on the happy path; on failure it surfaces child diagnostics
    in check annotations where unittest tracebacks do not reach.
    """
    safe = (message.replace("%", "%25").replace("\r", "%0D")
            .replace("\n", "%0A"))
    print(f"::error::RELDIAG {safe}", flush=True)


class SandboxIntegrationTests(unittest.TestCase):
    def test_sandboxed_suite_reports_real_counts(self):
        result = subprocess_suite(("tests.test_e2e_capture",),
                                  use_sandbox=True)(REPO_ROOT)
        detail = (f"ok={result.ok} executed={result.executed} "
                  f"rc={result.returncode} tail={result.output_tail!r}")
        if not result.ok or not result.executed:
            _diag(f"sandboxed-suite {detail}")
        self.assertTrue(result.ok, detail)
        self.assertIsNotNone(result.executed, detail)
        self.assertGreaterEqual(result.executed, 6, detail)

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
            if result.returncode != 0:
                _diag(f"jail-child rc={result.returncode} "
                      f"stdout={result.stdout!r} "
                      f"stderr={result.stderr[-400:]!r} "
                      f"outside={outside} code={code!r}")
        self.assertEqual(
            result.returncode, 0,
            f"child rc={result.returncode} stdout={result.stdout!r} "
            f"stderr={result.stderr[-400:]!r} outside={outside}")
        self.assertIn("outside-marker", result.stdout)

    def test_crashed_child_workspace_can_still_be_disposed(self):
        """A child that dies instantly leaves a workspace dispose() clears.

        Deliberately no tempdir-wide globbing: Windows CI runs test
        shards in parallel processes, and other shards legitimately
        create ``ultron-worker-*`` directories of their own.
        """
        from core.disposable_worker import dispose

        result = run_disposable(
            [sys.executable, "-c", "import os; os._exit(3)"],
            timeout_s=30, keep=True)
        if result.returncode != 3 or not result.workspace:
            _diag(f"crash-child rc={result.returncode} "
                  f"workspace={result.workspace!r} disposed={result.disposed} "
                  f"stdout={result.stdout!r} "
                  f"stderr={result.stderr[-400:]!r}")
        self.assertEqual(result.returncode, 3,
                         f"stdout={result.stdout!r} "
                         f"stderr={result.stderr[-400:]!r}")
        self.assertFalse(result.disposed)
        self.assertTrue(Path(result.workspace).is_dir(),
                        f"workspace={result.workspace!r}")
        self.assertTrue(dispose(result.workspace),
                        f"dispose refused workspace={result.workspace!r}")
        self.assertFalse(Path(result.workspace).exists(),
                         f"workspace survived: {result.workspace!r}")


if __name__ == "__main__":
    unittest.main()
