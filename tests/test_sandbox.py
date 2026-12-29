"""Tests for core/sandbox.py — Windows Job Objects and POSIX rlimit containment.

The IsolationTests class pins what the sandbox does NOT do today
(measured 2026-12-29, issue #153): no filesystem confinement, no
environment scrubbing, no network policy, and on POSIX no
process-group kill. Each escape test asserts current behaviour and
must be flipped when the #165 isolation work lands.
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.sandbox import JobSandbox, run_sandboxed


class SandboxTests(unittest.TestCase):
    def test_run_sandboxed_executes_and_captures_output(self):
        res = run_sandboxed([sys.executable, "-c", "print('sandbox_ok')"], timeout_s=10.0)
        self.assertEqual(res.returncode, 0)
        self.assertFalse(res.timed_out)
        self.assertIn("sandbox_ok", res.stdout)

    def test_run_sandboxed_terminates_on_timeout(self):
        res = run_sandboxed([sys.executable, "-c", "import time; time.sleep(5)"], timeout_s=0.2)
        self.assertTrue(res.timed_out)
        self.assertNotEqual(res.returncode, 0)

    def test_job_sandbox_context_manager(self):
        with JobSandbox(memory_mb=256, max_processes=4) as job:
            self.assertIsNotNone(job)


class SandboxIsolationTests(unittest.TestCase):
    """Measured escapes (issue #153). These assert TODAY's behaviour:
    run_sandboxed bounds resources; it is not a security boundary."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / "ws"
        self.ws.mkdir()
        (self.root / "secret.txt").write_text("SANDBOX-PROBE-SECRET")

    def tearDown(self):
        self._tmp.cleanup()

    def _child(self, code, **kw):
        kw.setdefault("timeout_s", 10.0)
        return run_sandboxed([sys.executable, "-c", code],
                               cwd=str(self.ws), **kw)

    def test_child_can_read_outside_workspace_today(self):
        res = self._child("print(open('../secret.txt').read())")
        self.assertEqual(res.returncode, 0)
        self.assertIn("SANDBOX-PROBE-SECRET", res.stdout)

    def test_child_can_write_outside_workspace_today(self):
        res = self._child("open('../escape.txt', 'w').write('x'); print('wrote')")
        self.assertEqual(res.returncode, 0)
        self.assertTrue((self.root / "escape.txt").exists())

    def test_child_inherits_environment_today(self):
        with mock.patch.dict(os.environ,
                             {"ULTRON_SANDBOX_PROBE": "marker-123"}):
            res = self._child(
                "import os; print(os.environ.get('ULTRON_SANDBOX_PROBE', 'MISSING'))")
        self.assertIn("marker-123", res.stdout)

    def test_child_can_connect_loopback_today(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            res = self._child(
                "import socket; s = socket.create_connection("
                f"('127.0.0.1', {port}), timeout=3); print('connected')")
        finally:
            srv.close()
        self.assertEqual(res.returncode, 0)
        self.assertIn("connected", res.stdout)

    @unittest.skipUnless(os.name == "posix", "RLIMIT_AS is POSIX-only")
    def test_memory_limit_is_enforced_posix(self):
        res = self._child(
            "x = bytearray(512 * 1024 * 1024); print(len(x))", memory_mb=64)
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse(res.timed_out)

    @unittest.skipUnless(os.name == "posix",
                         "POSIX timeout kills only the direct child today")
    def test_grandchild_outlives_child_timeout_today(self):
        marker = self.root / "grandchild.txt"
        grandchild = (
            "import time; time.sleep(1.0); "
            f"open(r'{marker}', 'w').write('alive')"
        )
        code = (
            "import subprocess, sys, time; "
            f"subprocess.Popen([sys.executable, '-c', {grandchild!r}]); "
            "time.sleep(10)"
        )
        res = run_sandboxed([sys.executable, "-c", code],
                            cwd=str(self.ws), timeout_s=0.5)
        self.assertTrue(res.timed_out)
        time.sleep(1.8)
        self.assertTrue(marker.exists(),
                        "grandchild survived: POSIX path has no group kill")


if __name__ == "__main__":
    unittest.main()
