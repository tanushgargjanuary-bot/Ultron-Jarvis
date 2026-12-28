"""Local setup for the Ultron launcher — everything lands inside .venv.

run.bat and run.ps1 call this before the app starts, so that "double-click and it
works" is true on a machine that has never seen this project. Three jobs:

  1. Install requirements.txt. One optional package must never be able to stop
     the app: if the whole-file install fails, every requirement is retried on
     its own and whatever is still missing is reported by name, with the feature
     it belongs to, instead of as a pip exit code in a closed window.
  2. Prove the app can start. The third-party modules main.py imports at module
     level are imported here, in a subprocess, so a broken install fails in this
     window with one readable sentence rather than a traceback inside the HUD.
  3. Fetch the Playwright browsers. Skiddable on purpose: set ULTRON_SKIP_BROWSERS=1
     to start the app now and download the browser engines later.

Installing is preceded by a prefetch phase (skippable with ULTRON_PREFETCH=0):
pip's resolution report names exactly which files the install will need, and
they are downloaded a few at a time — by the experimental Blood helper in
native/prefetch/ when its binary is present, else by a thread pool here —
then SHA-256-verified against pip's own hashes, then installed from disk.
Any failure anywhere falls back to the plain one-shot install; prefetch
can only ever save time.

Before any of that, on every launch, it asks `core/boot_guard.py` about the last change Ultron made
to its own code: one that was started and never stayed up is put back, so a bad self-change costs
one failed start and not a program that cannot open. See `check_the_last_self_change`.

The outcome is cached in .venv/.ultron-ready, keyed by a hash of requirements.txt,
the Python version and this file's own version, so every later launch skips
straight to the app. Nothing is installed outside .venv.

A fresh folder — a ZIP extract, an updater-staged sibling — has no .venv, and
reinstalling into it is the multi-minute path. Before installing, bootstrap
looks for a sibling install on this machine whose marker matches this folder's
requirements hash exactly; if one is found, .venv is linked to it (junction on
Windows, symlink elsewhere) instead of rebuilt. The marker is the proof: it is
only written after a full install plus the app-start check passed. Any failure
in the linking falls through to the normal install, unchanged.

setup.py still exists and still does the same install for someone who wants to run
it by hand; this file is the version that also logs, recovers per package and
checks the result. Keep the two policies in step: a package added to
requirements.txt is added once, not twice.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Bumped when this file's own logic changes, so an existing install re-runs it.
_VERSION = b"ultron-bootstrap-v3"

LOG_PATH = ROOT / "setup-log.txt"
MARKER_NAME = ".ultron-ready"

MIN_PY = (3, 11)
MAX_PY = (3, 13)

# The GUI toolkit is not a top-level import of main.py (ui.py owns it) and the
# HUD cannot start without it, so it is named here rather than derived.
_EXTRA_CRITICAL = ("PyQt6.QtWidgets",)

_SKIP_BROWSERS = "ULTRON_SKIP_BROWSERS"

# Prefetch phase: set ULTRON_PREFETCH=0 to install the plain way;
# ULTRON_PREFETCH_JOBS (1..8) tunes how many files download at once.
_PREFETCH_OFF_ENV = "ULTRON_PREFETCH"
_PREFETCH_JOBS_ENV = "ULTRON_PREFETCH_JOBS"
_PREFETCH_BIN_DIR = Path("native") / "prefetch" / "bin"


def configure_console() -> None:
    """Never die on a console that cannot encode the message.

    A legacy Windows code page turns the wrong character into UnicodeEncodeError
    in the middle of an install, which reads as "setup is broken" when nothing is.
    """
    for stream in ("stdout", "stderr"):
        handle = getattr(sys, stream, None)
        try:
            if handle is not None and hasattr(handle, "reconfigure"):
                handle.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001, S110 - pythonw, pipes, anything exotic
            pass  # never fatal: a console that cannot be fixed is still a console


# ── requirements.txt ─────────────────────────────────────────────────────────


def requirement_specs(path: Path) -> list[str]:
    """One installable spec per line, comments and blank lines stripped.

    Environment markers are kept: `comtypes; sys_platform == "win32"` is pip's,
    and it is what makes one requirements file serve every OS.
    """
    specs = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            specs.append(line)
    return specs


def distribution_name(spec: str) -> str:
    """`PyQt6>=6.6,<6.12` -> `PyQt6`. Used only when naming a failure."""
    return re.split(r"[<>=!~\[;\s]", spec, maxsplit=1)[0].strip()


# ── running things ───────────────────────────────────────────────────────────


def run_logged(args: list[str], log_path: Path, *, echo: bool = True) -> int:
    """Run a command, stream its output, and keep it in setup-log.txt.

    Streamed rather than captured so a ten-minute download looks like a
    ten-minute download and not like a hang.
    """
    with log_path.open("a", encoding="utf-8", errors="replace") as log:
        log.write("\n$ " + " ".join(args) + "\n")
        log.flush()
        try:
            process = subprocess.Popen(
                args,
                cwd=ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            message = f"could not run {args[0]}: {exc}"
            print(message)
            log.write(message + "\n")
            return 1
        assert process.stdout is not None
        for line in process.stdout:
            log.write(line)
            if echo:
                print(line, end="", flush=True)
        return process.wait()


def _pip(*args: str) -> list[str]:
    return [
        sys.executable,
        "-m",
        "pip",
        "install",
        "--disable-pip-version-check",
        "--no-input",
        *args,
    ]


def _prefetch_jobs() -> int:
    """Parallel downloads at once. ULTRON_PREFETCH_JOBS overrides (1..8)."""
    try:
        jobs = int(os.environ.get(_PREFETCH_JOBS_ENV, ""))
    except (TypeError, ValueError):
        jobs = 4
    return max(1, min(8, jobs))


def prefetch_items_from_report(report: dict) -> list[tuple[str, str, str]] | None:
    """(filename, url, sha256) per distribution pip resolved to install.

    None when the report lacks anything the prefetch needs — the caller
    then skips prefetch and installs the ordinary way.
    """
    items = []
    for entry in report.get("install", []):
        info = entry.get("download_info") or {}
        url = info.get("url") or ""
        hashes = (info.get("archive_info") or {}).get("hashes") or {}
        sha256 = hashes.get("sha256") or ""
        filename = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).name if url else ""
        if not url or not sha256 or not filename:
            return None
        items.append((filename, url, sha256))
    return items or None


def resolve_prefetch_items(log_path: Path) -> list[tuple[str, str, str]] | None:
    """Ask pip what it would install (dry-run report) without installing."""
    if os.environ.get(_PREFETCH_OFF_ENV, "").strip() == "0":
        return None
    requirements = ROOT / "requirements.txt"
    if not requirements.is_file():
        return None
    with tempfile.NamedTemporaryFile("w", suffix="-report.json", delete=False) as handle:
        report_path = Path(handle.name)
    try:
        args = [
            sys.executable, "-m", "pip", "install", "--dry-run",
            "--report", str(report_path), "--disable-pip-version-check",
            "--no-input", "-r", str(requirements),
        ]
        if run_logged(args, log_path, echo=False) != 0:
            return None
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return prefetch_items_from_report(report)
    finally:
        report_path.unlink(missing_ok=True)


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _prefetch_file_ok(item: tuple[str, str, str], wheels_dir: Path) -> bool:
    filename, _url, sha256 = item
    target = wheels_dir / filename
    try:
        return target.is_file() and _sha256_of(target) == sha256
    except OSError:
        return False


def _download_one(item: tuple[str, str, str], wheels_dir: Path) -> bool:
    """Fetch one prefetched file (streamed, hash-checked). Never raises."""
    filename, url, sha256 = item
    if _prefetch_file_ok(item, wheels_dir):
        return True
    target = wheels_dir / filename
    part = wheels_dir / (filename + ".part")
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "ultron-bootstrap"})
        with urllib.request.urlopen(request, timeout=120) as response, part.open("wb") as out:
            shutil.copyfileobj(response, out, length=1024 * 1024)
        if _sha256_of(part) != sha256:
            part.unlink(missing_ok=True)
            return False
        part.replace(target)
        return True
    except Exception:  # noqa: BLE001 - any fetch failure just falls back to pip
        part.unlink(missing_ok=True)
        return False


def download_prefetch(items: list[tuple[str, str, str]], wheels_dir: Path) -> bool:
    """Download (or repair) every item with a small thread pool.

    Files already present with the right hash are kept, which is what makes
    this usable as the gap-filler behind the Blood helper too.
    """
    jobs = _prefetch_jobs()
    missing = [item for item in items if not _prefetch_file_ok(item, wheels_dir)]
    if not missing:
        return True
    print(f"Downloading {len(missing)} package file(s), {jobs} at a time "
          f"({len(items) - len(missing)}/{len(items)} already on disk) …", flush=True)
    failed = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(_download_one, item, wheels_dir): item for item in missing}
        for future in concurrent.futures.as_completed(futures):
            if not future.result():
                failed.append(futures[future][0])
                print(f"  prefetch failed: {futures[future][0]}", flush=True)
    return not failed and all(_prefetch_file_ok(item, wheels_dir) for item in items)


def _blood_prefetch_binary() -> Path | None:
    """The experimental Blood downloader for this platform, when shipped."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows" and machine in ("amd64", "x86_64"):
        name = "prefetch-windows-x86_64.exe"
    elif system == "linux" and machine in ("amd64", "x86_64"):
        name = "prefetch-linux-x86_64"
    else:
        return None
    candidate = ROOT / _PREFETCH_BIN_DIR / name
    return candidate if candidate.is_file() else None


def prefetch_wheels(items: list[tuple[str, str, str]], wheels_dir: Path, log_path: Path) -> bool:
    """Get every resolved file onto disk, verified. Blood first, Python fills gaps."""
    binary = _blood_prefetch_binary()
    if binary is not None:
        manifest = wheels_dir / "prefetch-manifest.tsv"
        manifest.write_text(
            "".join(f"{name}\t{url}\t{sha}\n" for name, url, sha in items),
            encoding="utf-8",
        )
        print(f"Downloading {len(items)} package file(s) with the Blood prefetch "
              f"helper ({_prefetch_jobs()} at a time) …", flush=True)
        rc = run_logged([str(binary), str(manifest), str(wheels_dir), str(_prefetch_jobs())], log_path)
        if rc == 0 and all(_prefetch_file_ok(item, wheels_dir) for item in items):
            return True
        print("The Blood prefetch helper did not finish the job; "
              "downloading what is missing the Python way.", flush=True)
    return download_prefetch(items, wheels_dir)


def install_requirements(log_path: Path) -> list[str]:
    """Install every requirement. Returns the specs that would not install.

    The one-shot attempt comes first because the resolver is faster and better
    at shared dependencies. The per-spec pass only exists for the case where one
    package fails and takes the other forty with it.
    """
    requirements = ROOT / "requirements.txt"
    if not requirements.is_file():
        print("requirements.txt is missing — the folder was not extracted completely.")
        return ["requirements.txt"]

    print("\n== Installing Python packages (this is the slow part, once only) ==", flush=True)
    items = resolve_prefetch_items(log_path)
    if items:
        with tempfile.TemporaryDirectory(prefix="ultron-wheels-") as tmp:
            wheels_dir = Path(tmp)
            if prefetch_wheels(items, wheels_dir, log_path):
                print("Installing from the prefetched files …", flush=True)
                if run_logged(_pip("--find-links", str(wheels_dir), "-r", str(requirements)), log_path) == 0:
                    return []
                print("Installing from prefetched files failed; "
                      "retrying the normal way.", flush=True)
            else:
                print("Prefetch incomplete; installing the normal way "
                      "(whatever arrived is already in pip's cache).", flush=True)
    if run_logged(_pip("-r", str(requirements)), log_path) == 0:
        return []

    print("\nThe whole-file install failed. Retrying one package at a time so a"
          "\nsingle failure does not take the other packages down with it.\n", flush=True)
    failed = []
    for spec in requirement_specs(requirements):
        if run_logged(_pip(spec), log_path, echo=False) != 0:
            failed.append(spec)
            print(f"  skipped: {spec}", flush=True)
    if failed:
        print(f"\n{len(failed)} package(s) did not install:", flush=True)
        for spec in failed:
            print(f"  - {spec}", flush=True)
        print("The parts of the app that need them stay switched off; the rest runs."
              "\nFull pip output is in setup-log.txt.", flush=True)
    return failed


def critical_imports() -> list[str]:
    """Third-party modules main.py imports at module level, plus the GUI toolkit.

    Read out of main.py instead of listed here, so adding a top-level import to
    the entry point cannot quietly leave this check behind. Local packages
    (core, actions, memory, ui) are excluded by looking for them on disk.
    """
    import ast

    source = (ROOT / "main.py").read_text(encoding="utf-8", errors="replace")
    found: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)

    third_party = []
    for name in sorted(found):
        top = name.split(".")[0]
        if not top or top in sys.stdlib_module_names:
            continue
        if (ROOT / f"{top}.py").exists() or (ROOT / top).exists():
            continue  # this project's own package
        third_party.append(name)
    return sorted(set(third_party) | set(_EXTRA_CRITICAL))


def missing_imports(imports: list[str]) -> list[str]:
    """Import them in a subprocess — the answer must come from a clean start."""
    if not imports:
        return []
    code = "import " + ", ".join(imports)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode == 0:
        return []

    # One process for all of them would report only the first failure, and a
    # machine with two broken packages should be told about both.
    broken = []
    for name in imports:
        probe = subprocess.run(
            [sys.executable, "-c", f"import {name}"],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if probe.returncode != 0:
            broken.append(name)
    return broken or [code]


def ensure_app_can_start(log_path: Path) -> bool:
    """The last gate before the app is launched."""
    imports = critical_imports()
    broken = missing_imports(imports)
    if not broken:
        print(f"Startup check: {len(imports)} required modules import cleanly.", flush=True)
        return True

    print("\nThese modules the app needs did not import:", flush=True)
    for name in broken:
        print(f"  - {name}", flush=True)

    # Second chance: a package can be present but incomplete (an interrupted
    # wheel, a Python upgrade underneath an old .venv).
    for name in broken:
        package = name.split(".")[0]
        print(f"Reinstalling {package} …", flush=True)
        run_logged(_pip("--force-reinstall", "--no-cache-dir", package), log_path, echo=False)

    still_broken = missing_imports(imports)
    if not still_broken:
        print("Reinstall fixed it; all required modules import now.", flush=True)
        return True

    print("\nStill missing:", flush=True)
    for name in still_broken:
        print(f"  - {name}", flush=True)
    print(
        "\nUltron will not start without these. Most likely causes, in order:\n"
        "  1. The download was interrupted — run run.bat again, it resumes.\n"
        "  2. No internet, or a proxy is blocking pypi.org.\n"
        "  3. A 32-bit Python is installed. Install 64-bit Python 3.12, delete the\n"
        "     .venv folder, and run run.bat again.\n"
        "The full output is in setup-log.txt next to run.bat.",
        flush=True,
    )
    return False


def install_browsers(log_path: Path) -> None:
    """Chromium and Firefox for web automation. Never fatal, always skippable."""
    if os.environ.get(_SKIP_BROWSERS, "").strip() not in ("", "0"):
        print(f"\nSkipping the browser engines ({_SKIP_BROWSERS} is set).", flush=True)
        print("Browser automation stays off until: "
              f'{sys.executable} -m playwright install chromium firefox', flush=True)
        return
    print("\n== Installing the browser engines (chromium + firefox) ==", flush=True)
    code = run_logged(_pip("playwright"), log_path, echo=False)
    code = code or run_logged(
        [sys.executable, "-m", "playwright", "install", "chromium", "firefox"],
        log_path,
    )
    if code:
        print("\nThe browser engines did not install. Everything except browser"
              "\nautomation works. Retry later with:", flush=True)
        print(f"  {sys.executable} -m playwright install chromium firefox", flush=True)


def ready_marker(requirements: Path) -> str:
    """Fingerprint of everything a successful install depended on."""
    digest = hashlib.sha256()
    digest.update(requirements.read_bytes())
    digest.update(str(sys.version_info[:2]).encode("ascii"))
    digest.update(_VERSION)
    return digest.hexdigest()


def _link_dir(target: Path, link: Path) -> None:
    """Create `link` as a directory link to `target` (a junction on Windows).

    A junction needs no administrator rights and no developer-mode setting,
    unlike a symlink on Windows. Raises OSError when the link cannot be made.
    """
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=False, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        if result.returncode != 0:
            raise OSError(result.stderr.strip() or "mklink failed")
    else:
        os.symlink(target, link, target_is_directory=True)


def _remove_link(link: Path) -> None:
    """Remove a link this module made; a junction comes off with rmdir."""
    try:
        link.unlink()
    except OSError:
        link.rmdir()


def _adopt_sibling_venv(own: Path, root: Path, wanted: str) -> bool:
    """Point a just-created empty .venv at a sibling install's environment.

    Every ZIP extract and every updater-staged sibling folder starts with no
    .venv, so the launchers build a fresh empty one and bootstrap would
    re-install everything — minutes, per update. A sibling folder whose
    .ultron-ready marker matches `wanted` (this folder's requirements hash
    under this Python) has already proven this exact set installed; linking
    to it makes the marker check pass through the link. The empty shell the
    launcher just made is shelved aside during linking and renamed back if
    no candidate links, so every failure path leaves the folder exactly as
    it was and the caller installs normally.
    """
    if not own.is_dir():
        return False
    candidates: list[tuple[float, Path]] = []
    for marker in root.parent.glob(f"*/.venv/{MARKER_NAME}"):
        try:
            stamp_text = marker.read_text(encoding="ascii").strip()
            stamp = marker.stat().st_mtime
        except OSError as exc:
            print(f"  (skipping unreadable sibling marker {marker}: {exc})", flush=True)
            continue
        if stamp_text != wanted:
            continue
        venv = marker.parent
        if venv.resolve() == own.resolve():
            continue
        candidates.append((stamp, venv))
    if not candidates:
        return False
    candidates.sort(key=lambda item: item[0], reverse=True)

    shelved = own.with_name(own.name + ".ultron-empty")
    try:
        if shelved.exists():
            shutil.rmtree(shelved, ignore_errors=True)
        own.rename(shelved)
    except OSError:
        # Our own just-created venv cannot be moved (locked, exotic FS):
        # leave everything as found and let the normal install proceed.
        return False
    for _mtime, venv in candidates:
        try:
            _link_dir(venv, own)
            # Best-effort: on Windows the shelved shell holds this very
            # interpreter's stub, so it may refuse deletion until exit. A
            # leftover empty shell is harmless; the next launch shelves it
            # again only if it can.
            shutil.rmtree(shelved, ignore_errors=True)
            return True
        except OSError as exc:
            print(f"  (sibling venv link failed: {exc}; trying the next)", flush=True)
            try:
                _remove_link(own)
            except OSError as exc:
                print(f"  (could not clear the failed link: {exc})", flush=True)
    try:
        shelved.rename(own)
    except OSError as exc:
        print(f"  (could not restore the empty .venv shell: {exc})", flush=True)
    return False


# ── entry point ──────────────────────────────────────────────────────────────


def check_the_last_self_change() -> None:
    """Put back a self-change that stopped the program from staying up. Never stops a launch.

    `core/boot_guard.py` is loaded by its path, and it imports nothing of the program: the case it
    exists for is a program that cannot start, so a guard that needed the program would fail with it.
    """
    path = ROOT / "core" / "boot_guard.py"
    if not path.is_file():
        return
    try:
        spec = importlib.util.spec_from_file_location("ultron_boot_guard", path)
        guard = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guard)
        guard.check_at_launch(ROOT, say=lambda text: print(text, flush=True))
    except Exception as error:                      # noqa: BLE001 - see the docstring
        print(f"The check of Ultron's last self-change could not run ({error}). Starting anyway.",
              flush=True)


def main(argv: list[str] | None = None) -> int:
    configure_console()
    argv = sys.argv[1:] if argv is None else argv

    if sys.prefix == sys.base_prefix:
        print("Launch with run.bat (or run.ps1) so packages are installed only"
              " inside this folder's .venv.")
        return 1
    if not MIN_PY <= sys.version_info[:2] <= MAX_PY:
        print(f"This launcher supports Python {MIN_PY[0]}.{MIN_PY[1]} to "
              f"{MAX_PY[0]}.{MAX_PY[1]}; this environment is "
              f"{sys.version_info[0]}.{sys.version_info[1]}.")
        print("Delete the .venv folder, install 64-bit Python 3.12, run run.bat again.")
        return 1

    check_the_last_self_change()           # before the fast path below: it is the common launch

    requirements = ROOT / "requirements.txt"
    marker = Path(sys.prefix) / MARKER_NAME
    force = "--force" in argv

    # A matching marker means this exact requirements.txt and Python version
    # already installed here, and the app-start check passed at the time. A
    # stale one means something changed, so the whole install runs again — pip
    # itself skips what is already satisfied, which is why that is cheap.
    if not force and marker.is_file():
        try:
            if marker.read_text(encoding="ascii").strip() == ready_marker(requirements):
                return 0
        except OSError:
            pass

    # No marker here (fresh folder) but a sibling install may already have
    # this exact environment proven. Only when our own venv plainly has no
    # packages yet — an interrupted install with packages present is repaired
    # by the normal path below, never papered over with a link.
    if not force and importlib.util.find_spec("PyQt6") is None:
        if _adopt_sibling_venv(Path(sys.prefix), ROOT, ready_marker(requirements)):
            print("\nReusing the Python environment from a sibling install "
                  "(same packages, already installed) — skipping the long install.\n",
                  flush=True)
            return 0

    LOG_PATH.write_text("", encoding="utf-8")
    with LOG_PATH.open("a", encoding="utf-8") as log:
        log.write(f"Ultron setup log — Python {sys.version.split()[0]} on "
                  f"{sys.platform}\n")

    print("\n" + "=" * 70)
    print("  Ultron — first launch on this machine.")
    print("  It installs its own Python packages into this folder's .venv.")
    print("  Ten to twenty minutes on a normal connection. Leave this window")
    print("  open; you only do this once.")
    print("=" * 70, flush=True)

    install_requirements(LOG_PATH)
    if not ensure_app_can_start(LOG_PATH):
        return 1
    install_browsers(LOG_PATH)

    marker.write_text(ready_marker(requirements), encoding="ascii")
    print("\nSetup complete. Starting Ultron.\n", flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except OSError as exc:
        print("Setup failed:", exc)
        raise SystemExit(1)
