"""scripts/diagnose_live_key.py — ask Google about a key, without the app.

Run this on the owner's machine when Gemini Live refuses a key: it pastes the
key hidden (never as a command-line argument, never echoed), then runs the
same sanitized checks as the app's built-in probe (`core/live_probe.py`):
model listings on both API versions, a plain-text control call, minimal raw
Live handshakes, and the header-vs-query diagnostic leg. Output is safe to
copy and send back — only first4…last4 + length of the key ever appears.

Exact commands (Windows PowerShell, from the repo folder):

    cd <repo>
    .\\.venv\\Scripts\\Activate.ps1
    python scripts\\diagnose_live_key.py

Exit code 0 means at least one Live handshake reached `setupComplete`;
anything else exits 1. The full DIAG block is also appended to
`logs/live_diag.log`. If TLS errors appear under Windows PowerShell 5.1,
enable TLS 1.2 first (`[Net.ServicePointManager]::SecurityProtocol = 'Tls12'`)
and run again — that is a PowerShell default, not an app fault.
"""

from __future__ import annotations

import asyncio
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import live_probe                      # noqa: E402


def exit_code_for(summary: dict) -> int:
    """0 only when a header-presentation Live handshake succeeded."""
    return 0 if live_probe._live_ok(summary) else 1


async def _run(key: str) -> tuple[list[str], dict]:
    return await live_probe.run_probe_detailed(
        key, live_probe.PREVIEW_LIVE_MODEL, session_version="v1beta")


def main(argv=None) -> int:
    print("Gemini Live key diagnostic — the key is hidden while you paste it,")
    print("and only its first/last 4 characters + length are ever shown.")
    try:
        key = getpass.getpass("Paste Google AI Studio key (hidden): ").strip()
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled — nothing was sent anywhere.")
        return 130
    if not key:
        print("No key pasted — nothing to check.")
        return 2
    try:
        lines, summary = asyncio.run(_run(key))
    except KeyboardInterrupt:
        print("\nInterrupted — partial output may be in logs/live_diag.log.")
        return 130
    for line in lines:
        print(line)
    print()
    if exit_code_for(summary) == 0:
        print("Verdict: Live accepted this key on a minimal handshake.")
    else:
        print("Verdict: no Live handshake succeeded — read the 'reading:' line "
              "above and send this whole block back.")
    return exit_code_for(summary)


if __name__ == "__main__":
    raise SystemExit(main())
