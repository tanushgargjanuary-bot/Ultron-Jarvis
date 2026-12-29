"""core/live_probe.py — when Google refuses the key on Live, ask Google itself, in the open.

WHY THIS EXISTS

"1007 — API key not valid" from the Live API is three different failures wearing one
coat, and from a screenshot none of them can be told apart:

1. The key is refused *everywhere* (REST says so too) — a key/project problem:
   a truncated paste, a key from the wrong project, a key Google has not finished
   provisioning, or an `AQ.` Auth key whose bound service account is not entitled.
2. REST accepts the key but no Live model is listed for it — the key works, the
   project simply has no Live access (or the key is in the wrong project/mode).
3. REST accepts the key, Live models are listed, and every minimal Live handshake
   is still refused — a Live-specific refusal for this key.
4. A minimal handshake succeeds but the app's own session is refused — the key and
   transport are fine, and the difference is something the app sends in its
   session setup (tools, tuning fields, model string).

Each reading has a different fix, so this module stops guessing. It runs three
kinds of small, independent checks with the very key that was refused:

- REST model listing on **both** API versions (`v1beta`, `v1alpha`), paginated:
  status, total count, how many models list `bidiGenerateContent`, and a few of
  their names. Plus one minimal `generateContent` control call when REST accepts
  the key, to confirm plain text calls work. Answers "does Google accept this
  key at all, and does it offer this key any Live model?"
- Raw WebSocket Live handshakes the same way: the session's API version first,
  then the other; the app's model first, then one other Live model if REST listed
  one. Header auth, smallest legal setup, no SDK (the SDK's wire transformer is
  not trusted to build the diagnostic's own frame). Answers "will Google let this
  key open a Live session, on which version, with which model?"
- A header-vs-query comparison leg (diagnostic only, never production): the same
  REST listing and one Live handshake with the key in the URL instead of the
  header, URLs always redacted in output. Answers "does `AQ.` care how the key
  is presented?" — reported as a fact, never acted on automatically.

Results are `DIAG:` lines for the Activity Log (safe to copy back), a plain
reading of what they jointly mean, and an appended copy in
`logs/live_diag.log` so the evidence survives the setup panel reopening over
the log that produced it. The probe runs automatically on the first key-refusal
of each distinct pasted key, on demand from the setup screen's diagnostics
button, and standalone via `scripts/diagnose_live_key.py`.

KEY SAFETY

The key appears in exactly two places: the header (or, for the one diagnostic
leg, the query) of these outbound requests, and nowhere else. Report lines show
only the same first-four/last-four-plus-length preview the key fields already
show (`ui.py` `_key_preview_text`). Anything the server sends back is scrubbed
of the key and of credential-shaped tokens before it is logged, because a server
error message is untrusted text and this log is meant to be shared. Environment
variables are reported as present/absent only — never their values, which may
themselves be secrets or carry proxy credentials.

Nothing here may block startup or the reconnect loop: callers schedule it as a
background task/thread, every check has a timeout of at most 15 seconds, every
failure becomes one `DIAG:` line, and the loud HTTP libraries' loggers are never
allowed to emit headers into the app log. `ULTRON_LIVE_PROBE=0` turns the
automatic run off (on-demand runs still work: the owner asked for them).
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import json
import logging
import os
import re
from pathlib import Path

import httpx
import websockets

# The project's one generativelanguage.googleapis.com host literal: REST and
# Live both live on it, so it is named once here and both URLs are built from
# it, the way core/updater.py builds on core/github.py's one api.github.com
# literal. A second full-URL literal here would grow address-in-constant past
# its ceiling (tests/test_suite_assistant.py, TheCeilings; measured, not guessed).
_HOST = "generativelanguage.googleapis.com"
REST_MODELS_URL = f"https://{_HOST}/v1beta/models"

# The two Live API versions a session can be on. The probe tries the session's
# version first, then the other — "works on v1alpha, refused on v1beta" is a
# different diagnosis from "refused on both", and both have happened.
_VERSIONS = ("v1beta", "v1alpha")

_LIVE_HOST = f"wss://{_HOST}"

# The model the app session uses; callers pass the live one, this is the
# fallback for the standalone script and the setup-screen button.
PREVIEW_LIVE_MODEL = "models/gemini-3.1-flash-live-preview"

# One recv is normally all it takes: setupComplete, or the close that says no.
_RECV_TIMEOUT_S = 12.0
_REST_TIMEOUT_S = 10.0
_GENERATE_TIMEOUT_S = 15.0
# Model listing can paginate; three pages of 200 is far past any real project,
# and caps the worst-case time a refused key can spend here.
_MAX_MODEL_PAGES = 3
# How many Live-capable names a DIAG line may carry.
_MAX_LISTED_LIVE = 8

# Credential-shaped leftovers in server text. The same shapes the log scrubbers
# elsewhere use; the key itself is also replaced literally before this runs.
_CREDENTIAL_SHAPE = re.compile(
    r"AQ\.[A-Za-z0-9_\-]{10,}|AIza[A-Za-z0-9_\-]{10,}|sk-[A-Za-z0-9_\-]{10,}")


def diag_log_path() -> Path:
    """Where DIAG blocks persist: `<repo>/logs/live_diag.log` (git-ignored)."""
    return Path(__file__).resolve().parent.parent / "logs" / "live_diag.log"


def enabled() -> bool:
    """Whether the automatic probe may run. `ULTRON_LIVE_PROBE=0` opts out."""
    return os.environ.get("ULTRON_LIVE_PROBE", "1") != "0"


def fingerprint(key: str) -> str:
    """A non-secret identity for "have we probed this exact key already?".

    A hash, trimmed. It is never printed; it only stops the probe re-running
    for the same pasted key on every reconnect, while a newly pasted key is
    probed afresh.
    """
    return hashlib.sha256(str(key or "").encode("utf-8")).hexdigest()[:16]


def preview(key: str) -> str:
    """First four / last four + length — the same the key fields show, no more."""
    key = str(key or "").strip()
    if not key:
        return "(no key)"
    if len(key) < 12:
        return f"•••• · {len(key)} chars"
    return f"{key[:4]}…{key[-4:]} · {len(key)} chars"


def scrub(text: str, key: str = "") -> str:
    """Server text made safe to log: no key, no credential-shaped tokens."""
    out = str(text or "")
    if key:
        out = out.replace(key, "«key»")
    return _CREDENTIAL_SHAPE.sub("«redacted»", out)


def _one_line(text: str, limit: int = 180) -> str:
    flat = re.sub(r"\s+", " ", str(text or "")).strip()
    return flat if len(flat) <= limit else flat[:limit - 1] + "…"


def _quiet_loud_loggers() -> None:
    """HTTP libraries must never log headers/URLs into the app log.

    `httpx`/`httpcore` at DEBUG log full requests (headers included) and
    `websockets` logs handshake lines; the app's log is meant to be shared, so
    anything the probe touches is pinned to WARNING while it runs.
    `setLevel` on a named logger does not fail, so there is no guard to swallow.
    """
    for name in ("httpx", "httpcore", "google_genai", "websockets"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _error_detail(resp: httpx.Response, key: str) -> str:
    """Sanitized one-line reason from a Google error body, reason included."""
    message = ""
    reason = ""
    try:
        error = resp.json().get("error", {}) or {}
        message = str(error.get("message", "") or "")
        details = error.get("details") or []
        if details and isinstance(details[0], dict):
            reason = str(details[0].get("reason", "") or "")
    except Exception:                                                 # noqa: BLE001
        message = resp.text or ""
    text = message
    if reason and reason not in text:
        text = f"{text} ({reason})".strip()
    return _one_line(scrub(text, key))


def _is_live_capable(entry: dict) -> bool:
    """Does this models-list entry offer the Live (bidi) method?"""
    methods = entry.get("supportedGenerationMethods") or []
    if "bidiGenerateContent" in methods:
        return True
    if methods:
        return False
    return "live" in str(entry.get("name", "")).lower()


def _is_text_capable(entry: dict) -> bool:
    methods = entry.get("supportedGenerationMethods") or []
    return "generateContent" in methods


async def _fetch_listing(key: str, version: str,
                       transport: httpx.AsyncBaseTransport | None,
                       presentation: str) -> tuple[bool | None, list | None, str | None]:
    """Fetch every models page. (accepted, entries, error_line): on failure the
    entries are None and the line is already formatted; on success line is None."""
    tag = f"REST /{version}/models"
    if presentation == "query":
        tag += " [?key= diagnostic]"
    url = f"https://{_HOST}/{version}/models"
    headers = {"x-goog-api-key": key} if presentation == "header" else {}
    entries: list = []
    try:
        async with httpx.AsyncClient(
                headers=headers, timeout=_REST_TIMEOUT_S,
                transport=transport) as client:
            token = ""
            for _page in range(_MAX_MODEL_PAGES):
                params: dict[str, str] = {"pageSize": "200"}
                if presentation == "query":
                    params["key"] = key
                if token:
                    params["pageToken"] = token
                resp = await client.get(url, params=params)
                if resp.status_code != 200:
                    detail = _error_detail(resp, key)
                    line = f"{tag} → HTTP {resp.status_code} (key refused)"
                    if detail:
                        line += f": {detail}"
                    return False, None, line
                body = resp.json()
                entries.extend(entry for entry in (body.get("models") or [])
                               if isinstance(entry, dict))
                token = str(body.get("nextPageToken", "") or "")
                if not token:
                    break
    except Exception as error:                                    # noqa: BLE001
        return None, None, f"{tag} → could not ask ({type(error).__name__})"
    return True, entries, None


def _tally_entries(entries: list) -> tuple[int, list[str], str | None]:
    """(total, up to `_MAX_LISTED_LIVE` Live-capable names, first text model)."""
    live: list[str] = []
    first_text: str | None = None
    for entry in entries:
        name = str(entry.get("name", "") or "")
        if first_text is None and _is_text_capable(entry):
            first_text = name or None
        if _is_live_capable(entry) and len(live) < _MAX_LISTED_LIVE:
            live.append(name)
    return len(entries), live, first_text


async def probe_models(key: str, version: str, *,
                       transport: httpx.AsyncBaseTransport | None = None,
                       presentation: str = "header") -> tuple[bool | None, str, list[str], int, str | None]:
    """List `/<version>/models` with this key. Returns (accepted, line, live, total, first_text).

    `accepted` is True/False, or None when the check itself could not be made
    (no network, timeout) — "could not ask" must not be reported as "refused".
    `live` holds up to `_MAX_LISTED_LIVE` Live-capable model names; `first_text`
    is the first listed model offering `generateContent` (the control-call pick).
    `presentation="query"` is the diagnostic-only `?key=` variant; its URL is
    never logged.
    """
    ok, entries, error_line = await _fetch_listing(key, version, transport, presentation)
    if entries is None:
        return ok, error_line or "", [], 0, None
    total, live, first_text = _tally_entries(entries)
    tag = f"REST /{version}/models"
    if presentation == "query":
        tag += " [?key= diagnostic]"
    shown = f": {', '.join(live)}" if live else ""
    line = (f"{tag} → HTTP 200 (key accepted; {total} models, "
            f"{len(live)} Live-capable{shown})")
    return True, line, live, total, first_text


async def probe_rest(key: str, *, transport: httpx.AsyncBaseTransport | None = None,
                     url: str = REST_MODELS_URL) -> tuple[bool | None, str]:
    """Does Google's ordinary API accept this key? Returns (accepted, line).

    Kept as the single-shot check it was born as; the detailed probe uses
    `probe_models` (both versions, paginated, Live-aware) instead.
    """
    try:
        async with httpx.AsyncClient(
                headers={"x-goog-api-key": key},
                timeout=_REST_TIMEOUT_S, transport=transport) as client:
            resp = await client.get(url)
    except Exception as error:                                    # noqa: BLE001
        return None, f"REST /v1beta/models → could not ask ({type(error).__name__})"
    if resp.status_code == 200:
        return True, "REST /v1beta/models → HTTP 200 (key accepted)"
    detail = _error_detail(resp, key)
    line = f"REST /v1beta/models → HTTP {resp.status_code} (key refused)"
    if detail:
        line += f": {detail}"
    return False, line


async def probe_generate(key: str, version: str, model: str, *,
                         transport: httpx.AsyncBaseTransport | None = None) -> tuple[bool | None, str]:
    """One minimal plain-text call: does this key work for non-Live calls?

    Separates "key dead everywhere" from "key fine for text, refused on Live"
    without depending on the models listing alone.
    """
    tag = f"generateContent control ({model})"
    url = f"https://{_HOST}/{version}/{model}:generateContent"
    payload = {"contents": [{"parts": [{"text": "ping"}]}],
               "generationConfig": {"maxOutputTokens": 16}}
    try:
        async with httpx.AsyncClient(
                headers={"x-goog-api-key": key,
                         "Content-Type": "application/json"},
                timeout=_GENERATE_TIMEOUT_S, transport=transport) as client:
            resp = await client.post(url, json=payload)
    except Exception as error:                                    # noqa: BLE001
        return None, f"{tag} → could not ask ({type(error).__name__})"
    if resp.status_code == 200:
        return True, f"{tag} → HTTP 200 (plain text call works)"
    detail = _error_detail(resp, key)
    line = f"{tag} → HTTP {resp.status_code} (refused)"
    if detail:
        line += f": {detail}"
    return False, line


def _close_detail(error: Exception) -> tuple[int | None, str]:
    """(code, reason) from whatever a failed handshake/recv raised."""
    closed = getattr(error, "rcvd", None)          # websockets ConnectionClosed
    if closed is not None:
        return getattr(closed, "code", None), str(getattr(closed, "reason", "") or "")
    response = getattr(error, "response", None)    # InvalidStatus: HTTP refusal
    status = getattr(response, "status_code", None)
    if status is not None:
        return None, f"HTTP {status} at handshake"
    # asyncio.TimeoutError and friends land here.
    if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
        return None, "no reply"
    return None, str(error)


async def probe_live(key: str, version: str, model: str, *,
                     base_uri: str = _LIVE_HOST,
                     recv_timeout: float = _RECV_TIMEOUT_S,
                     presentation: str = "header") -> tuple[bool | None, str]:
    """One raw Live handshake: header auth + smallest legal setup.

    True only when the server answers `setupComplete` — the exact step the app
    session never reaches when the key is refused. False means Google closed
    the socket and the line carries its code and reason. None means the check
    itself failed (network), which is reported as such, never as a refusal.

    `presentation="query"` is the diagnostic-only variant (key in the URL, no
    header) used to learn whether presentation itself matters; the URL is
    never logged either way.
    """
    uri = (f"{base_uri}/ws/google.ai.generativelanguage.{version}"
           ".GenerativeService.BidiGenerateContent")
    headers = {}
    if presentation == "query":
        uri = f"{uri}?key={key}"
    else:
        headers = {"x-goog-api-key": key}
    setup = {"setup": {"model": model,
                       "generationConfig": {"responseModalities": ["AUDIO"]}}}
    tag = f"Live {version} handshake ({model})"
    if presentation == "query":
        tag += " [?key= diagnostic]"
    try:
        async with websockets.connect(
                uri, additional_headers=headers or None,
                open_timeout=recv_timeout, close_timeout=2) as ws:
            try:
                await ws.send(json.dumps(setup))
                for _ in range(3):
                    message = await asyncio.wait_for(ws.recv(), recv_timeout)
                    if "setupComplete" in str(message):
                        return True, f"{tag} → setupComplete (key accepted)"
                return False, f"{tag} → unexpected reply: {_one_line(scrub(str(message), key))}"
            except Exception as error:                            # noqa: BLE001
                code, reason = _close_detail(error)
                if code is None and not reason:
                    return None, f"{tag} → could not ask ({type(error).__name__})"
                where = f"closed {code}" if code is not None else "failed"
                detail = _one_line(scrub(reason, key))
                line = f"{tag} → {where}" + (f" “{detail}”" if detail else "")
                return False, line
    except Exception as error:                                    # noqa: BLE001
        if isinstance(error, (TimeoutError, asyncio.TimeoutError, OSError)):
            return None, f"{tag} → could not ask ({type(error).__name__})"
        code, reason = _close_detail(error)
        detail = _one_line(scrub(reason, key))
        if code is not None:
            return False, f"{tag} → closed {code}" + (f" “{detail}”" if detail else "")
        return False, f"{tag} → failed: {detail or type(error).__name__}"


def env_report() -> str:
    """What runs this probe, sanitized: versions and presence flags only."""
    try:
        sdk = importlib.metadata.version("google-genai")
    except Exception:                                             # noqa: BLE001
        sdk = "unknown"
    proxy = any(os.environ.get(name) for name in
                ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"))
    env_key = any(os.environ.get(name) for name in
                  ("GEMINI_API_KEY", "GOOGLE_API_KEY"))
    import sys
    py = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    return (f"env python={py} google-genai={sdk} "
            f"proxy={'present' if proxy else 'none'} "
            f"env-key={'present' if env_key else 'none'}")


def summarise(rest_ok: bool | None,
              live: dict[str, bool | None]) -> str:
    """The one line that turns three results into a next step (simple form).

    Kept for callers that only have the simple REST+handshake verdicts; the
    detailed probe uses `summarise_results`, which can also say "no Live
    models listed" and "only the query presentation worked".
    """
    refused = [v for v, ok in live.items() if ok is False]
    accepted = [v for v, ok in live.items() if ok is True]
    if rest_ok is False and not accepted:
        return ("reading: REST refused this key too — the problem is the key or "
                "its project, not Live transport. Re-copy the full key from its "
                "details page (the list view is masked).")
    if rest_ok is True and accepted and refused:
        return (f"reading: Live works on {', '.join(accepted)} but refused on "
                f"{', '.join(refused)} — version-specific. Send the DIAG block back.")
    if rest_ok is True and accepted:
        return ("reading: a raw Live handshake works with this key, so the key "
                "and transport are fine — what the app itself sends must be "
                "what the server is refusing. Send the DIAG block back.")
    if rest_ok is True and refused and not accepted:
        return ("reading: REST accepts this key but Live refuses it — Google is "
                "not letting this key open Live sessions (Live entitlement for "
                "the key/project). Send the DIAG block back.")
    return ("reading: the checks above could not settle it (a check itself "
            "failed — network?). Send the DIAG block back.")


def _reading_facts(summary: dict) -> dict:
    """The Stage-3 branch inputs, computed once, plainly."""
    live = summary.get("live") or {}
    rest = summary.get("rest") or {}
    header_ok, query_ok, header_refused = [], [], False
    for (version, model, presentation), ok in live.items():
        if ok is True and presentation == "header":
            header_ok.append(f"{version} {model}")
        elif ok is True and presentation == "query":
            query_ok.append(f"{version} {model}")
        elif ok is False and presentation == "header":
            header_refused = True
    return {
        "header_ok": header_ok,
        "query_ok": query_ok,
        "header_refused": header_refused,
        "rest_ok_versions": [v for v, r in rest.items() if r.get("ok") is True],
        "rest_refused_all": bool(rest)
            and all(r.get("ok") is False for r in rest.values()),
        "live_listed": any(r.get("live") for r in rest.values()
                           if r.get("ok") is True),
        "generate": summary.get("generate"),
    }


def _reading_minimal(facts: dict) -> str | None:
    if not facts["header_ok"]:
        return None
    return ("reading: a minimal Live handshake worked "
            f"({'; '.join(facts['header_ok'])}) — the key, transport and model "
            "are fine; what the app itself sends beyond the minimum setup "
            "must be what the server refuses. Send the DIAG block back.")


def _reading_query_only(facts: dict) -> str | None:
    if not facts["query_ok"] or not facts["header_refused"]:
        return None
    return ("reading: Live accepted this key only with the key in the URL "
            f"({'; '.join(facts['query_ok'])}), not in the header — "
            "presentation-specific. Send the DIAG block back.")


def _reading_rest_refused(facts: dict) -> str | None:
    if not facts["rest_refused_all"]:
        return None
    extra = (" A plain text call was refused too."
             if facts["generate"] is False else "")
    return ("reading: REST refused this key too — the problem is the key "
            "or its project, not Live transport. Re-copy the full key "
            "from its details page (the list view is masked), or make a "
            "fresh key in the correct project." + extra
            + " Send the DIAG block back.")


def _reading_no_live_listed(facts: dict) -> str | None:
    if not facts["rest_ok_versions"] or facts["live_listed"]:
        return None
    return ("reading: REST accepts this key, but no Live model is listed "
            "for it on any version that answered — the key/project has no "
            "Live access as Google sees it. Check the project in AI "
            "Studio (right project? billing linked?). Send the DIAG block back.")


def _reading_live_refused(facts: dict) -> str | None:
    if not (facts["rest_ok_versions"] and facts["live_listed"]
            and facts["header_refused"]):
        return None
    extra = (" A plain text call with this key works."
             if facts["generate"] is True else "")
    return ("reading: REST accepts this key and lists Live models, but "
            "every minimal Live handshake was refused — a Live-specific "
            "refusal for this key (Google-side Live entitlement)."
            + extra + " Send the DIAG block back.")


_READING_RULES = (_reading_minimal, _reading_query_only, _reading_rest_refused,
                  _reading_no_live_listed, _reading_live_refused)


def summarise_results(summary: dict) -> str:
    """The reading line for a full detailed probe, branch by branch.

    Facts only: each rule states what the answers jointly mean and nothing
    stronger. In particular "minimal handshake fine" does not claim the app's
    own session will succeed — it claims the *key and transport* are not what
    refused it, which is the narrower, provable statement.
    """
    facts = _reading_facts(summary)
    for rule in _READING_RULES:
        text = rule(facts)
        if text:
            return text
    return ("reading: the checks above could not settle it (a check itself "
            "failed — network?). Send the DIAG block back.")


def _live_ok(summary: dict) -> bool:
    """Did any header-presentation handshake reach setupComplete?"""
    return any(ok is True and p == "header"
               for (_v, _m, p), ok in (summary.get("live") or {}).items())


def append_diag_log(lines: list[str], path: Path) -> None:
    """Persist one DIAG block to `logs/live_diag.log`, best-effort, never raises.

    A failed save is *noted* (`core/failures.py`), not swallowed: losing the
    evidence silently is how the next diagnosis starts from zero again.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n\n")
    except Exception as error:                                    # noqa: BLE001
        from core import failures
        failures.note("live_probe.append_diag_log", error)


_LOG_DEFAULT = object()


async def _live_leg(key: str, model: str, order: list[str], rest: dict,
                    live_base_uri: str, lines: list[str], summary: dict) -> None:
    """Header handshakes: session version first, app model then one listed other."""
    for version in order:
        listed = rest.get(version, {}).get("live") or []
        extra = next((name for name in listed if name != model), None)
        candidates = [model] + ([extra] if extra else [])
        for candidate in candidates:
            ok, line = await probe_live(key, version, candidate,
                                        base_uri=live_base_uri)
            summary["live"][(version, candidate, "header")] = ok
            lines.append(f"DIAG: {line}")


async def _query_leg(key: str, model: str, session_version: str,
                     transport: httpx.AsyncBaseTransport | None,
                     live_base_uri: str, lines: list[str], summary: dict) -> None:
    """The diagnostic-only `?key=` comparison: one REST listing, one handshake."""
    _ok, line, _live, _total, _text = await probe_models(
        key, "v1beta", transport=transport, presentation="query")
    lines.append(f"DIAG: {line}")
    ok, line = await probe_live(key, session_version, model,
                                base_uri=live_base_uri, presentation="query")
    summary["live"][(session_version, model, "query")] = ok
    lines.append(f"DIAG: {line}")


async def run_probe_detailed(key: str, model: str, *, session_version: str = "v1beta",
                             transport: httpx.AsyncBaseTransport | None = None,
                             live_base_uri: str = _LIVE_HOST,
                             log_path: object = _LOG_DEFAULT,
                             include_query: bool = True) -> tuple[list[str], dict]:
    """All checks, structured. Returns (DIAG lines, summary dict). Never raises
    for a bad answer; the lines are safe to log and to persist.

    `transport`/`live_base_uri` exist for tests against a local server.
    `log_path` defaults to `logs/live_diag.log`; pass None to skip persisting.
    """
    _quiet_loud_loggers()
    key = str(key or "").strip()
    summary: dict = {"rest": {}, "generate": None, "live": {}}
    lines = [f"DIAG: Live key check for {preview(key)} — model {model} "
             "(safe to share; the key itself is never printed)",
             f"DIAG: {env_report()}"]
    if not key:
        lines.append("DIAG: no key is saved, so there was nothing to check.")
        return lines, summary

    order = [session_version] + [v for v in _VERSIONS if v != session_version]
    text_model: tuple[str, str] | None = None      # (version, model) for the control call
    for version in order:
        ok, line, live_models, total, first_text = await probe_models(
            key, version, transport=transport)
        summary["rest"][version] = {
            "ok": ok, "live": live_models, "total": total}
        lines.append(f"DIAG: {line}")
        if text_model is None and first_text:
            text_model = (version, first_text)

    if text_model is not None:
        ok, line = await probe_generate(key, text_model[0], text_model[1],
                                        transport=transport)
        summary["generate"] = ok
        lines.append(f"DIAG: {line}")
    elif any(r["ok"] is True for r in summary["rest"].values()):
        lines.append("DIAG: generateContent control → skipped (no text model listed)")

    await _live_leg(key, model, order, summary["rest"], live_base_uri, lines, summary)
    if include_query:
        await _query_leg(key, model, session_version, transport,
                         live_base_uri, lines, summary)

    lines.append(f"DIAG: {summarise_results(summary)}")
    path = diag_log_path() if log_path is _LOG_DEFAULT else log_path
    if path is not None:
        append_diag_log(lines, Path(path))
    return lines, summary


async def run_probe(key: str, model: str, *, session_version: str = "v1beta",
                    transport: httpx.AsyncBaseTransport | None = None,
                    live_base_uri: str = _LIVE_HOST,
                    rest_url: str = REST_MODELS_URL,
                    log_path: object = _LOG_DEFAULT) -> list[str]:
    """All three checks, as Activity-Log lines. Never raises for a bad answer.

    The session's own API version is probed first (that is the one that just
    refused the app), then the other, so a version-specific refusal reads in
    order. `transport`/`live_base_uri` exist for tests against a local server.
    `rest_url` is accepted for compatibility and unused — the detailed probe
    lists both versions itself.
    """
    lines, _summary = await run_probe_detailed(
        key, model, session_version=session_version, transport=transport,
        live_base_uri=live_base_uri, log_path=log_path)
    return lines
