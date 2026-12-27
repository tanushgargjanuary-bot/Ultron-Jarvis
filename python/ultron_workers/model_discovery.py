"""Discover local AI models on disk and on loopback servers, and choose between them.

Why this exists
---------------
Ultron-Jarvis already has ``core/local_detector.py``: it probes six loopback
servers (Ollama, LM Studio, Jan, llama.cpp, vLLM, LocalAI) and scans Ollama
manifests plus LM Studio / Jan GGUF folders. Measured gaps in that detector,
which this module closes for the port into Jarvis:

- ``LocalModelInfo`` has no context-length field at all, so nothing can plan
  for a small-context local model before sending it a prompt (see
  ``context_manager``). This module reads GGUF metadata (including
  ``*.context_length``) and honours context hints in server listings.
- Disk scan covers only three homes. There is no Hugging Face cache, no
  generic ``~/models``, and no bounded whole-computer scan with an honest
  "truncated" report when a cap is hit.
- Nothing verifies that a found file actually loads. A truncated GGUF is
  listed as available. ``verify_model_load`` runs a tiny injectable probe.
- The ``local_models`` plugin is read-only ("cannot configure or activate").
  ``ModelSwitcher`` adds the missing switch governance: a switch applies
  between tasks, never silently mid-task.

Design rules: standard library only; no network except the fixed loopback
probe endpoints with redirects/proxies disabled and capped bodies; every
scan is bounded (file count, depth, model count) and reports truncation
instead of claiming completeness; unknown context length is reported as
unknown (0), never guessed.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import struct
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlsplit

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

MODEL_EXTENSIONS = frozenset({".gguf", ".safetensors", ".onnx", ".pth", ".pt", ".ckpt"})
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})
_MAX_HEADER_BYTES = 4 * 1024 * 1024
_MAX_KV_PAIRS = 65_536
_MAX_PROBE_BYTES = 512 * 1024
_ALLOWED_LOOPBACK_PORTS = frozenset({11434, 1234, 1337, 8080, 8000, 8088})

# (provider_id, base_url, listing path, models are OpenAI-shaped?)
DEFAULT_SERVERS: tuple[tuple[str, str, str], ...] = (
    ("ollama", "http://127.0.0.1:11434", "/api/tags"),
    ("lmstudio", "http://127.0.0.1:1234", "/v1/models"),
    ("jan", "http://127.0.0.1:1337", "/v1/models"),
    ("llamacpp", "http://127.0.0.1:8080", "/v1/models"),
    ("vllm", "http://127.0.0.1:8000", "/v1/models"),
    ("localai", "http://127.0.0.1:8088", "/v1/models"),
)

_VISION_CUES = (
    "llava", "vision", "omni", "pixtral", "internvl", "moondream", "minicpm-v",
    "bakllava", "cogvlm", "qwen-vl", "gemma3",
)
_VL_TOKEN = re.compile(r"(^|[-_])vl($|[-_0-9])")
_CODE_CUES = ("coder", "code", "starcoder", "deepseek-coder")
_PARAM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*b(?![a-z])", re.IGNORECASE)


# --------------------------------------------------------------------------
# Model record
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class LocalModel:
    """One local model found on disk or reported by a loopback server."""

    name: str
    provider_id: str
    source: str  # "server" | "disk" | "gguf" | "manifest" | "safetensors" | ...
    running: bool = False
    size_bytes: int = 0
    param_size_b: float = 0.0
    context_tokens: int = 0  # 0 = unknown; never guessed
    has_vision: bool = False
    has_code: bool = False
    tier: str = "smart"  # fast | smart | heavy | vision
    location: str = ""
    header_ok: bool = True  # False when a .gguf header/metadata failed to parse

    @property
    def model_id(self) -> str:
        return f"{self.provider_id}:{self.name}"

    @property
    def size_gb(self) -> float:
        return round(self.size_bytes / (1024 ** 3), 2) if self.size_bytes else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "source": self.source,
            "running": self.running,
            "size_bytes": self.size_bytes,
            "size_gb": self.size_gb,
            "param_size_b": self.param_size_b,
            "context_tokens": self.context_tokens,
            "has_vision": self.has_vision,
            "has_code": self.has_code,
            "tier": self.tier,
            "location": self.location,
            "header_ok": self.header_ok,
        }


def classify(name: str, size_bytes: int = 0) -> tuple[float, bool, bool, str]:
    """Estimate (params_b, vision, code, tier) from a name/size. Heuristic, labelled as such."""
    low = name.lower()
    has_vision = any(c in low for c in _VISION_CUES) or bool(_VL_TOKEN.search(low))
    has_code = any(c in low for c in _CODE_CUES)
    match = _PARAM_RE.search(name)
    params = float(match.group(1)) if match else 0.0
    if params == 0.0 and size_bytes > 0:
        gb = size_bytes / (1024 ** 3)
        params = 2.0 if gb <= 2.2 else 4.0 if gb <= 5.5 else 7.0 if gb <= 9.0 else 14.0 if gb <= 16 else 32.0
    if has_vision:
        tier = "vision"
    elif params and params <= 3.5:
        tier = "fast"
    elif params > 14.0:
        tier = "heavy"
    else:
        tier = "smart"
    return params, has_vision, has_code, tier


# --------------------------------------------------------------------------
# GGUF header parsing (bounded, fail-soft)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class GgufInfo:
    name: str = ""
    architecture: str = ""
    context_tokens: int = 0
    metadata_ok: bool = True


# GGUF value types: 0 u8, 1 i8, 2 u16, 3 i16, 4 u32, 5 i32, 6 f32, 7 bool,
# 8 string, 9 array, 10 u64, 11 i64, 12 f64
_FIXED_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_INT_FORMATS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 10: "<Q", 11: "<q"}


def _read_string(buf: bytes, off: int) -> tuple[str, int]:
    if off + 8 > len(buf):
        raise ValueError("truncated string length")
    (length,) = struct.unpack_from("<Q", buf, off)
    off += 8
    if length > len(buf) - off or length > 1_000_000:
        raise ValueError("string length out of bounds")
    return buf[off:off + length].decode("utf-8", "replace"), off + length


def _read_value(buf: bytes, off: int, vtype: int, depth: int = 0) -> tuple[Any, int]:
    if depth > 32:
        raise ValueError("metadata nesting too deep")
    if vtype == 8:  # string
        return _read_string(buf, off)
    if vtype == 9:  # array: u32 elem type + u64 count + elements
        if off + 12 > len(buf):
            raise ValueError("truncated array header")
        etype, = struct.unpack_from("<I", buf, off)
        count, = struct.unpack_from("<Q", buf, off + 4)
        off += 12
        if count > 100_000:
            raise ValueError("array too large")
        values: list[Any] = []
        for _ in range(count):
            value, off = _read_value(buf, off, etype, depth + 1)
            values.append(value)
        return values, off
    size = _FIXED_SIZES.get(vtype)
    if size is None or off + size > len(buf):
        raise ValueError("truncated fixed value")
    if vtype in _INT_FORMATS:
        return struct.unpack_from(_INT_FORMATS[vtype], buf, off)[0], off + size
    if vtype == 6:
        return struct.unpack_from("<f", buf, off)[0], off + size
    if vtype == 12:
        return struct.unpack_from("<d", buf, off)[0], off + size
    return buf[off], off + size  # bool / u8 payloads


def parse_gguf_bytes(buf: bytes) -> GgufInfo | None:
    """Parse the GGUF header + metadata prefix in ``buf``. None if not GGUF at all."""
    if len(buf) < 24 or buf[:4] != b"GGUF":
        return None
    try:
        _version, _tensors, kv_count = struct.unpack_from("<IQQ", buf, 4)
    except struct.error:
        return None
    kv_total = int(kv_count)
    kv_count = min(kv_total, _MAX_KV_PAIRS)
    info_name, info_arch, ctx = "", "", 0
    off = 24
    ok = True
    for _ in range(kv_count):
        try:
            key, off = _read_string(buf, off)
            if off + 4 > len(buf):
                raise ValueError("truncated value type")
            vtype, = struct.unpack_from("<I", buf, off)
            off += 4
            value, off = _read_value(buf, off, vtype)
        except (ValueError, struct.error):
            ok = False
            break
        if key == "general.name" and isinstance(value, str):
            info_name = value[:160]
        elif key == "general.architecture" and isinstance(value, str):
            info_arch = value[:80]
        elif key.endswith("context_length") and isinstance(value, int) and value > 0:
            ctx = int(value)
    else:
        if kv_total > kv_count:
            ok = False  # stopped at the pair cap with claimed pairs unread
    return GgufInfo(name=info_name, architecture=info_arch, context_tokens=ctx, metadata_ok=ok)


def read_gguf_info(path: Path, max_bytes: int = _MAX_HEADER_BYTES) -> GgufInfo | None:
    """Read the bounded GGUF prefix of ``path``; None when the file is not GGUF/readable."""
    try:
        with open(path, "rb") as handle:
            return parse_gguf_bytes(handle.read(max_bytes))
    except OSError:
        return None


# --------------------------------------------------------------------------
# Disk discovery
# --------------------------------------------------------------------------

@dataclass
class ScanResult:
    models: list[LocalModel] = field(default_factory=list)
    scanned_files: int = 0
    truncated: bool = False
    roots_scanned: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "models": [m.to_dict() for m in self.models],
            "scanned_files": self.scanned_files,
            "truncated": self.truncated,
            "roots_scanned": self.roots_scanned,
            "errors": self.errors[:20],
        }


def default_disk_roots(home: Path | None = None) -> list[tuple[Path, str]]:
    """Known local-model homes, in priority order. Missing roots are skipped by the scan."""
    home = home or Path.home()
    env = os.environ
    roots: list[tuple[Path, str]] = []
    ollama_models = env.get("OLLAMA_MODELS")
    if ollama_models:
        roots.append((Path(ollama_models), "ollama"))
    roots += [
        (home / ".ollama" / "models", "ollama"),
        (home / ".lmstudio" / "models", "lmstudio"),
        (home / ".cache" / "lm-studio" / "models", "lmstudio"),
        (home / ".jan" / "models", "jan"),
        (home / ".cache" / "huggingface" / "hub", "huggingface"),
        (home / "models", "generic"),
    ]
    if env.get("HF_HOME"):
        roots.append((Path(env["HF_HOME"]) / "hub", "huggingface"))
    if env.get("APPDATA"):
        roots.append((Path(env["APPDATA"]) / "Jan" / "models", "jan"))
        roots.append((Path(env["APPDATA"]) / "LM Studio" / "models", "lmstudio"))
    if env.get("LOCALAPPDATA"):
        roots.append((Path(env["LOCALAPPDATA"]) / "Ollama" / "models", "ollama"))
    return roots


def _parse_ollama_manifest(path: Path, base: Path) -> tuple[str, int]:
    rel = path.relative_to(base)
    parts = rel.parts
    if len(parts) >= 4 and parts[0] == "registry.ollama.ai" and parts[1] == "library":
        name = f"{parts[2]}:{parts[3]}"
    elif len(parts) == 2:
        name = f"{parts[0]}:{parts[1]}"
    elif len(parts) >= 3:
        name = f"{'/'.join(parts[1:-1])}:{parts[-1]}"
    else:
        name = parts[0] if parts else ""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("ollama manifest must be a JSON object")
    layers = data.get("layers", [])
    if not isinstance(layers, list):
        raise ValueError("ollama manifest layers must be a list")
    total = 0
    for layer in layers:
        if not isinstance(layer, dict):
            continue
        if "model" not in str(layer.get("mediaType", "")).lower():
            continue
        try:
            total += max(0, int(layer.get("size", 0) or 0))
        except (TypeError, ValueError):
            continue
    return name, total


def scan_disk_models(
    extra_roots: Iterable[Path] = (),
    *,
    home: Path | None = None,
    max_files: int = 50_000,
    max_models: int = 256,
    max_depth: int = 8,
) -> ScanResult:
    """Bounded scan of known model homes plus optional extra roots (e.g. a whole drive).

    Whole-computer scanning is the caller's explicit choice via ``extra_roots``;
    caps keep it finite and ``truncated`` says honestly when a cap stopped the
    scan before every root was exhausted. Symlinks are never followed.
    """
    result = ScanResult()
    seen_paths: set[str] = set()
    seen_names: set[tuple[str, str]] = set()

    def add(model: LocalModel) -> None:
        key = (model.provider_id, model.name)
        if key in seen_names or len(result.models) >= max_models:
            return
        seen_names.add(key)
        result.models.append(model)

    def scan_root(root: Path, provider: str) -> None:
        if result.scanned_files >= max_files or len(result.models) >= max_models:
            result.truncated = True
            return
        if not root.is_dir():
            return
        result.roots_scanned.append(str(root))
        # Ollama manifests: name + size without starting Ollama.
        manifests = root / "manifests"
        if provider == "ollama" and manifests.is_dir():
            for path in manifests.rglob("*"):
                if len(result.models) >= max_models:
                    result.truncated = True
                    return
                result.scanned_files += 1
                if result.scanned_files >= max_files:
                    result.truncated = True
                    return
                if not path.is_file() or path.is_symlink():
                    continue
                try:
                    name, size = _parse_ollama_manifest(path, manifests)
                except (OSError, ValueError, TypeError):
                    continue
                params, vision, code, tier = classify(name, size)
                add(LocalModel(name=name, provider_id="ollama", source="manifest",
                               size_bytes=size, param_size_b=params, has_vision=vision,
                               has_code=code, tier=tier, location=str(path.parent)))
        # Weight files, breadth-first with a depth cap.
        stack: deque[tuple[Path, int]] = deque([(root, 0)])
        while stack:
            if result.scanned_files >= max_files or len(result.models) >= max_models:
                result.truncated = True
                return
            folder, depth = stack.popleft()
            try:
                entries = sorted(folder.iterdir(), key=lambda p: p.name)
            except OSError:
                result.errors.append(f"unreadable: {folder}")
                continue
            for entry in entries:
                if result.scanned_files >= max_files:
                    result.truncated = True
                    return
                result.scanned_files += 1
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    if depth < max_depth and entry.name not in _SKIP_DIRS:
                        stack.append((entry, depth + 1))
                    continue
                if not entry.is_file():
                    continue  # FIFOs/sockets/devices must never block the scan
                if entry.suffix.lower() not in MODEL_EXTENSIONS:
                    continue
                key_path = str(entry)
                if key_path in seen_paths:
                    continue
                seen_paths.add(key_path)
                try:
                    size = entry.stat().st_size
                except OSError:
                    continue
                name = entry.stem[:160]
                header_ok = True
                ctx = 0
                source = entry.suffix.lower().lstrip(".")
                if entry.suffix.lower() == ".gguf":
                    info = read_gguf_info(entry)
                    if info is None or not info.metadata_ok:
                        header_ok = False
                    else:
                        ctx = info.context_tokens
                        if info.name:
                            name = info.name[:160]
                params, vision, code, tier = classify(name, size)
                add(LocalModel(name=name, provider_id=provider, source=source,
                               size_bytes=size, param_size_b=params, context_tokens=ctx,
                               has_vision=vision, has_code=code, tier=tier,
                               location=str(entry.parent), header_ok=header_ok))

    for root, provider in default_disk_roots(home):
        scan_root(root, provider)
    for root in extra_roots:
        scan_root(Path(root), "generic")
    return result


# --------------------------------------------------------------------------
# Loopback server probing (pure parsers + guarded fetch)
# --------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _loopback_ok(url: str) -> bool:
    try:
        parsed = urlsplit(str(url))
        address = ipaddress.ip_address(parsed.hostname or "")
        return (
            parsed.scheme == "http"
            and address.is_loopback
            and parsed.port in _ALLOWED_LOOPBACK_PORTS
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


def _default_fetcher(url: str, timeout: float = 0.5) -> dict[str, Any] | None:
    if not _loopback_ok(url):
        return None
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                 "User-Agent": "Ultron-ModelDiscovery/1.0"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(req, timeout=max(0.05, min(float(timeout), 0.5))) as resp:
            if resp.status != 200:
                return None
            body = resp.read(_MAX_PROBE_BYTES + 1)
            if len(body) > _MAX_PROBE_BYTES:
                return None
            value = json.loads(body.decode("utf-8", "replace"))
            return value if isinstance(value, dict) else None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def parse_ollama_tags(data: Any, base_url: str) -> list[LocalModel]:
    """Parse Ollama ``/api/tags`` JSON. Context length is not in this payload: stays unknown."""
    if not isinstance(data, dict) or not isinstance(data.get("models"), list):
        return []
    out: list[LocalModel] = []
    for item in data["models"][:256]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:160]
        if not name:
            continue
        try:
            size = max(0, int(item.get("size", 0) or 0))
        except (TypeError, ValueError):
            size = 0
        params, vision, code, tier = classify(name, size)
        out.append(LocalModel(name=name, provider_id="ollama", source="server", running=True,
                              size_bytes=size, param_size_b=params, has_vision=vision,
                              has_code=code, tier=tier, location=base_url))
    return out


def _context_hint(item: dict[str, Any]) -> int:
    for key in ("max_context_length", "context_length", "max_model_len", "context_tokens"):
        value = item.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        try:
            ivalue = int(value)
        except (OverflowError, ValueError):
            continue  # inf/nan hints are garbage, never a crash
        if ivalue > 0:
            return ivalue
    return 0


def parse_openai_models(provider_id: str, data: Any, base_url: str) -> list[LocalModel]:
    """Parse an OpenAI-shaped ``/v1/models`` payload, keeping any context hints servers expose."""
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return []
    out: list[LocalModel] = []
    for item in data["data"][:256]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("id") or item.get("name") or "").strip()[:160]
        if not name:
            continue
        params, vision, code, tier = classify(name)
        out.append(LocalModel(name=name, provider_id=provider_id, source="server", running=True,
                              param_size_b=params, context_tokens=_context_hint(item),
                              has_vision=vision, has_code=code, tier=tier, location=base_url))
    return out


Fetcher = Callable[[str], Optional[dict[str, Any]]]


def probe_local_servers(
    fetcher: Fetcher | None = None,
    servers: tuple[tuple[str, str, str], ...] = DEFAULT_SERVERS,
) -> list[LocalModel]:
    """Ask each known loopback server what it serves. ``fetcher`` is injectable for tests.

    With the default fetcher the loopback probes run concurrently (each
    is independent and timeout-bounded): six dead-but-accepting endpoints
    cost ~one timeout, not six. An injected fetcher keeps the original
    sequential call order, so test doubles see identical behaviour.
    Result order always follows ``servers`` order either way."""
    fetch = fetcher or _default_fetcher
    targets = [(provider_id, base, f"{base}{listing}")
               for provider_id, base, listing in servers
               if _loopback_ok(f"{base}{listing}")]
    if not targets:
        return []

    def guarded(url: str):
        try:
            return fetch(url)
        except Exception:  # a probe must never raise into the caller
            return None

    if fetcher is None:
        with ThreadPoolExecutor(max_workers=min(6, len(targets))) as pool:
            datas = list(pool.map(guarded, [url for _p, _b, url in targets]))
    else:
        datas = [guarded(url) for _p, _b, url in targets]
    found: list[LocalModel] = []
    for (provider_id, base, _url), data in zip(targets, datas, strict=False):
        if not data:
            continue
        if provider_id == "ollama":
            found.extend(parse_ollama_tags(data, f"{base}/v1"))
        else:
            found.extend(parse_openai_models(provider_id, data, f"{base}/v1"))
    return found[:256]


def merge_models(*groups: Iterable[LocalModel]) -> list[LocalModel]:
    """Merge server + disk lists: server entries win on name match, disk fills the rest."""
    merged: dict[tuple[str, str], LocalModel] = {}
    order: list[tuple[str, str]] = []
    for group in groups:
        for model in group:
            key = (model.provider_id, model.name)
            if key not in merged:
                order.append(key)
                merged[key] = model
            elif model.running and not merged[key].running:
                merged[key] = model
    return [merged[key] for key in order]


# --------------------------------------------------------------------------
# Selection, verification, switching
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Requirements:
    min_context_tokens: int = 0
    need_vision: bool = False
    need_code: bool = False
    max_size_gb: float = 0.0  # 0 = no cap
    prefer_running: bool = True


@dataclass(frozen=True)
class ScoredModel:
    model: LocalModel
    score: float
    reasons: tuple[str, ...]


def select_models(models: Iterable[LocalModel], req: Requirements | None = None) -> list[ScoredModel]:
    """Rank models against hard needs. Unknown context never counts as meeting a minimum."""
    req = req or Requirements()
    scored: list[ScoredModel] = []
    for model in models:
        if req.need_vision and not model.has_vision:
            continue
        if req.need_code and not model.has_code:
            continue
        if req.max_size_gb > 0 and model.size_bytes and model.size_bytes / (1024 ** 3) > req.max_size_gb:
            continue
        if not model.header_ok:
            continue
        score = 0.0
        reasons: list[str] = []
        if model.running:
            score += 30.0
            reasons.append("already running")
        elif req.prefer_running:
            reasons.append("not running (would need to load)")
        if req.min_context_tokens > 0:
            if model.context_tokens >= req.min_context_tokens:
                score += 30.0
                reasons.append(f"context {model.context_tokens} meets minimum {req.min_context_tokens}")
            elif model.context_tokens > 0:
                score -= 10.0
                reasons.append(f"context {model.context_tokens} below minimum {req.min_context_tokens}")
            else:
                score -= 15.0
                reasons.append("context unknown: cannot confirm it fits")
        elif model.context_tokens:
            score += min(10.0, model.context_tokens / 8192.0)
            reasons.append(f"context {model.context_tokens}")
        if model.size_bytes:
            score -= min(10.0, model.size_gb)
            reasons.append(f"size {model.size_gb:g} GB")
        if model.has_vision:
            reasons.append("vision heuristics match")
        if model.has_code:
            reasons.append("code heuristics match")
        scored.append(ScoredModel(model=model, score=round(score, 2), reasons=tuple(reasons)))
    scored.sort(key=lambda s: (-s.score, s.model.provider_id, s.model.name))
    return scored


def best_model(models: Iterable[LocalModel], req: Requirements | None = None) -> ScoredModel | None:
    ranked = select_models(models, req)
    return ranked[0] if ranked else None


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    detail: str


def verify_model_load(
    model: LocalModel,
    runner: Callable[[LocalModel, str], str],
    prompt: str = "Reply with OK.",
) -> VerifyResult:
    """Ask a model one tiny question through an injected runner; a found file is not proof it loads."""
    if not model.header_ok:
        return VerifyResult(False, "file header failed to parse; treated as corrupt/truncated")
    try:
        reply = runner(model, prompt)
    except Exception as exc:  # runner failures are data, not crashes
        return VerifyResult(False, f"runner failed: {type(exc).__name__}: {exc}")
    if reply and str(reply).strip():
        return VerifyResult(True, "runner answered the probe prompt")
    return VerifyResult(False, "runner returned an empty answer")


@dataclass(frozen=True)
class SwitchDecision:
    applied_now: bool
    target_id: str
    reason: str


class ModelSwitcher:
    """Switch governance: changes apply between tasks, never silently mid-task.

    Jarvis's router already applies per-request provider changes on the next
    request; long-running tasks (computer use, multi-step jobs) additionally
    pin the model for the task's duration. An explicit ``emergency=True``
    switch mid-task is honoured but recorded as an override.
    """

    def __init__(self, current_id: str = "") -> None:
        self._current_id = current_id
        self._in_task = False
        self._pending_id: str | None = None
        self.history: list[dict[str, Any]] = []

    @property
    def current_id(self) -> str:
        return self._current_id

    @property
    def in_task(self) -> bool:
        return self._in_task

    @property
    def pending_id(self) -> str | None:
        return self._pending_id

    def begin_task(self, model_id: str | None = None) -> None:
        if self._in_task:
            raise RuntimeError("a task is already in progress")
        if model_id:
            self._current_id = model_id
        self._in_task = True

    def end_task(self) -> str | None:
        """End the task and apply any pending switch. Returns the new model id, if any."""
        self._in_task = False
        if self._pending_id:
            applied = self._pending_id
            self._current_id = applied
            self._pending_id = None
            self.history.append({"event": "switch_applied_at_task_end", "model_id": applied})
            return applied
        return None

    def request_switch(self, target_id: str, *, emergency: bool = False, reason: str = "") -> SwitchDecision:
        if not target_id:
            raise ValueError("target_id must not be empty")
        if self._in_task and not emergency:
            self._pending_id = target_id
            self.history.append({"event": "switch_deferred", "model_id": target_id, "reason": reason})
            return SwitchDecision(False, target_id, "deferred until task end")
        self._current_id = target_id
        self._pending_id = None
        event = "switch_emergency_override" if (self._in_task and emergency) else "switch_applied"
        self.history.append({"event": event, "model_id": target_id, "reason": reason})
        return SwitchDecision(True, target_id, reason or event)
