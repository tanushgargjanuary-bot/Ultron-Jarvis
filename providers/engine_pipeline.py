"""Backward-compatible re-export shim for ``core.orchestrator``.

The orchestration/pipeline engine previously lived here inside ``providers/``.
It now lives in ``core/orchestrator.py`` per the target architecture; this shim
preserves existing ``from providers.engine_pipeline import ...`` callers.
"""
from __future__ import annotations

from core import orchestrator as _impl
from core.orchestrator import *  # noqa: F401, F403
from core.orchestrator import PipelineEngine, _speakable  # noqa: F401

__all__ = getattr(_impl, "__all__", [n for n in dir(_impl) if not n.startswith("_")])


def __getattr__(name: str):
    return getattr(_impl, name)
