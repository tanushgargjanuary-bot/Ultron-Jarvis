"""TEMP diagnostic (round-38 Linux stray-config hunt). DO NOT SHIP.

Imported by every Python process started in the repo root. Wraps the two
choke points that write config/api_keys.json — tool_usage's queue enqueue
(caller thread = the test that executed a tool) and config_manager's
_write_config (any settings save) — and annotates ``::error::`` the first
time each distinct stack writes while the REAL config path is live, so CI
check annotations name the stray writer. Remove after diagnosis.
"""

import sys
import traceback
from pathlib import Path

try:
    _ROOT = Path(__file__).resolve().parent
    if str(_ROOT) not in sys.path:
        sys.path.insert(0, str(_ROOT))
    from memory import config_manager as _cm
    from core import tool_usage as _tu

    _REAL = (_ROOT / "config" / "api_keys.json").resolve()
    _SEEN = set()

    def _is_real_path():
        try:
            return Path(_cm.CONFIG_FILE).resolve() == _REAL
        except Exception:
            return False

    def _stack():
        frames = []
        for frame in traceback.extract_stack(limit=18):
            name = Path(frame.filename).name
            if name.startswith("test_") or name in ("ui.py", "main.py"):
                frames.append(f"{name}:{frame.lineno}:{frame.name}")
        return " <- ".join(frames[-5:])

    def _report(kind, label):
        if not _is_real_path():
            return
        stack = _stack()
        key = (kind, stack)
        if key in _SEEN:
            return
        _SEEN.add(key)
        print(f"::error::DIAG38 {kind} {label} stack={stack[:280]}", flush=True)

    _orig_enqueue = _tu._WRITER.enqueue

    def _enqueue(name, when):
        _report("NOTE", repr(name))
        return _orig_enqueue(name, when)

    _tu._WRITER.enqueue = _enqueue

    _orig_write = _cm._write_config

    def _write(data):
        _report("WRITE", "")
        return _orig_write(data)

    _cm._write_config = _write
except Exception:
    pass  # a diagnostic must never break the run it observes
