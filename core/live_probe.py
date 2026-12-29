"""core/live_probe.py — when Google refuses the key on Live, ask Google itself, in the open.

WHY THIS EXISTS

"1007 — API key not valid" from the Live API is three different failures wearing one
coat, and from a screenshot none of them can be told apart:

1. The key is refused *everywhere* (REST says 401 too) — a key/project problem:
   a truncated paste, a key from the wrong project, a key Google has not finished
   provisioning, or an AQ. Auth key whose service account is not entitled.
2. REST accepts the key but every Live handshake is refused — the key is fine for
   the ordinary API and Google will not let it open a Live session.
3. A raw handshake succeeds but the app's session is refused — the key and the
   transport are fine, and the difference is something the app sends in its
   session setup (tools, tuning fields, model string).

Each reading has a different fix, so this module stops guessing. The first time a
Live session is refused *for the key* (`core/close_codes.kind(...) == "key"`), the
app runs three small, independent checks with the very key that was refused:

- REST: `GET /v1beta/models` with the `x-goog-api-key` header. Answers "does
  Google accept this key at all?"
- Live handshake on the API version the session used, and on the other one
  (`v1beta` / `v1alpha`): a raw WebSocket carrying the same header and the
  smallest legal setup. Answers "will Google let this key open a Live session,
  and does the version matter?"

The results are written to the Activity Log as `DIAG:` lines the owner can copy
and send back. From those three lines the next step is mechanical: REST refused
too means fix the key; REST fine + Live refused means it is Google-side Live
entitlement for that key; raw handshake fine means look at what the app sends.

KEY SAFETY

The key appears in exactly two places: the header of these outbound requests, and
nowhere else. Report lines show only the same first-four/last-four-plus-length
preview the key fields already show (`ui.py` `_key_preview_text`). Anything the
server sends back is scrubbed of the key and of credential-shaped tokens before
it is logged, because a server error message is untrusted text and this log is
meant to be shared.

The probe never retries in a loop, never blocks the reconnect loop (the caller
schedules it as a task), and its own failures are reported as one `DIAG:` line,
not raised. `ULTRON_LIVE_PROBE=0` turns it off.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re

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

# Credential-shaped leftovers in server text. The same shapes the log scrubbers
# elsewhere use; the key itself is also replaced literally before this runs.
_CREDENTIAL_SHAPE = re.compile(
    r"AQ\.[A-Za-z0-9_\-]{10,}|AIza[A-Za-z0-9_\-]{10,}|sk-[A-Za-z0-9_\-]{10,}")

# One recv is normally all it takes: setupComplete, or the close that says no.
_RECV_TIMEOUT_S = 12.0
_REST_TIMEOUT_S = 15.0


def enabled() -> bool:
    """Whether the probe may run. `ULTRON_LIVE_PROBE=0` opts out."""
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


async def probe_rest(key: str, *, transport: httpx.AsyncBaseTransport | None = None,
                     url: str = REST_MODELS_URL) -> tuple[bool | None, str]:
    """Does Google's ordinary API accept this key? Returns (accepted, line).

    `accepted` is True/False, or None when the check itself could not be made
    (no network, timeout) — "could not ask" must not be reported as "refused".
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
    detail = ""
    try:
        detail = str(resp.json().get("error", {}).get("message", ""))
    except Exception:                                             # noqa: BLE001
        detail = resp.text or ""
    line = f"REST /v1beta/models → HTTP {resp.status_code} (key refused)"
    if detail:
        line += f": {_one_line(scrub(detail, key))}"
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
                     recv_timeout: float = _RECV_TIMEOUT_S) -> tuple[bool | None, str]:
    """One raw Live handshake: header auth + smallest legal setup.

    True only when the server answers `setupComplete` — the exact step the app
    session never reaches when the key is refused. False means Google closed
    the socket and the line carries its code and reason. None means the check
    itself failed (network), which is reported as such, never as a refusal.
    """
    uri = (f"{base_uri}/ws/google.ai.generativelanguage.{version}"
           ".GenerativeService.BidiGenerateContent")
    setup = {"setup": {"model": model,
                       "generationConfig": {"responseModalities": ["AUDIO"]}}}
    tag = f"Live {version} handshake"
    try:
        async with websockets.connect(
                uri, additional_headers={"x-goog-api-key": key},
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


def summarise(rest_ok: bool | None,
              live: dict[str, bool | None]) -> str:
    """The one line that turns three results into a next step.

    Facts only: each branch states what the three answers jointly mean and
    nothing stronger. In particular "raw handshake fine" does not claim the
    app's own session will succeed — it claims the *key and transport* are not
    what refused it, which is the narrower, provable statement.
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


async def run_probe(key: str, model: str, *, session_version: str = "v1beta",
                    transport: httpx.AsyncBaseTransport | None = None,
                    live_base_uri: str = _LIVE_HOST,
                    rest_url: str = REST_MODELS_URL) -> list[str]:
    """All three checks, as Activity-Log lines. Never raises for a bad answer.

    The session's own API version is probed first (that is the one that just
    refused the app), then the other, so a version-specific refusal reads in
    order. `transport`/`live_base_uri` exist for tests against a local server.
    """
    key = str(key or "").strip()
    lines = [f"DIAG: Live key check for {preview(key)} — model {model} "
             "(safe to share; the key itself is never printed)"]
    if not key:
        lines.append("DIAG: no key is saved, so there was nothing to check.")
        return lines
    rest_ok, rest_line = await probe_rest(key, transport=transport, url=rest_url)
    lines.append(f"DIAG: {rest_line}")
    order = [session_version] + [v for v in _VERSIONS if v != session_version]
    live: dict[str, bool | None] = {}
    for version in order:
        ok, line = await probe_live(key, version, model, base_uri=live_base_uri)
        live[version] = ok
        lines.append(f"DIAG: {line}")
    lines.append(f"DIAG: {summarise(rest_ok, live)}")
    return lines
