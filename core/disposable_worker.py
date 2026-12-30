"""Disposable worker: run a command in a throwaway workspace (#165).

The sandbox hardening in core/sandbox.py (scrubbed environment,
process-group kill on timeout) is the boundary; this module is the
lifetime around it: a fresh temporary workspace per run, created,
used as the child's cwd, and removed afterwards unless the caller
explicitly keeps it for inspection. Nothing the child writes survives
the run by accident, and the parent's environment (API keys included)
is never inherited — run_sandboxed's env=None default is the scrubbed
allowlist.

Routing protected rehearsal (core/self_change.rehearse) through this
worker is proposed for owner application in
docs/engineering/POLICY_PATCH_PROPOSAL.md (hunk 7); this module is
the unprotected core that proposal consumes.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from core.sandbox import run_sandboxed

MAX_OUTPUT_CHARS = 200_000


@dataclass(frozen=True)
class DisposableResult:
    """Outcome of one disposable run; workspace is "" once disposed."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    workspace: str = ""      # kept workspace path, "" when disposed
    disposed: bool = True


def _bounded(text: str) -> str:
    text = text or ""
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + "\n[truncated]"


def run_disposable(argv, *, timeout_s: float = 60.0, keep: bool = False) -> DisposableResult:
    """Run *argv* in a fresh temporary workspace; dispose it unless kept.

    The child runs with a scrubbed environment (core.sandbox) and its
    cwd is the workspace, so relative-path work stays inside it. With
    keep=True the workspace path is returned in the result and the
    caller owns its disposal via dispose().
    """
    if not argv:
        raise ValueError("disposable worker needs a command")
    workspace = Path(tempfile.mkdtemp(prefix="ultron-worker-"))
    try:
        result = run_sandboxed(list(argv), cwd=str(workspace),
                               timeout_s=timeout_s)
        return DisposableResult(
            returncode=result.returncode,
            stdout=_bounded(result.stdout),
            stderr=_bounded(result.stderr),
            timed_out=result.timed_out,
            workspace=str(workspace) if keep else "",
            disposed=not keep,
        )
    finally:
        if not keep:
            shutil.rmtree(workspace, ignore_errors=True)


def dispose(workspace: str) -> bool:
    """Remove a kept worker workspace. Refuses anything outside temp dirs.

    The guard is deliberately narrow: only directories directly under
    the system temp root with the worker prefix can be disposed here,
    so a wrong path can never delete the owner's files.
    """
    if not workspace:
        return False
    target = Path(workspace).resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()
    if target.parent != temp_root or not target.name.startswith("ultron-worker-"):
        return False
    if not target.is_dir():
        return False
    shutil.rmtree(target, ignore_errors=True)
    return not target.exists()
