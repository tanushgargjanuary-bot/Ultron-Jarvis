"""OS-level subprocess containment for ULTRON (Windows Job Objects + POSIX rlimit).

Provides ``JobSandbox`` and ``run_sandboxed`` so untrusted/generated commands
and child servers cannot outlive the parent, exceed memory/process caps, or
hang indefinitely. Uses ``ctypes`` ``kernel32.dll`` on Windows (zero external
dependencies) and ``resource.setrlimit`` on POSIX.

CHANGED 2026-12-29 — harden the boundary actually enforced (issue #165)
    Three gaps closed: a failed ``AssignProcessToJobObject`` now raises
    (and the child is killed) instead of silently running uncontained; a
    POSIX timeout kills the child's whole process group, not just the
    direct child (grandchildren no longer survive); and ``env=None`` now
    means a scrubbed minimal environment instead of inheriting every
    secret in the parent's environment. Callers that truly need variables
    pass ``env`` explicitly, as ``core/code_checks.py`` already does.
    Still not a filesystem/network namespace — that remaining design
    (disposable worker, no host mounts, no network) is issue #165's
    larger half; the rehearsal path in protected core/self_change.py
    needs its own owner-applied proposal to call run_sandboxed at all.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import os
import platform
import signal
import subprocess
from dataclasses import dataclass
from typing import Any, Sequence

_OS = platform.system()

# Windows Job Object constants
_JOB_OBJECT_EXTENDED_LIMIT_INFO = 9
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JobSandbox:
    """Context manager enclosing child processes in a bounded OS job/limit."""

    def __init__(self, *, memory_mb: int = 1024, max_processes: int = 16) -> None:
        self.memory_mb = max(32, int(memory_mb))
        self.max_processes = max(1, int(max_processes))
        self._handle: Any = None

    def __enter__(self) -> "JobSandbox":
        if _OS == "Windows":
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = k32.CreateJobObjectW(None, None)
            if not handle:
                raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            if self.memory_mb > 0:
                flags |= _JOB_OBJECT_LIMIT_JOB_MEMORY
                info.JobMemoryLimit = self.memory_mb * 1024 * 1024
            info.BasicLimitInformation.LimitFlags = flags
            info.BasicLimitInformation.ActiveProcessLimit = self.max_processes
            ok = k32.SetInformationJobObject(
                handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFO,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                err = ctypes.get_last_error()
                k32.CloseHandle(handle)
                raise OSError(err, "SetInformationJobObject failed")
            self._handle = handle
        return self

    def assign(self, proc: subprocess.Popen[Any]) -> None:
        """Assign an active Popen child to this Windows Job Object."""
        if _OS == "Windows" and self._handle and proc._handle:  # type: ignore[attr-defined]
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.AssignProcessToJobObject(self._handle, int(proc._handle))  # type: ignore[attr-defined]

    def __exit__(self, *_exc: object) -> None:
        if _OS == "Windows" and self._handle:
            k32 = ctypes.WinDLL("kernel32", use_last_error=False)
            k32.CloseHandle(self._handle)
            self._handle = None


# The only parent-environment variables a sandboxed child needs to start an
# interpreter and write to its own temp files (issue #165). Notably absent:
# HOME/USERPROFILE, PYTHONPATH (code injection), and every *_KEY/*_TOKEN/
# *SECRET* the parent may hold. Callers pass an explicit env when they
# deliberately need more, as core/code_checks.py does.
_SCRUBBED_ENV_KEYS = frozenset({
    "PATH", "PATHEXT", "SystemRoot", "WINDIR", "ComSpec", "OS",
    "TEMP", "TMP", "TMPDIR", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE",
    "TZ", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER",
})


def scrubbed_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The minimal environment for a sandboxed child (issue #165)."""
    env = {key: os.environ[key] for key in _SCRUBBED_ENV_KEYS
           if key in os.environ}
    if extra:
        env.update(extra)
    return env


def _kill_tree(proc: subprocess.Popen[Any]) -> None:
    """Kill a timed-out child and, on POSIX, its whole process group."""
    if _OS != "Windows":
        try:
            os.killpg(proc.pid, signal.SIGKILL)   # pgid == pid (start_new_session)
            return
        except (ProcessLookupError, PermissionError, OSError) as error:
            # Already gone, or not ours to signal: fall through to the
            # direct kill below, but leave a trace (issue #165).
            from core import failures
            failures.note("sandbox.killpg", error,
                          detail="falling back to direct kill")
    try:
        proc.kill()
    except OSError as error:
        from core import failures
        failures.note("sandbox.kill", error,
                      detail="child already exited before the kill")


@dataclass(frozen=True)
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def run_sandboxed(
    cmd: Sequence[str],
    *,
    cwd: str | None = None,
    timeout_s: float = 60.0,
    memory_mb: int = 1024,
    max_processes: int = 16,
    env: dict[str, str] | None = None,
) -> SandboxResult:
    """Run *cmd* inside an OS Job Object (Windows) or rlimit-bounded child (POSIX).

    ``env=None`` runs the child with :func:`scrubbed_env` — the parent's
    API keys and tokens are not inherited (issue #165). Pass an explicit
    env only when the child deliberately needs those variables.
    """
    popen_kw: dict[str, Any] = {
        "cwd": cwd,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": scrubbed_env() if env is None else env,
    }
    if _OS == "Windows":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        mem_bytes = max(32, int(memory_mb)) * 1024 * 1024

        def _apply_rlimit() -> None:
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (mem_bytes, mem_bytes))

        popen_kw["preexec_fn"] = _apply_rlimit
        # Own session/process group so a timeout can kill the whole tree,
        # grandchildren included (issue #165).
        popen_kw["start_new_session"] = True

    with JobSandbox(memory_mb=memory_mb, max_processes=max_processes) as job:
        proc = subprocess.Popen(list(cmd), **popen_kw)
        try:
            job.assign(proc)
        except BaseException:
            # Not contained means not run: kill the child, then fail loudly.
            _kill_tree(proc)
            proc.wait()
            raise
        try:
            out, err = proc.communicate(timeout=timeout_s)
            return SandboxResult(proc.returncode, out, err, timed_out=False)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            out, err = proc.communicate()
            return SandboxResult(-1, out, err, timed_out=True)
