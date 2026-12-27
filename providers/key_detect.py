"""Paste-any-key onboarding: recognise which platform an API key belongs to.

One field, any key: the user pastes whatever API key they have — on a
machine with no local model and no room to download one, that is the
whole setup — and this module says which platform the key's *format*
identifies, so the setup screen can select that platform, fill its
address, and show the user what was recognised.

Honesty rules, because a wrong guess here is worse than none:

- Detection is by key format only (prefixes and shapes vendors document
  or consistently issue). No network call is made: a setup screen must
  work offline and must not spend the user's key on a probe.
- ``certain`` means a distinctive vendor prefix. ``likely`` means a
  shape strongly associated with one vendor. ``ambiguous`` means the
  shape is shared (a bare 32-hex key is issued by more than one
  service) — the caller must let the user choose, never guess.
- A recognised prefix at an implausible length is reported ``incomplete``
  (a truncated paste) and routed to the manual slot: the platform guess
  may be certain, but slotting a cut-off key as if whole would fail later
  and look like the user's fault.
- A detected platform with no preset in this build (Anthropic,
  Hugging Face) is reported as detected-but-unsupported, with the
  manual-address route named, instead of being silently treated as
  unknown or, worse, written into the wrong provider slot.
- The full key never appears in a Detection: only a masked preview.
  The caller moves the real key into the real field itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Catalog ids served by providers/llm_openai.py. Detection targets these
# ids so the setup screen can select the matching combo row by data.
_CATALOG_IDS = frozenset({
    "ollama", "lmstudio", "llamacpp", "vllm", "jan",
    "minimax", "groq", "openai", "deepseek", "mistral", "xai",
    "openrouter", "together", "cerebras", "custom",
})

# Display addresses for detected platforms. The catalog's own PRESETS win
# when importable (single source); this map is the offline fallback and
# covers the two detected-but-unsupported platforms.
_FALLBACK_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "deepseek": "https://api.deepseek.com/v1",
    "mistral": "https://api.mistral.ai/v1",
    "xai": "https://api.x.ai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "together": "https://api.together.xyz/v1",
    "cerebras": "https://api.cerebras.ai/v1",
    "minimax": "https://api.minimax.io/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "huggingface": "https://api-inference.huggingface.co/v1",
}

_HEX32 = re.compile(r"^[0-9a-fA-F]{32}$")
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")


@dataclass(frozen=True)
class Detection:
    """What a pasted key looks like. Never carries the key itself."""

    provider_id: str = ""        # catalog id, or gemini/anthropic/huggingface/elevenlabs
    label: str = ""
    kind: str = "unknown"        # gemini_live | llm | tts | unknown
    confidence: str = "unknown"  # certain | likely | ambiguous | unknown
    candidates: tuple = ()       # ((provider_id, label, kind), ...) when ambiguous
    base_url: str = ""
    reason: str = ""
    masked: str = ""
    incomplete: bool = False  # recognised prefix, implausibly short (likely truncated paste)

    @property
    def supported(self) -> bool:
        """True when this build can configure the detected platform directly."""
        return self.provider_id == "gemini" or self.provider_id in _CATALOG_IDS


def _base_url(provider_id: str) -> str:
    try:
        from .llm_openai import PRESETS

        for label, url in PRESETS.items():
            if label.casefold().replace(" ", "").replace(".", "") == provider_id:
                return url
        if provider_id == "lmstudio":
            return PRESETS.get("LM Studio", "")
        if provider_id == "llamacpp":
            return PRESETS.get("llama.cpp server", "")
    except (ImportError, AttributeError, TypeError, KeyError):
        return _FALLBACK_BASE_URLS.get(provider_id, "")
    return _FALLBACK_BASE_URLS.get(provider_id, "")


def masked_key(key: str) -> str:
    """A preview safe to show and log: first 4 and last 2 characters."""
    key = key or ""
    if len(key) < 8:
        return "••••" if key else ""
    return f"{key[:4]}…{key[-2:]}"


def _clean(raw: object) -> str:
    """The key out of whatever was pasted around it or in front of it."""
    text = str(raw or "").strip().strip("\"'").strip()
    if text[:7].casefold() == "bearer ":
        text = text[7:].strip()
    # One token: a pasted sentence or header line keeps only its key.
    return text.split()[0] if text.split() else ""


def _found(provider_id: str, label: str, kind: str, confidence: str,
           key: str, reason: str, *, incomplete: bool = False) -> Detection:
    if incomplete:
        reason = reason + "; looks truncated — re-copy the full key"
    return Detection(
        provider_id=provider_id, label=label, kind=kind,
        confidence=confidence, base_url=_base_url(provider_id),
        reason=reason, masked=masked_key(key), incomplete=incomplete,
    )


def detect_api_key(raw: object) -> Detection:
    """Identify the platform a pasted API key belongs to, by format only."""
    key = _clean(raw)
    if not key:
        return Detection(reason="Paste an API key to detect its platform.",
                         masked="")

    if key.startswith("AIza") and len(key) >= 8:
        return _found("gemini", "Google Gemini", "gemini_live", "certain", key,
                      "AIza prefix — Google API key", incomplete=len(key) < 39)
    if key.startswith("sk-ant-"):
        return _found("anthropic", "Anthropic", "llm", "certain", key,
                      "sk-ant- prefix — Anthropic API key", incomplete=len(key) < 40)
    if key.startswith("sk-or-v1-"):
        return _found("openrouter", "OpenRouter", "llm", "certain", key,
                      "sk-or-v1- prefix — OpenRouter key", incomplete=len(key) < 40)
    if key.startswith("gsk_") and len(key) >= 8:
        return _found("groq", "Groq", "llm", "certain", key,
                      "gsk_ prefix — Groq API key", incomplete=len(key) < 40)
    if key.startswith("xai-"):
        return _found("xai", "xAI (Grok)", "llm", "certain", key,
                      "xai- prefix — xAI API key", incomplete=len(key) < 32)
    if key.startswith("csk-") and len(key) >= 8:
        return _found("cerebras", "Cerebras", "llm", "certain", key,
                      "csk- prefix — Cerebras API key", incomplete=len(key) < 24)
    if key.startswith("hf_"):
        return _found("huggingface", "Hugging Face", "llm", "certain", key,
                      "hf_ prefix — Hugging Face token", incomplete=len(key) < 30)
    if key.startswith(("sk-proj-", "sk-svcacct-", "sk-admin-")):
        return _found("openai", "OpenAI", "llm", "certain", key,
                      "project/service key prefix — OpenAI", incomplete=len(key) < 32)
    if key.startswith("sk-"):
        body = key[3:]
        if _HEX32.match(body):
            return _found("deepseek", "DeepSeek", "llm", "likely", key,
                          "sk- followed by 32 hex chars — DeepSeek key shape")
        if len(key) >= 40:
            return _found("openai", "OpenAI", "llm", "likely", key,
                          "sk- long key — OpenAI key shape")
    if key.startswith("eyJ") and key.count(".") >= 2 and len(key) >= 80:
        return _found("minimax", "MiniMax", "llm", "likely", key,
                      "JWT-shaped token — MiniMax key shape")
    if _HEX64.match(key):
        return _found("together", "Together", "llm", "likely", key,
                      "64 hex chars — Together key shape")
    if _HEX32.match(key):
        return Detection(
            confidence="ambiguous",
            candidates=(
                ("mistral", "Mistral", "llm"),
                ("elevenlabs", "ElevenLabs (voice/TTS)", "tts"),
            ),
            reason="32 hex chars — issued as both LLM and voice keys; pick the platform",
            masked=masked_key(key),
        )
    return Detection(
        reason="No known key format matched — pick the platform below.",
        masked=masked_key(key),
    )


def application_plan(detection: Detection) -> dict:
    """Where a detected key belongs, as a plain dict the UI can act on.

    ``slot`` is ``gemini_api_key`` (the Live-brain field), ``provider``
    (select this catalog id and put the key in its key field), or
    ``manual`` (ambiguous, unknown, or a platform with no preset here —
    the user chooses; nothing is auto-filled from a guess).
    """
    if detection.incomplete:
        # A truncated paste must not be slotted as if it were the real key:
        # the caller shows the warning and lets the user re-copy it whole.
        return {"slot": "manual", "detection": detection}
    if detection.confidence in ("certain", "likely") and detection.supported:
        if detection.provider_id == "gemini":
            return {"slot": "gemini_api_key", "detection": detection}
        if detection.kind == "llm" and detection.provider_id in _CATALOG_IDS:
            return {"slot": "provider", "provider_id": detection.provider_id,
                    "base_url": detection.base_url, "detection": detection}
    return {"slot": "manual", "detection": detection}
