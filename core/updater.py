"""core/updater.py — check GitHub for a newer ULTRON, fetch it, stage it beside this install.

WHY THIS EXISTS
    ULTRON is run from a downloaded folder, so "update" used to mean: download the
    ZIP again, extract it somewhere new, remember to copy config/api_keys.json
    across by hand, and only then find out the keys were still missing. Every step
    was a chance to lose the keys that make the app work at all. This module does
    the mechanical parts itself and says what it did in the log:

    1. Ask GitHub what `main` is now (one small JSON call).
    2. If it is newer than the build recorded in this folder's
       config/update_state.json, download the ZIP of `main`.
    3. Extract it to a NEW sibling folder (Ultron-Jarvis-<stamp>) — never over
       the running copy, whose files the OS has locked anyway.
    4. Copy this install's config/ (keys and settings) into the new folder and
       record the new build's SHA there, so the next check can tell.

    The caller (the window) then offers to restart into the new copy. Nothing
    here touches the network at import time, raises, or writes outside the
    install's parent folder. The fetchers are injectable so the tests run offline.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import time
import urllib.request
import zipfile
from pathlib import Path

from core.github import API as _GITHUB_API  # the project's one api.github.com literal

REPO = "tanushgargjanuary-bot/Ultron-Jarvis"
API_LATEST = f"{_GITHUB_API}/repos/{REPO}/commits/main"
# The zipball endpoint rather than the web /archive/ URL: same host as
# API_LATEST, redirects to the archive. One source for the host — a second
# "https://github.com" literal here would grow address-in-constant past its
# ceiling (tests/test_suite_assistant.py, TheCeilings; measured, not guessed).
ZIP_URL = f"{_GITHUB_API}/repos/{REPO}/zipball/main"

STATE_NAME = "update_state.json"
CHECK_INTERVAL = 6 * 3600  # seconds between quiet launch-time checks

_SHA = re.compile(r"[0-9a-f]{40}")
_UA = {"User-Agent": "UltronJarvis-Updater",
       "Accept": "application/vnd.github+json"}


# ── remote ───────────────────────────────────────────────────────────────────

def _fetch_json(url: str):
    req = urllib.request.Request(url, headers=_UA)  # noqa: S310
    with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


def _fetch_zip() -> bytes:
    req = urllib.request.Request(ZIP_URL, headers=_UA)  # noqa: S310
    with urllib.request.urlopen(req, timeout=180) as resp:  # noqa: S310
        return resp.read()


def latest_remote(fetch_json=None) -> dict | None:
    """{"sha": ..., "date": "YYYY-MM-DD"} for `main` on GitHub, or None if unreachable."""
    try:
        data = (fetch_json or _fetch_json)(API_LATEST)
        sha = str((data or {}).get("sha") or "")
        if not _SHA.fullmatch(sha):
            return None
        date = (((data.get("commit") or {}).get("committer") or {}).get("date") or "")[:10]
        return {"sha": sha, "date": date}
    except Exception:  # noqa: BLE001 — unreachable GitHub is a normal outcome
        return None


# ── local state (config/update_state.json, beside the keys it protects) ─────

def state_path(install_dir) -> Path:
    return Path(install_dir) / "config" / STATE_NAME


def read_state(install_dir) -> dict:
    try:
        data = json.loads(state_path(install_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — state is a hint, never fatal
        return {}


def write_state(install_dir, **fields) -> bool:
    """Merge `fields` into the state file. Failures are silent — state is a hint, not data."""
    try:
        path = state_path(install_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        state = read_state(install_dir)
        state.update(fields)
        # with_name, not with_suffix(".json.tmp"): multi-dot suffixes are
        # not portable across Python versions (3.12 tightened validation).
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(path)
        return True
    except Exception:  # noqa: BLE001 — state is a hint; failures are silent
        return False


def should_check(install_dir, now=None, interval: float = CHECK_INTERVAL) -> bool:
    """True when the last successful-or-failed check is older than `interval` (or never ran)."""
    now = time.time() if now is None else float(now)
    try:
        return now - float(read_state(install_dir).get("checked_at")) >= interval
    except Exception:  # noqa: BLE001 — when in doubt, check
        return True


# ── staging ──────────────────────────────────────────────────────────────────

def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    """Extract every member, refusing any path that would escape `dest` (zip-slip)."""
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    for member in zf.infolist():
        target = (dest / member.filename).resolve()
        if target != dest and dest not in target.parents:
            raise ValueError(f"unsafe path in archive: {member.filename}")
        zf.extract(member, dest)


def carry_config(src_install, dst_install) -> bool:
    """Copy this install's config/ tree (keys/settings) into the new folder. True if copied."""
    src = Path(src_install) / "config"
    if not src.is_dir():
        return False
    shutil.copytree(src, Path(dst_install) / "config", dirs_exist_ok=True)
    return True


_STAGED_RE = re.compile(r"^Ultron-Jarvis-\d{8}-\d{6}(-\d+)?$")


def prune_staged(install_dir, keep, log=None):
    """Remove older staged siblings, keeping the newest staged copy.

    The steady state beside an install is two folders: the copy you are
    running and the newest staged update (rollback is the running copy).
    Only dated staged siblings (``Ultron-Jarvis-<stamp>``) are candidates:
    a folder you unzipped yourself is never touched, and neither is this
    install even when it is itself a staged copy a previous update made.
    Best-effort — a folder that cannot be removed (in use, permissions)
    is logged and left for the owner, never raised. Returns removed paths.
    """
    log = log or (lambda _msg: None)
    install_dir = Path(install_dir).resolve()
    keep = Path(keep).resolve()
    removed = []
    if not install_dir.parent.is_dir():
        return removed
    for sibling in sorted(install_dir.parent.iterdir()):
        if not _STAGED_RE.match(sibling.name) or sibling.is_symlink() \
                or not sibling.is_dir():
            continue
        if sibling.resolve() in (install_dir, keep):
            continue
        try:
            shutil.rmtree(sibling)
        except OSError as exc:
            log(f"SYS: Older staged copy {sibling.name} could not be removed "
                f"({exc}) — delete it by hand if you do not need it.")
            continue
        removed.append(sibling)
        log(f"SYS: Removed older staged copy {sibling.name} "
            "(kept the newest staged update beside this install).")
    return removed


def _final_dir(parent: Path, stamp: str) -> Path:
    candidate = parent / f"Ultron-Jarvis-{stamp}"
    n = 2
    while candidate.exists():
        candidate = parent / f"Ultron-Jarvis-{stamp}-{n}"
        n += 1
    return candidate


def stage_update(install_dir, zip_bytes: bytes, remote_sha: str, *,
                 now=None, stamp: str | None = None, log=None) -> Path:
    """Extract `zip_bytes` to a fresh sibling folder and carry config over. Returns its path."""
    log = log or (lambda _msg: None)
    now = time.time() if now is None else float(now)
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    parent = Path(install_dir).resolve().parent
    final = _final_dir(parent, stamp)
    staging = parent / f".ultron-staging-{stamp}"
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            _safe_extract(zf, staging)
        children = [p for p in staging.iterdir() if p.is_dir()]
        inner = children[0] if len(children) == 1 and len(list(staging.iterdir())) == 1 else staging
        if not ((inner / "main.py").exists() or (inner / "run.ps1").exists()):
            raise ValueError("the downloaded archive has no ULTRON entry point (main.py/run.ps1)")
        shutil.move(str(inner), str(final))
        shutil.rmtree(staging, ignore_errors=True)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if carry_config(install_dir, final):
        log("SYS: Carried your config (keys/settings) into the new copy.")
    write_state(final, sha=remote_sha, checked_at=now)
    return final


# ── the one entry point the window calls ─────────────────────────────────────

def prepare(install_dir, *, download: bool = True, log=None,
            fetch_json=None, fetch_zip=None, now=None, stamp: str | None = None) -> dict:
    """Check GitHub; optionally download+stage a newer build beside this install.

    Returns one of:
      {"status": "current", ...}   this folder already is the latest build
      {"status": "newer",   ...}   GitHub is newer (check_only, or unknown build here)
      {"status": "staged",  ...}   a finished copy for this build already waits beside us
      {"status": "ready",   ...}   just downloaded and staged ("path" says where)
      {"status": "failed",  ...}   could not check/download ("detail" says why)
    with "sha"/"date" describing the remote build. Never raises.
    """
    log = log or (lambda _msg: None)
    install_dir = Path(install_dir)
    now = time.time() if now is None else float(now)
    remote = latest_remote(fetch_json=fetch_json)
    if remote is None:
        # Record the attempt so a launch-time check stays quiet for a while
        # on a machine with no network, instead of failing loudly every start.
        write_state(install_dir, checked_at=now)
        return {"status": "failed", "path": None, "sha": None, "date": "",
                "detail": "could not reach GitHub to check for updates"}
    sha, date = remote["sha"], remote["date"]
    state = read_state(install_dir)
    write_state(install_dir, checked_at=now, latest_seen_sha=sha)

    staged_path = str(state.get("staged_path") or "")
    if state.get("staged_sha") == sha and staged_path and Path(staged_path).is_dir():
        if download:
            prune_staged(install_dir, staged_path, log=log)
        return {"status": "staged", "path": staged_path, "sha": sha, "date": date, "detail": ""}
    if state.get("sha") == sha:
        return {"status": "current", "path": None, "sha": sha, "date": date, "detail": ""}
    if not download:
        return {"status": "newer", "path": None, "sha": sha, "date": date, "detail": ""}

    log("SYS: Downloading the latest ULTRON from GitHub…")
    try:
        blob = (fetch_zip or _fetch_zip)()
        path = stage_update(install_dir, blob, sha, now=now, stamp=stamp, log=log)
    except Exception as exc:  # noqa: BLE001 — reported as a failed result, never raised
        return {"status": "failed", "path": None, "sha": sha, "date": date,
                "detail": f"download failed — {exc}"[:200]}
    write_state(install_dir, staged_sha=sha, staged_path=str(path))
    prune_staged(install_dir, path, log=log)
    log(f"SYS: Update staged at {path}")
    return {"status": "ready", "path": str(path), "sha": sha, "date": date, "detail": ""}
