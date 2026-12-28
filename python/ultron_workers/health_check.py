"""Predetermined 'is Ultron actually working on this machine?' checks — v2.

Deliberately thorough, still disciplined. One fixed registry of checks
with tiers, declared dependencies, per-check timeouts and retries;
independent checks run in parallel waves, results always reported in
registry order. Run as a module::

    python -m ultron_workers.health_check [--root DIR] [--json] [--only a,b]
    python -m ultron_workers.health_check --list            # print the plan
    python -m ultron_workers.health_check --write-baseline base.json
    python -m ultron_workers.health_check --compare base.json
    python -m ultron_workers.health_check --html report.html

or from Jarvis's Tools panel (RUN HEALTH CHECK), which shells out to
the text mode off the UI thread. Exit code is 1 when any check FAILs
(or a comparison finds a regression), else 0.

Status semantics, kept honest on purpose:

- PASS: exercised/enumerated and works.
- FAIL: determined absent or broken where Ultron needs it (CRITICAL
  tier), or it raised/timed out. Unexpected exceptions become FAIL
  lines with the repr — a check must report, never propagate.
- WARN: works, but degraded (low disk/RAM, non-UTF-8 console...).
  Never fails the run by itself.
- SKIP: cannot be determined here, blocked by a failed/skipped
  prerequisite, or an optional capability is absent — always with the
  reason written out. Nothing is silently passed.

Tiers: CRITICAL (Ultron cannot do its job without it), STANDARD
(capabilities and functional smokes), INFO (fingerprinting for bug
reports). Every result carries measured `evidence` (counts, versions,
device names) — the detail string is just its human rendering.

Stdlib only. Bounded: subprocess/socket/filesystem probes have
timeouts or caps; the disk scan uses model_discovery's own bounds.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import locale
import os
import platform
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from html import escape as _html_escape
from pathlib import Path
from typing import Callable


class Status(Enum):
    PASS = "pass"
    FAIL = "fail"
    SKIP = "skip"
    WARN = "warn"


class Tier(Enum):
    CRITICAL = "critical"
    STANDARD = "standard"
    INFO = "info"


# A check returns (status, detail, evidence) or raises; _run_one converts raises.
CheckFn = Callable[[dict], tuple[Status, str, dict]]


@dataclass(frozen=True)
class CheckSpec:
    name: str
    fn: CheckFn
    tier: Tier = Tier.STANDARD
    requires: tuple[str, ...] = ()
    timeout_s: float = 10.0
    retries: int = 0
    description: str = ""


@dataclass
class CheckResult:
    name: str
    status: Status
    detail: str = ""
    duration_ms: int = 0
    tier: Tier = Tier.STANDARD
    evidence: dict = field(default_factory=dict)
    attempts: int = 1


def _ok(detail: str, **evidence) -> tuple[Status, str, dict]:
    return Status.PASS, detail, evidence


def _bad(detail: str, **evidence) -> tuple[Status, str, dict]:
    return Status.FAIL, detail, evidence


def _skip(detail: str, **evidence) -> tuple[Status, str, dict]:
    return Status.SKIP, detail, evidence


def _warn(detail: str, **evidence) -> tuple[Status, str, dict]:
    return Status.WARN, detail, evidence


_WORKER_MODULES = (
    "ultron_workers.base",
    "ultron_workers.computer_use",
    "ultron_workers.context_manager",
    "ultron_workers.echo",
    "ultron_workers.emergencies",
    "ultron_workers.model_discovery",
    "ultron_workers.ring",
)

_JARVIS_MODULES = (
    "core.local_detector",
    "core.conversation_context",
    "plugins.local_models",
)


# ---------------------------------------------------------------------------
# CRITICAL checks
# ---------------------------------------------------------------------------

def _check_python_version(ctx: dict) -> tuple[Status, str, dict]:
    v = sys.version_info
    version = f"{v.major}.{v.minor}.{v.micro}"
    if v < (3, 11):
        return _bad(f"python {version} ({sys.executable}); ultron_workers needs >= 3.11",
                    version=version, supported=False)
    if v >= (3, 14):
        return _ok(f"python {version} ({sys.executable}); note: Jarvis's launch guard "
                   "refuses some 3.14 imports", version=version, supported=True, guard_note=True)
    return _ok(f"python {version} ({sys.executable})", version=version, supported=True)


def _check_worker_imports(ctx: dict) -> tuple[Status, str, dict]:
    for name in _WORKER_MODULES:
        try:
            importlib.import_module(name)
        except Exception as exc:
            return _bad(f"{name} failed to import: {exc!r}", modules=len(_WORKER_MODULES), failed=name)
    return _ok(f"{len(_WORKER_MODULES)} worker modules import cleanly", modules=len(_WORKER_MODULES))


def _check_loopback_roundtrip(ctx: dict) -> tuple[Status, str, dict]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(5.0)
        port = listener.getsockname()[1]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
            client.settimeout(5.0)
            client.connect(("127.0.0.1", port))
            accepted, _addr = listener.accept()
            with accepted:
                client.sendall(b"ultron-health-check")
                got = accepted.recv(64)
    if got != b"ultron-health-check":
        return _bad(f"loopback payload mismatch: {got!r}", port=port)
    return _ok(f"bind/connect/send/receive on 127.0.0.1:{port}", port=port)


def _ring_fixture(directory: Path) -> Path:
    from ultron_workers.ring import CONTROL_SEGMENT_SIZE, MAGIC, MAGIC_OFFSET

    header = bytearray(CONTROL_SEGMENT_SIZE)
    header[MAGIC_OFFSET : MAGIC_OFFSET + len(MAGIC)] = MAGIC
    struct.pack_into("<Q", header, 16, 4096)  # CAPACITY_OFFSET
    struct.pack_into("<Q", header, 32, 7)  # EPOCH_OFFSET
    path = directory / "health-ring"
    path.write_bytes(bytes(header) + b"\x00" * 4096)
    return path


def _check_ring_roundtrip(ctx: dict) -> tuple[Status, str, dict]:
    from ultron_workers.base import RingWriter
    from ultron_workers.ring import RingReader

    payload = b"ultron-health-check"
    with tempfile.TemporaryDirectory() as td:
        path = _ring_fixture(Path(td))
        writer = RingWriter(str(path), 7)
        try:
            writer.write_frame(0x05, payload)  # LOG frame
        finally:
            writer.close()
        with RingReader(path, 7) as reader:
            frame = reader.read_frame()
            got = bytes(frame.payload) if frame is not None else None
            frame_type = frame.frame_type if frame is not None else ""
            del frame  # release the payload memoryview before the mmap closes
    if got is None:
        return _bad("ring reader returned no frame after a write")
    if got != payload:
        return _bad(f"ring payload mismatch: wrote {payload!r}, read {got!r}", frame_type=frame_type)
    return _ok(f"frame round-trip ok ({frame_type}, {len(got)} bytes)",
               frame_type=frame_type, bytes=len(got))


def _check_ring_wrap(ctx: dict) -> tuple[Status, str, dict]:
    from ultron_workers.base import RingWriter
    from ultron_workers.ring import RingReader

    payloads = [bytes([65 + i]) * 512 for i in range(14)]  # 14 * 517B > 4096 capacity
    with tempfile.TemporaryDirectory() as td:
        path = _ring_fixture(Path(td))
        writer = RingWriter(str(path), 7)
        reader = None
        try:
            try:
                reader = RingReader(path, 7)
            except (OSError, BufferError) as exc:
                return _skip(f"concurrent ring access unavailable here: {exc!r}")
            read_back: list[bytes] = []

            def drain(count: int) -> bool:
                for _ in range(count):
                    frame = reader.read_frame()
                    if frame is None:
                        return False
                    read_back.append(bytes(frame.payload))
                    del frame  # release payload view before further reads/closes
                return True

            plan = [(4, 4), (6, 6), (4, 4)]  # write-batch, read-batch; head wraps mid-plan
            index = 0
            for writes, reads in plan:
                for _ in range(writes):
                    writer.write_frame(0x05, payloads[index])
                    index += 1
                if not drain(reads):
                    return _bad(f"ring reader ran dry after {len(read_back)} frame(s)")
        finally:
            if reader is not None:
                reader.close()
            writer.close()
    if read_back != payloads:
        return _bad(f"ring wrap order/content mismatch ({len(read_back)} frames read)",
                    frames=len(read_back))
    return _ok(f"{len(payloads)} frames wrapped the 4096-byte ring in order",
               frames=len(payloads), logical_bytes=sum(len(p) + 5 for p in payloads))


def _check_audio_devices(ctx: dict) -> tuple[Status, str, dict]:
    try:
        import sounddevice  # optional Jarvis dependency, absent in minimal envs
    except ImportError:
        return _audio_without_sounddevice()
    devices = sounddevice.query_devices()
    inputs = sum(1 for d in devices if int(d.get("max_input_channels", 0)) > 0)
    outputs = sum(1 for d in devices if int(d.get("max_output_channels", 0)) > 0)
    if inputs == 0 or outputs == 0:
        return _bad(f"sounddevice sees {inputs} input(s), {outputs} output(s); Ultron needs both",
                    inputs=inputs, outputs=outputs, source="sounddevice")
    return _ok(f"{inputs} input(s), {outputs} output(s) via sounddevice",
               inputs=inputs, outputs=outputs, source="sounddevice")


def _audio_without_sounddevice() -> tuple[Status, str, dict]:
    if sys.platform.startswith("linux"):
        cards = Path("/proc/asound/cards")
        if not cards.is_file():
            return _skip("no ALSA (/proc/asound/cards missing) and sounddevice not installed",
                         source="none")
        text = cards.read_text(encoding="utf-8", errors="replace").strip()
        if not text or "no soundcards" in text:
            return _bad("ALSA reports no soundcards (microphone/speakers cannot work)", source="alsa")
        first = text.splitlines()[0][:70]
        return _ok(f"ALSA soundcard present: {first} (sounddevice not installed)", source="alsa")
    if sys.platform == "win32":
        import ctypes

        winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
        ins, outs = int(winmm.waveInGetNumDevs()), int(winmm.waveOutGetNumDevs())
        if ins == 0 or outs == 0:
            return _bad(f"winmm sees {ins} recording, {outs} playback device(s)",
                        inputs=ins, outputs=outs, source="winmm")
        return _ok(f"{ins} recording, {outs} playback device(s) via winmm",
                   inputs=ins, outputs=outs, source="winmm")
    return _skip(f"cannot enumerate audio devices on {sys.platform} without sounddevice installed",
                 source="none")


def _check_jarvis_tree(ctx: dict) -> tuple[Status, str, dict]:
    root: Path | None = ctx.get("root")
    if root is None:
        return _skip("no Jarvis root (--root); core-module imports not applicable here")
    added = str(root) not in sys.path
    if added:
        sys.path.insert(0, str(root))
    try:
        for name in _JARVIS_MODULES:
            try:
                importlib.import_module(name)
            except ImportError as exc:
                missing = exc.name or ""
                if missing == name or name.startswith(missing + "."):
                    return _bad(f"{name} is missing under {root}", root=str(root), failed=name)
                return _skip(f"{name} needs an optional dependency that is absent here: "
                             f"{missing or exc}", root=str(root), failed=name, dependency=missing)
            except SystemExit as exc:
                return _skip(f"{name} import raised SystemExit ({exc!r}); launch guard territory",
                             root=str(root), failed=name)
            except Exception as exc:
                return _bad(f"{name} failed to import: {exc!r}", root=str(root), failed=name)
        return _ok(f"{len(_JARVIS_MODULES)} Jarvis core modules import from {root}",
                   root=str(root), modules=list(_JARVIS_MODULES))
    finally:
        if added:
            sys.path.remove(str(root))


# ---------------------------------------------------------------------------
# STANDARD checks: resources and environment
# ---------------------------------------------------------------------------

def _check_disk_space(ctx: dict) -> tuple[Status, str, dict]:
    try:
        target = ctx.get("home") or Path.home()
        usage = shutil.disk_usage(target)
    except (OSError, RuntimeError) as exc:
        return _skip(f"cannot stat home volume: {exc!r}")
    free_gib = usage.free / (1024**3)
    evidence = {"path": str(target), "free_gib": round(free_gib, 2),
                "total_gib": round(usage.total / (1024**3), 2)}
    if free_gib < 1.0:
        return _bad(f"only {free_gib:.2f} GiB free on {target}; model installs will fail "
                    "and Ultron treats <1 GB as disk-full", **evidence)
    if free_gib < 5.0:
        return _warn(f"{free_gib:.2f} GiB free on {target}; enough to run, tight for a new model",
                     **evidence)
    return _ok(f"{free_gib:.1f} GiB free on {target}", **evidence)


def _available_memory_bytes() -> int | None:
    if sys.platform.startswith("linux"):
        try:
            text = Path("/proc/meminfo").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        for line in text.splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
        return None
    if sys.platform == "win32":
        import ctypes

        class _Status(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _Status()
        status.dwLength = ctypes.sizeof(_Status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
            return None
        return int(status.ullAvailPhys)
    if sys.platform == "darwin":
        out = _run_bounded(["vm_stat"], timeout=5.0)
        if not out:
            return None
        pages: dict[str, int] = {}
        for line in out.splitlines():
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            try:
                pages[key.strip()] = int(value.strip().rstrip("."))
            except ValueError:
                continue
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
        except (ValueError, OSError, AttributeError):
            return None
        free_like = sum(pages.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages speculative"))
        return free_like * page_size if free_like else None
    return None


def _check_memory_available(ctx: dict) -> tuple[Status, str, dict]:
    available = _available_memory_bytes()
    if available is None:
        return _skip(f"available memory not enumerable on {sys.platform}")
    mib = available / (1024**2)
    if available < 256 * 1024**2:
        return _bad(f"only {mib:.0f} MiB RAM available; a local model cannot load safely",
                    available_mb=round(mib))
    if available < 1024 * 1024**2:
        return _warn(f"{mib:.0f} MiB RAM available; small models only", available_mb=round(mib))
    return _ok(f"{mib:.0f} MiB RAM available", available_mb=round(mib))


def _check_fs_writable(ctx: dict) -> tuple[Status, str, dict]:
    payload = b"ultron-health-check" * 512
    with tempfile.TemporaryDirectory() as td:
        probe = Path(td) / "probe.bin"
        probe.write_bytes(payload)
        got = probe.read_bytes()
    if got != payload:
        return _bad(f"temp filesystem readback mismatch ({len(got)} of {len(payload)} bytes)")
    return _ok(f"temp write/readback ok ({len(payload)} bytes)")


def _check_localhost_resolution(ctx: dict) -> tuple[Status, str, dict]:
    resolved = socket.gethostbyname("localhost")
    if resolved.startswith("127.") or resolved == "::1":
        return _ok(f"localhost resolves to {resolved}", resolved=resolved)
    return _warn(f"localhost resolves to {resolved}, not loopback; local servers may misbehave",
                 resolved=resolved)


def _check_encoding(ctx: dict) -> tuple[Status, str, dict]:
    fs_encoding = sys.getfilesystemencoding()
    out_encoding = sys.stdout.encoding or "unknown"
    preferred = locale.getpreferredencoding(False)

    def _norm(value: str) -> str:
        return value.lower().replace("_", "-")

    evidence = {"filesystem": fs_encoding, "stdout": out_encoding, "preferred": preferred}
    if all(_norm(v) in {"utf-8", "utf8"} for v in (fs_encoding, out_encoding)):
        return _ok("filesystem and stdout encodings are UTF-8", **evidence)
    return _warn(f"encodings filesystem={fs_encoding} stdout={out_encoding} preferred={preferred}; "
                 "log glyphs may mojibake - prefer a UTF-8 terminal/locale", **evidence)


# ---------------------------------------------------------------------------
# STANDARD checks: models (scan -> gguf -> verify -> select)
# ---------------------------------------------------------------------------

def _check_disk_scan(ctx: dict) -> tuple[Status, str, dict]:
    scan_fn = ctx.get("scan_fn")
    if scan_fn is None:
        from ultron_workers.model_discovery import scan_disk_models

        scan_fn = scan_disk_models
    result = scan_fn(home=ctx.get("home"))
    models = list(result.models)
    ctx["models"] = models
    corrupt = sum(1 for m in models if not m.header_ok)
    evidence = {"models": len(models), "corrupt": corrupt,
                "scanned_files": int(getattr(result, "scanned_files", 0)),
                "truncated": bool(getattr(result, "truncated", False))}
    detail = f"{len(models)} model(s) found on disk, {corrupt} with unreadable headers"
    if evidence["truncated"]:
        detail += " (scan hit its cap; list may be partial)"
    return _ok(detail, **evidence)


def _check_gguf_headers(ctx: dict) -> tuple[Status, str, dict]:
    from ultron_workers.model_discovery import read_gguf_info

    gguf = [m for m in ctx.get("models", []) if m.source == "gguf" and m.location]
    if not gguf:
        return _skip("no .gguf models in the disk scan (optional until one is installed)")
    parsed_models = []
    with_context = 0
    first = ""
    for model in gguf[:5]:
        info = read_gguf_info(Path(model.location))
        if info is None or not info.metadata_ok:
            continue
        parsed_models.append(model)
        if info.context_tokens > 0:
            with_context += 1
            if not first:
                first = f"{info.name or model.name} ctx={info.context_tokens}"
    ctx["gguf_candidates"] = parsed_models
    if not parsed_models:
        return _bad(f"{len(gguf)} .gguf file(s) present but none had a readable header",
                    sampled=min(len(gguf), 5), parsed=0)
    evidence = {"sampled": min(len(gguf), 5), "parsed": len(parsed_models),
                "with_context": with_context, "first": first}
    detail = (f"{len(parsed_models)}/{evidence['sampled']} sampled .gguf headers parsed, "
              f"{with_context} with known context")
    return _ok(f"{detail}; first: {first}" if first else detail, **evidence)


def _check_gguf_verify(ctx: dict) -> tuple[Status, str, dict]:
    from ultron_workers.model_discovery import read_gguf_info, verify_model_load

    candidates = ctx.get("gguf_candidates") or []
    if not candidates:
        return _skip("no parsed .gguf to verify (see gguf_headers)")

    def _header_runner(model, prompt):  # honest scope: readability, not inference
        info = read_gguf_info(Path(model.location)) if model.location else None
        if info is None or not info.metadata_ok:
            raise ValueError("gguf header unreadable")
        return "OK"

    model = candidates[0]
    result = verify_model_load(model, _header_runner)
    evidence = {"model": model.name, "verify_detail": result.detail,
                "scope": "header-only runner (readability, not an inference load)"}
    if not result.ok:
        return _bad(f"verify_model_load failed for {model.name}: {result.detail}", **evidence)
    return _ok(f"{model.name} passes verify_model_load (header-only runner)", **evidence)


def _check_select_dry_run(ctx: dict) -> tuple[Status, str, dict]:
    from ultron_workers.model_discovery import select_models

    models = ctx.get("models", [])
    if not models:
        return _skip("no models to select from (see disk_scan)")
    scored = select_models(models)
    if not scored:
        return _skip("models present but none selectable under default requirements",
                     models=len(models))
    top = scored[0].model
    return _ok(f"selection ranks {len(scored)} model(s); top: {top.name} "
               f"(ctx={top.context_tokens or 'unknown'})",
               models=len(models), ranked=len(scored), top=top.name)


def _check_local_servers(ctx: dict) -> tuple[Status, str, dict]:
    from ultron_workers.model_discovery import probe_local_servers

    found = probe_local_servers(fetcher=ctx.get("fetcher"))
    if not found:
        return _skip("no local model server answering on loopback (fine if none is running)",
                     servers=0)
    names = [m.name for m in found[:4]]
    return _ok(f"{len(found)} model(s) answering: {', '.join(names)}",
               servers=len(found), names=names)


# ---------------------------------------------------------------------------
# STANDARD checks: Jarvis GUI stack and devices
# ---------------------------------------------------------------------------

def _check_jarvis_gui_stack(ctx: dict) -> tuple[Status, str, dict]:
    if importlib.util.find_spec("PyQt6") is None:
        return _skip("PyQt6 not installed in this interpreter (the Jarvis HUD needs it)",
                     present=False)
    try:
        importlib.import_module("PyQt6.QtWidgets")
    except ImportError as exc:
        return _bad(f"PyQt6 is installed but QtWidgets cannot import: {exc!r}", present=True)
    qt_version = "unknown"
    try:
        qt_version = str(importlib.import_module("PyQt6.QtCore").QT_VERSION_STR)
    except Exception:
        pass
    return _ok(f"PyQt6 QtWidgets imports (Qt {qt_version})", present=True, qt_version=qt_version)


def _check_camera(ctx: dict) -> tuple[Status, str, dict]:
    if not sys.platform.startswith("linux"):
        return _skip(f"no stdlib camera enumeration on {sys.platform}; check Jarvis camera settings")
    devices = sorted(Path("/dev").glob("video*"))
    if not devices:
        return _skip("no /dev/video* camera found (optional capability)", devices=0)
    return _ok(f"{len(devices)} /dev/video* device(s), first: {devices[0].name}",
               devices=len(devices), first=devices[0].name)


def _run_bounded(argv: list[str], timeout: float = 5.0) -> str | None:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() or None


def _check_gpu(ctx: dict) -> tuple[Status, str, dict]:
    nvidia = shutil.which("nvidia-smi")
    if nvidia:
        out = _run_bounded([nvidia, "--query-gpu=name", "--format=csv,noheader"])
        if out:
            name = out.splitlines()[0][:70]
            return _ok(f"GPU: {name}", source="nvidia-smi", name=name)
        return _bad("nvidia-smi exists but returned no GPU name", source="nvidia-smi")
    if sys.platform.startswith("linux"):
        lspci = shutil.which("lspci")
        if lspci:
            out = _run_bounded([lspci])
            for line in (out or "").splitlines():
                if "VGA" in line or "3D controller" in line:
                    return _ok(f"GPU (lspci): {line[:70]}", source="lspci", name=line[:70])
            return _skip("lspci found no VGA/3D device (CPU-only is fine)", source="lspci")
    return _skip("no nvidia-smi/lspci found (GPU is optional; CPU inference still works)")


def _check_display_session(ctx: dict) -> tuple[Status, str, dict]:
    if sys.platform.startswith("linux"):
        display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        if display:
            return _ok("graphical session present (DISPLAY/WAYLAND_DISPLAY set)", display=True)
        return _skip("headless: no DISPLAY/WAYLAND_DISPLAY (fine for server mode, HUD needs one)",
                     display=False)
    return _ok(f"native desktop session on {platform.system()}", display=True)


# ---------------------------------------------------------------------------
# STANDARD checks: functional smokes of the worker modules
# ---------------------------------------------------------------------------

def _check_emergencies_smoke(ctx: dict) -> tuple[Status, str, dict]:
    import math

    from ultron_workers.emergencies import (
        CATALOGUE,
        DecisionKind,
        HealthSignals,
        emergency_by_id,
        evaluate,
    )

    ids = [s.emergency_id for s in CATALOGUE]
    problems: list[str] = []
    if len(ids) < 20:
        problems.append(f"catalogue has only {len(ids)} entries")
    if len(set(ids)) != len(ids):
        problems.append("catalogue ids are not unique")
    for spec in CATALOGUE:
        if not all((spec.title, spec.detection, spec.automatic_response,
                    spec.escalate_when, spec.safe_stop_when)):
            problems.append(f"{spec.emergency_id} is incompletely specified")
            break
    if emergency_by_id("ctx_protected_overflow") is None or emergency_by_id("no_such_emergency_x") is not None:
        problems.append("emergency_by_id lookup lies")
    if evaluate(HealthSignals()).kind is not DecisionKind.CONTINUE:
        problems.append("healthy signals do not CONTINUE")
    if evaluate(HealthSignals(context_ratio=math.nan)).kind is not DecisionKind.SPLIT_TASK:
        problems.append("NaN context ratio does not fail closed to SPLIT_TASK")
    evidence = {"catalogue": len(ids)}
    if problems:
        return _bad("; ".join(problems), **evidence)
    return _ok(f"catalogue ({len(ids)} entries) + ladder behave incl. NaN fail-closed", **evidence)


def _check_context_smoke(ctx: dict) -> tuple[Status, str, dict]:
    from ultron_workers.context_manager import ContextManager

    marker = "PROTECTED-INSTRUCTIONS-MARKER"
    manager = ContextManager(300)
    manager.add("system", marker, kind="system", protected=True)
    for i in range(40):
        manager.add("user", f"turn {i} " + "x" * 120, kind="episodic")
    prepared = manager.prepare()
    kept = any(marker in m.content for m in prepared.messages)
    fits = prepared.estimated_tokens <= prepared.usable_tokens or prepared.emergency is not None
    evidence = {"messages": len(prepared.messages), "estimated_tokens": prepared.estimated_tokens,
                "usable_tokens": prepared.usable_tokens,
                "emergency": prepared.emergency.kind if prepared.emergency else None}
    if not kept:
        return _bad("protected message was dropped under budget pressure", **evidence)
    if not fits:
        return _bad("prepared context exceeds its usable budget without escalating", **evidence)
    return _ok("protected text survives prepare() under pressure; output fits or escalates",
               **evidence)


def _check_computer_use_smoke(ctx: dict) -> tuple[Status, str, dict]:
    from ultron_workers.computer_use import Action, PolicyGate, parse_action

    click = parse_action({"type": "click", "x": 500, "y": 500})
    supervised = PolicyGate(mode="supervised")
    delete_verdict = supervised.decide(
        Action(kind="key", keys=(" Delete ",), category="general")).verdict
    done_verdict = PolicyGate(mode="read_only").decide(
        parse_action({"type": "done"})).verdict
    evidence = {"parsed_kind": click.kind, "delete_verdict": delete_verdict,
                "readonly_done_verdict": done_verdict}
    if click.kind != "click":
        return _bad(f"parse_action misparsed a click: kind={click.kind!r}", **evidence)
    if delete_verdict != "review":
        return _bad(f"supervised gate did not route padded Delete to review: {delete_verdict}",
                    **evidence)
    if done_verdict != "allow":
        return _bad(f"read-only gate blocked a done action: {done_verdict}", **evidence)
    return _ok("parse_action + gate verdicts (click ok, padded Delete -> review, done allowed)",
               **evidence)


# ---------------------------------------------------------------------------
# INFO checks: fingerprinting for bug reports
# ---------------------------------------------------------------------------

def _check_versions(ctx: dict) -> tuple[Status, str, dict]:
    evidence = {"platform": platform.platform(), "system": platform.system(),
                "release": platform.release(), "machine": platform.machine(),
                "python": platform.python_version(), "implementation": platform.python_implementation()}
    return _ok(f"{platform.system()} {platform.release()} {platform.machine()} "
               f"python {platform.python_version()}", **evidence)


def _check_cpu_info(ctx: dict) -> tuple[Status, str, dict]:
    count = os.cpu_count()
    if count is None:
        return _skip("os.cpu_count() returned None")
    evidence: dict = {"cpus": count}
    try:
        evidence["load1"] = round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        pass
    detail = f"{count} logical CPU(s)"
    if "load1" in evidence:
        detail += f", 1-min load {evidence['load1']}"
    return _ok(detail, **evidence)


def _check_clock_sanity(ctx: dict) -> tuple[Status, str, dict]:
    before = time.monotonic()
    time.sleep(0.01)
    after = time.monotonic()
    now = time.time()
    evidence = {"epoch": int(now), "monotonic_step_s": round(after - before, 4)}
    if now < 1_700_000_000:
        return _bad(f"system clock looks wrong (epoch {int(now)}); TLS/model downloads will fail",
                    **evidence)
    if after < before:
        return _bad("monotonic clock went backwards", **evidence)
    return _ok(f"clock sane (epoch {int(now)})", **evidence)


def _check_fd_limit(ctx: dict) -> tuple[Status, str, dict]:
    if sys.platform == "win32":
        return _skip("open-file limit is a POSIX concept; skipped on Windows")
    try:
        import resource
    except ImportError:
        return _skip("resource module unavailable")
    soft = resource.getrlimit(resource.RLIMIT_NOFILE)[0]
    evidence = {"soft_limit": int(soft)}
    if soft != resource.RLIM_INFINITY and soft < 1024:
        return _warn(f"open-file limit is {soft}; model scans may hit EMFILE", **evidence)
    return _ok(f"open-file limit {soft}", **evidence)


def _check_model_binaries(ctx: dict) -> tuple[Status, str, dict]:
    found = {name: path for name in ("ollama", "llama-server", "lmstudio")
             if (path := shutil.which(name))}
    if not found:
        return _skip("no ollama/llama-server/lmstudio on PATH (library-launched servers unaffected)",
                     found=[])
    return _ok(f"on PATH: {', '.join(sorted(found))}", found=sorted(found))


# ---------------------------------------------------------------------------
# Registry, selection, execution
# ---------------------------------------------------------------------------

CHECKS: list[CheckSpec] = [
    CheckSpec("python_version", _check_python_version, Tier.CRITICAL,
              description="interpreter is new enough for ultron_workers and Jarvis"),
    CheckSpec("worker_imports", _check_worker_imports, Tier.CRITICAL, timeout_s=15,
              description="all ultron_workers modules import"),
    CheckSpec("loopback_roundtrip", _check_loopback_roundtrip, Tier.CRITICAL, retries=1,
              description="bind+connect+exchange on 127.0.0.1"),
    CheckSpec("ring_roundtrip", _check_ring_roundtrip, Tier.CRITICAL,
              description="one frame survives a writer->reader round trip"),
    CheckSpec("audio_devices", _check_audio_devices, Tier.CRITICAL, timeout_s=15,
              description="microphone input and speaker output are detectable"),
    CheckSpec("jarvis_tree", _check_jarvis_tree, Tier.CRITICAL, timeout_s=20,
              description="Jarvis core modules import from --root (needs --root)"),
    CheckSpec("ring_wrap", _check_ring_wrap, Tier.STANDARD, requires=("ring_roundtrip",),
              timeout_s=15, description="frames wrap the ring capacity in order"),
    CheckSpec("disk_space", _check_disk_space, Tier.STANDARD,
              description="free space on the home volume (model installs need room)"),
    CheckSpec("memory_available", _check_memory_available, Tier.STANDARD,
              description="RAM available for model weights"),
    CheckSpec("fs_writable", _check_fs_writable, Tier.STANDARD,
              description="temp filesystem write/readback"),
    CheckSpec("localhost_resolution", _check_localhost_resolution, Tier.STANDARD,
              description="localhost resolves to loopback"),
    CheckSpec("encoding", _check_encoding, Tier.STANDARD,
              description="console/filesystem encoding can carry Ultron glyphs"),
    CheckSpec("disk_scan", _check_disk_scan, Tier.STANDARD, timeout_s=60,
              description="bounded scan of known model homes"),
    CheckSpec("gguf_headers", _check_gguf_headers, Tier.STANDARD, requires=("disk_scan",),
              timeout_s=20, description="sampled .gguf headers parse and report context"),
    CheckSpec("gguf_verify", _check_gguf_verify, Tier.STANDARD, requires=("gguf_headers",),
              timeout_s=15, description="verify_model_load on a parsed .gguf (header-only runner)"),
    CheckSpec("select_dry_run", _check_select_dry_run, Tier.STANDARD, requires=("disk_scan",),
              description="model selection runs over what the scan found"),
    CheckSpec("local_servers", _check_local_servers, Tier.STANDARD, timeout_s=20, retries=1,
              description="a loopback model server answers (skips when none runs)"),
    CheckSpec("jarvis_gui_stack", _check_jarvis_gui_stack, Tier.STANDARD, timeout_s=20,
              description="PyQt6 (Jarvis HUD) imports"),
    CheckSpec("camera", _check_camera, Tier.STANDARD,
              description="a camera device is present (optional)"),
    CheckSpec("gpu", _check_gpu, Tier.STANDARD,
              description="GPU visible to nvidia-smi/lspci (optional)"),
    CheckSpec("display_session", _check_display_session, Tier.STANDARD,
              description="graphical session present for the HUD (optional headless)"),
    CheckSpec("emergencies_smoke", _check_emergencies_smoke, Tier.STANDARD,
              description="emergency catalogue + ladder behave on known signals"),
    CheckSpec("context_smoke", _check_context_smoke, Tier.STANDARD,
              description="context budgeting keeps protected text under pressure"),
    CheckSpec("computer_use_smoke", _check_computer_use_smoke, Tier.STANDARD,
              description="action parsing + gate verdicts on known inputs"),
    CheckSpec("versions", _check_versions, Tier.INFO,
              description="platform fingerprint for bug reports"),
    CheckSpec("cpu_info", _check_cpu_info, Tier.INFO,
              description="logical CPUs and load"),
    CheckSpec("clock_sanity", _check_clock_sanity, Tier.INFO,
              description="system clock and monotonic clock look sane"),
    CheckSpec("fd_limit", _check_fd_limit, Tier.INFO,
              description="open-file limit (POSIX)"),
    CheckSpec("model_binaries", _check_model_binaries, Tier.INFO,
              description="ollama/llama-server/lmstudio on PATH"),
]


def _select_specs(only: list[str] | None) -> list[CheckSpec]:
    """Requested checks (substring match) plus their transitive requirements."""
    if not only:
        return list(CHECKS)
    by_name = {s.name: s for s in CHECKS}
    names = {s.name for s in CHECKS if any(sub in s.name for sub in only)}
    changed = True
    while changed:
        changed = False
        for name in list(names):
            for req in by_name[name].requires:
                if req in by_name and req not in names:
                    names.add(req)
                    changed = True
    return [s for s in CHECKS if s.name in names]


def _levels(specs: list[CheckSpec]) -> dict[str, int]:
    by_name = {s.name: s for s in specs}
    level: dict[str, int] = {}

    def depth(spec: CheckSpec) -> int:
        if spec.name not in level:
            reqs = [by_name[r] for r in spec.requires if r in by_name]
            level[spec.name] = 0 if not reqs else 1 + max(depth(r) for r in reqs)
        return level[spec.name]

    for spec in specs:
        depth(spec)
    return level


def _run_one(spec: CheckSpec, ctx: dict) -> CheckResult:
    start = time.perf_counter()
    attempts = 0
    status, detail, evidence = Status.FAIL, "", {}
    while attempts <= spec.retries:
        attempts += 1
        try:
            status, detail, evidence = spec.fn(ctx)
        except Exception as exc:  # a check must report, never propagate
            status, detail, evidence = Status.FAIL, f"unexpected error: {exc!r}", {}
        if status is not Status.FAIL:
            break
    elapsed = int(round((time.perf_counter() - start) * 1000))
    return CheckResult(name=spec.name, status=status, detail=detail, duration_ms=elapsed,
                       tier=spec.tier, evidence=evidence, attempts=attempts)


def _blockers(spec: CheckSpec, results: dict[str, CheckResult]) -> list[str]:
    blocked = []
    for req in spec.requires:
        dep = results.get(req)
        if dep is None:
            blocked.append(f"{req} (not run)")
        elif dep.status in (Status.FAIL, Status.SKIP):
            blocked.append(f"{req} ({dep.status.value})")
    return blocked


def _run_wave(specs: list[CheckSpec], ctx: dict, results: dict[str, CheckResult],
              workers: int, on_result) -> None:
    if workers <= 1:  # sequential: internal bounds still apply, timeouts are pool-enforced
        for spec in specs:
            results[spec.name] = _run_one(spec, ctx)
            if on_result:
                on_result(results[spec.name])
        return
    pool = ThreadPoolExecutor(max_workers=min(workers, len(specs)))
    futures = {pool.submit(_run_one, spec, ctx): spec for spec in specs}
    try:
        for future, spec in futures.items():
            try:
                result = future.result(timeout=spec.timeout_s)
            except TimeoutError:
                result = CheckResult(name=spec.name, status=Status.FAIL,
                                     detail=f"timed out after {spec.timeout_s:g}s "
                                            "(backstop; checks are internally bounded)",
                                     tier=spec.tier, attempts=1)
            except Exception as exc:  # _run_one itself should never raise; belt and braces
                result = CheckResult(name=spec.name, status=Status.FAIL,
                                     detail=f"runner error: {exc!r}", tier=spec.tier)
            results[spec.name] = result
            if on_result:
                on_result(result)
    finally:
        pool.shutdown(wait=False)


def run_checks(
    *,
    root: Path | None = None,
    home: Path | None = None,
    fetcher=None,
    scan_fn=None,
    only: list[str] | None = None,
    workers: int = 4,
    on_result: Callable[[CheckResult], None] | None = None,
) -> list[CheckResult]:
    """Run the predetermined checks (dependency waves, parallel within a wave).

    Deterministic: results are always returned in registry order.
    `on_result`, if given, fires in completion order as checks finish.
    Never raises into the caller.
    """
    specs = _select_specs(only)
    ctx: dict = {"root": root, "home": home, "fetcher": fetcher, "scan_fn": scan_fn,
                 "models": [], "gguf_candidates": []}
    levels = _levels(specs)
    results: dict[str, CheckResult] = {}
    for level in sorted(set(levels.values())):
        wave = [s for s in specs if levels[s.name] == level]
        runnable: list[CheckSpec] = []
        for spec in wave:
            blockers = _blockers(spec, results)
            if blockers:
                blocked = CheckResult(name=spec.name, status=Status.SKIP,
                                      detail=f"blocked by {', '.join(blockers)}",
                                      tier=spec.tier, attempts=0)
                results[spec.name] = blocked
                if on_result:
                    on_result(blocked)
            else:
                runnable.append(spec)
        if runnable:
            _run_wave(runnable, ctx, results, workers, on_result)
    return [results[s.name] for s in specs]


# ---------------------------------------------------------------------------
# Reporting: summary, text, JSON, HTML, plan, baseline compare
# ---------------------------------------------------------------------------

def summary(results: list[CheckResult]) -> dict[str, int]:
    counts = {Status.PASS.value: 0, Status.FAIL.value: 0, Status.SKIP.value: 0, Status.WARN.value: 0}
    for result in results:
        counts[result.status.value] += 1
    counts["exit_code"] = 1 if counts[Status.FAIL.value] else 0
    return counts


def verdict_detail(results: list[CheckResult]) -> dict:
    """Honest three-state verdict for a finished run, with its tallies.

    ``fail`` when anything failed; ``partial`` when nothing failed but the
    evidence is incomplete — a CRITICAL check did not pass (skipped or
    warned), any CRITICAL/STANDARD check warned, no CRITICAL check was
    evidenced at all, or nothing ran at all; ``pass`` otherwise.
    Optional STANDARD/INFO skips (no camera on a headless box) stay ``pass``
    so partial keeps meaning "look closer", not "everything is always
    partial". A run with no CRITICAL result at all (e.g. an ``--only``
    subset) is likewise partial: nothing critical was evidenced, whatever
    the present checks say — an all-standard pass must not read as a
    healthy system (regressive-audit finding, 2026-12-27). The legacy ``summary()`` shape is unchanged; the verdict is
    carried here so existing consumers are not silently re-typed.
    """
    counts = summary(results)
    critical_not_pass = [
        result.name for result in results
        if result.tier is Tier.CRITICAL and result.status is not Status.PASS
    ]
    present = {result.name for result in results}
    # INFO-tier warns are tallied but do not by themselves force partial:
    # an INFO warn (e.g. fd_limit on a constrained host) is chronic there
    # and would cry partial forever (regressive-audit tuning, 2026-12-27).
    warn_partial = any(
        result.status is Status.WARN and result.tier is not Tier.INFO
        for result in results)
    critical_absent = [
        spec.name for spec in CHECKS
        if spec.tier is Tier.CRITICAL and spec.name not in present
    ]
    if counts[Status.FAIL.value]:
        verdict = "fail"
    elif not results or critical_not_pass or critical_absent or warn_partial:
        verdict = "partial"
    else:
        verdict = "pass"
    return {"verdict": verdict, "pass": counts[Status.PASS.value],
            "fail": counts[Status.FAIL.value], "skip": counts[Status.SKIP.value],
            "warn": counts[Status.WARN.value],
            "critical_not_pass": critical_not_pass,
            "critical_absent": critical_absent}


def overall_verdict(results: list[CheckResult]) -> str:
    """``pass`` | ``partial`` | ``fail`` for a finished run (see verdict_detail)."""
    return verdict_detail(results)["verdict"]


def to_jsonable(results: list[CheckResult]) -> dict:
    return {
        "schema": 2,
        "checks": [
            {
                "name": r.name,
                "status": r.status.value,
                "tier": r.tier.value,
                "detail": r.detail,
                "duration_ms": r.duration_ms,
                "attempts": r.attempts,
                "evidence": r.evidence,
            }
            for r in results
        ],
        "summary": summary(results),
    }


def format_text(results: list[CheckResult]) -> str:
    counts = summary(results)
    lines = [
        f"Ultron health check: {counts['pass']} pass, {counts['fail']} fail, "
        f"{counts['warn']} warn, {counts['skip']} skip"
    ]
    for r in results:
        attempt_note = f" [attempts={r.attempts}]" if r.attempts > 1 else ""
        lines.append(f"[{r.status.value.upper()}] {r.name:<22} {r.detail}{attempt_note} ({r.duration_ms} ms)")
    return "\n".join(lines)


def format_plan(specs: list[CheckSpec] | None = None) -> str:
    specs = CHECKS if specs is None else specs
    lines = [f"Predetermined checks ({len(specs)}), in registry order:"]
    for spec in specs:
        req = ",".join(spec.requires) or "-"
        lines.append(f"{spec.name:<22} {spec.tier.value:<9} req={req:<24} "
                     f"timeout={spec.timeout_s:g}s retries={spec.retries}  {spec.description}")
    return "\n".join(lines)


def compare_results(baseline: dict, results: list[CheckResult]) -> tuple[list[str], int]:
    """Diff a previous JSON report against this run. Returns (lines, regressions)."""
    previous = {c.get("name"): c.get("status") for c in baseline.get("checks", [])}
    lines: list[str] = []
    regressions = 0
    current_names = set()
    for r in results:
        current_names.add(r.name)
        old = previous.get(r.name)
        if old is None:
            lines.append(f"NEW {r.name}: {r.status.value} (not in baseline)")
        elif old == "pass" and r.status is Status.FAIL:
            lines.append(f"REGRESSION {r.name}: pass -> fail")
            regressions += 1
        elif old == "pass" and r.status is Status.SKIP:
            lines.append(f"REGRESSION {r.name}: pass -> skip (newly undetectable)")
            regressions += 1
        elif old == "fail" and r.status is not Status.FAIL:
            lines.append(f"FIXED {r.name}: fail -> {r.status.value}")
        elif old != r.status.value:
            lines.append(f"CHANGED {r.name}: {old} -> {r.status.value}")
    for name in sorted(set(previous) - current_names):
        lines.append(f"REMOVED {name}: was {previous[name]}")
    return lines, regressions


def html_report(results: list[CheckResult]) -> str:
    counts = summary(results)
    rows = "\n".join(
        f"<tr><td>{_html_escape(r.name)}</td><td>{_html_escape(r.tier.value)}</td>"
        f"<td class=\"st-{r.status.value}\">{_html_escape(r.status.value.upper())}</td>"
        f"<td>{_html_escape(r.detail)} ({r.duration_ms} ms)</td></tr>"
        for r in results
    )
    return (
        "<!DOCTYPE html>\n<html><head><meta charset=\"utf-8\">"
        "<title>Ultron health check</title><style>"
        "body{font-family:monospace;background:#0a0f0a;color:#cfe8cf;margin:2em}"
        "table{border-collapse:collapse}td,th{border:1px solid #2a3d2a;padding:4px 10px}"
        ".st-pass{color:#6f6}.st-fail{color:#f66;font-weight:bold}"
        ".st-skip{color:#aa8}.st-warn{color:#fc3}"
        "</style></head><body>"
        "<h1>Ultron health check</h1>"
        f"<p>{counts['pass']} pass, {counts['fail']} fail, {counts['warn']} warn, "
        f"{counts['skip']} skip</p>"
        "<table><tr><th>check</th><th>tier</th><th>status</th><th>detail</th></tr>"
        f"{rows}</table></body></html>"
    )


def _detect_root(explicit: str | None) -> Path | None:
    if explicit:
        return Path(explicit)
    cwd = Path.cwd()
    if (cwd / "core").is_dir() and (cwd / "main.py").is_file():
        return cwd
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Predetermined Ultron hardware/worker health checks.")
    parser.add_argument("--root", default=None,
                        help="Jarvis checkout root (default: cwd if it looks like one)")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    parser.add_argument("--only", default=None,
                        help="comma-separated name substrings; prerequisites auto-included")
    parser.add_argument("--list", action="store_true", help="print the check plan and exit")
    parser.add_argument("--write-baseline", default=None, help="also write this run as JSON to PATH")
    parser.add_argument("--compare", default=None,
                        help="diff against a baseline JSON from --write-baseline (or --json)")
    parser.add_argument("--html", default=None, help="also write a standalone HTML report to PATH")
    args = parser.parse_args(argv)

    only = [part.strip() for part in args.only.split(",") if part.strip()] if args.only else None
    if args.list:
        print(format_plan(_select_specs(only)))
        return 0

    results = run_checks(root=_detect_root(args.root), only=only)
    print(json.dumps(to_jsonable(results), indent=2) if args.json else format_text(results))
    exit_code = summary(results)["exit_code"]

    if args.compare:
        try:
            baseline = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"compare: cannot read baseline {args.compare}: {exc!r}", file=sys.stderr)
            return 2
        lines, regressions = compare_results(baseline, results)
        print("\n".join([f"Comparison vs {args.compare}:"] + (lines or ["no changes"])))
        if regressions:
            exit_code = 1
    if args.write_baseline:
        target = Path(args.write_baseline)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(to_jsonable(results), indent=2), encoding="utf-8")
    if args.html:
        target = Path(args.html)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(html_report(results), encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
