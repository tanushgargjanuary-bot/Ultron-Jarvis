"""Issue #165 first slice: the sandbox enforces what it claims.

Proves the three hardenings in core/sandbox.py: a failed Job Object
assignment kills the child and raises instead of running uncontained;
a POSIX timeout kills the whole process group (grandchildren do not
survive); and the default environment is scrubbed (parent secrets are
not inherited unless a caller passes env explicitly). The larger
half of #165 — disposable worker, filesystem/network namespace, and
routing the protected rehearsal path through run_sandboxed — remains
open and is recorded in docs/EPIC_BATCH_ISSUES_165_167_172.md.
"""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core import sandbox

SECRET = "ULTRON_TEST_SECRET_XYZ"


class SandboxHardeningTests(unittest.TestCase):
    def test_default_env_does_not_inherit_parent_secret(self):
        code = f"import os; print(os.environ.get('{SECRET}', 'ABSENT'))"
        with mock.patch.dict(os.environ, {SECRET: "hunter2"}):
            res = sandbox.run_sandboxed([sys.executable, "-c", code],
                                        timeout_s=10.0)
        print(f"::error::DIAG33 env-default rc={res.returncode} out={res.stdout.strip()[:60]!r} err={res.stderr.strip()[-160:]!r}")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "ABSENT")

    def test_explicit_env_is_honoured(self):
        code = f"import os; print(os.environ.get('{SECRET}', 'ABSENT'))"
        res = sandbox.run_sandboxed(
            [sys.executable, "-c", code], timeout_s=10.0,
            env={**sandbox.scrubbed_env(), SECRET: "given"})
        print(f"::error::DIAG33 env-explicit rc={res.returncode} out={res.stdout.strip()[:60]!r} err={res.stderr.strip()[-160:]!r}")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "given")

    def test_scrubbed_env_keeps_only_allowlisted_keys(self):
        with mock.patch.dict(os.environ,
                             {SECRET: "x", "PYTHONPATH": "/tmp/evil",
                              "PATH": "/usr/bin"}):
            env = sandbox.scrubbed_env()
        self.assertNotIn(SECRET, env)
        self.assertNotIn("PYTHONPATH", env)
        self.assertEqual(env.get("PATH"), "/usr/bin")

    def test_failed_assignment_kills_child_and_raises(self):
        def boom(self, proc):
            raise OSError(5, "AssignProcessToJobObject failed")

        print(f"::error::DIAG33 scrubkeys={sorted(sandbox.scrubbed_env())[:14]}")
        with mock.patch.object(sandbox.JobSandbox, "assign", boom):
            with self.assertRaises(OSError):
                sandbox.run_sandboxed(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    timeout_s=10.0)

    @unittest.skipUnless(os.name == "posix", "process-group kill is POSIX")
    def test_timeout_kills_grandchildren(self):
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "grandchild.pid"
            child_code = (
                "import subprocess, sys, time\n"
                "gc = subprocess.Popen([sys.executable, '-c', "
                "'import time; time.sleep(60)'])\n"
                f"open(r'{pid_file}', 'w').write(str(gc.pid))\n"
                "time.sleep(60)\n"
            )
            res = sandbox.run_sandboxed([sys.executable, "-c", child_code],
                                        timeout_s=1.0)
            self.assertTrue(res.timed_out)
            gc_pid = int(pid_file.read_text())
            deadline = time.monotonic() + 3.0
            alive = True
            while time.monotonic() < deadline:
                try:
                    os.kill(gc_pid, 0)
                except ProcessLookupError:
                    alive = False
                    break
                time.sleep(0.1)
            if alive:  # do not leak the grandchild into later tests
                with contextlib.suppress(OSError):
                    os.kill(gc_pid, 9)
            self.assertFalse(alive, f"grandchild {gc_pid} survived the timeout")


if __name__ == "__main__":
    unittest.main()
