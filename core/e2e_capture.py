"""Capture side of #174: record E2E evidence, stamped at the exact SHA.

evaluate_proof (core.e2e_proof) JUDGES evidence; this module RECORDS
it. record_result stamps each record with the platform this process
is actually running on, the Python version, and the commit SHA (git
HEAD here, or an explicit override from CI's environment), then
persists it to a JSON store atomically. A record can never claim a
platform or commit it did not observe: platform comes from
sys.platform, and an empty SHA is stored as empty — judged
wrong-commit, never silently upgraded.
"""

from __future__ import annotations

import json
import os
import platform as _platform
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from core import failures
from core.e2e_proof import FAILED, PASSED, EvidenceRecord, evaluate_proof

DEFAULT_STORE = Path.home() / ".jarvis" / "e2e_evidence.json"

_PLATFORM_MAP = {"win32": "windows", "linux": "linux", "darwin": "macos"}


def current_platform() -> str:
    """The platform label THIS process runs on."""
    return _PLATFORM_MAP.get(sys.platform, sys.platform or "unknown")


def current_sha(repo_root=None) -> str:
    """HEAD SHA of the checkout, or "" when it cannot be read.

    CI sets GITHUB_SHA; that wins over a local git probe because the
    CI checkout is the build being claimed. "" is honest: a record
    with no SHA can never be judged proven.
    """
    env_sha = os.environ.get("GITHUB_SHA", "").strip()
    if env_sha:
        return env_sha
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(repo_root or Path.cwd()),
            capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    sha = out.stdout.strip() if out.returncode == 0 else ""
    return sha if len(sha) >= 7 else ""


def load_evidence(store_path=DEFAULT_STORE) -> list[EvidenceRecord]:
    """All records in the store; [] when absent/corrupt. Never raises."""
    try:
        data = json.loads(Path(store_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    records = []
    for row in data:
        if not isinstance(row, dict):
            continue
        fields = {k: row.get(k, v) for k, v in _RECORD_DEFAULTS.items()}
        fields["evidence_refs"] = tuple(
            str(r) for r in (fields["evidence_refs"] or ()))
        records.append(EvidenceRecord(**fields))
    return records


_RECORD_DEFAULTS = {
    "workflow": "", "platform": "", "status": FAILED, "commit_sha": "",
    "os_name": "", "python_version": "", "provider": "",
    "evidence_refs": (), "recorded_at": 0.0,
}


def _atomic_write_json(path: Path, payload) -> bool:
    temp = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex[:8]}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=path.parent,
                prefix=f".{path.name}.", suffix=".tmp", delete=False) as fh:
            json.dump(payload, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
            temp = Path(fh.name)
        temp.replace(path)
        return True
    except (OSError, TypeError, ValueError):
        return False
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError as exc:
            failures.note("e2e_capture.cleanup", exc)


def record_result(workflow: str, status: str, *,
                  store_path=DEFAULT_STORE, commit_sha: str | None = None,
                  provider: str = "", evidence_refs=(),
                  now: float | None = None,
                  repo_root=None) -> EvidenceRecord:
    """Stamp and persist one workflow result on THIS platform/SHA.

    The record is returned even if persisting fails (saved=False is
    visible to the caller through the store reload check in tests);
    platform and SHA are always observed, never passed in by hand —
    `commit_sha` only overrides WHICH checkout is being stamped when
    CI already knows it.
    """
    record = EvidenceRecord(
        workflow=str(workflow),
        platform=current_platform(),
        status=PASSED if status == PASSED else FAILED,
        commit_sha=(current_sha(repo_root) if commit_sha is None
                    else str(commit_sha)),
        os_name=_platform.platform(),
        python_version=_platform.python_version(),
        provider=str(provider or ""),
        evidence_refs=tuple(str(r) for r in (evidence_refs or ())),
        recorded_at=time.time() if now is None else float(now),
    )
    records = load_evidence(store_path)
    records.append(record)
    rows = [dict(asdict(r), evidence_refs=list(r.evidence_refs))
            for r in records]
    _atomic_write_json(Path(store_path), rows)
    return record


def evaluate_store(store_path=DEFAULT_STORE, *, commit_sha=None,
                   platforms=("windows", "linux"), freshness_s=0.0,
                   now=None, repo_root=None):
    """Judge the store for one exact commit on the claimed platforms."""
    sha = current_sha(repo_root) if commit_sha is None else str(commit_sha)
    return evaluate_proof(load_evidence(store_path), commit_sha=sha,
                          platforms=platforms, freshness_s=freshness_s,
                          now=now)
