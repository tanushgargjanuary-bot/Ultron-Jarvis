"""scripts/restart_handoff.py — the detached launcher behind an update restart.

Real installed apps (VS Code, Chrome) never restart themselves: a separate
updater process waits for the app to exit, swaps the files, and launches
the new build. Ultron ships as a portable ZIP, so there is no installer
service — this script is the portable equivalent of that separate process.
When CONFIRM is clicked, the old copy spawns this script from the NEW
folder (so it survives the old copy's exit), closes, and this script
starts the new copy's main.py with the same interpreter, the app's
arguments and the already-cleaned environment, writing one line to
logs/restart-handoff.log so a failed handoff is diagnosable afterwards
instead of silent.

Usage:
    restart_handoff.py --cwd DIR --log PATH --exe EXE --main PATH
                       [--grace SECONDS] -- [app arguments...]

Stdlib only, and deliberately free of app imports: it must work even when
the new copy's own code is exactly what is broken.
"""

from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def detached_kwargs() -> dict:
    """Popen keyword arguments that detach the child from this process."""
    if sys.platform == "win32":
        return {"creationflags": subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def append_log(log_path, line: str) -> None:
    """Append one stamped line to the handoff log; report, never raise."""
    path = Path(log_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{_stamp()} {line}\n")
    except OSError as exc:
        print(f"restart handoff: cannot write {path} ({exc})")


def launch(opts, app_args, popen=None, sleep=None):
    """Wait briefly for the old copy to close, launch the new one, log it.

    `opts` carries exe/main/cwd/log/grace. Returns the child pid and
    re-raises whatever Popen raises (after logging), so failures are
    never silent.
    """
    popen = subprocess.Popen if popen is None else popen
    sleep = time.sleep if sleep is None else sleep
    cmd = [str(opts.get("exe") or sys.executable), str(opts["main"]),
           *[str(a) for a in app_args]]
    grace = float(opts.get("grace") or 0)
    if grace > 0:
        sleep(grace)
    try:
        proc = popen(cmd, cwd=str(opts.get("cwd") or "."), **detached_kwargs())
    except Exception as exc:  # noqa: BLE001 — logged below, then re-raised
        append_log(opts.get("log") or "restart-handoff.log",
                   f"FAILED to launch {cmd}: {exc}")
        raise
    append_log(opts.get("log") or "restart-handoff.log",
               f"launched pid={proc.pid} cmd={cmd} cwd={opts.get('cwd')}")
    return proc.pid


def parse(argv):
    """Split the handoff options from the app arguments after `--`."""
    argv = list(argv)
    if "--" in argv:
        cut = argv.index("--")
        app_args, argv = argv[cut + 1:], argv[:cut]
    else:
        app_args = []
    opts = {}
    i = 0
    while i < len(argv):
        if argv[i] in ("--cwd", "--log", "--exe", "--main", "--grace") \
                and i + 1 < len(argv):
            opts[argv[i][2:]] = argv[i + 1]
            i += 2
        else:
            i += 1
    return opts, app_args


def main(argv=None) -> int:
    opts, app_args = parse(sys.argv[1:] if argv is None else argv)
    try:
        pid = launch(opts, app_args)
    except (KeyError, OSError, ValueError) as exc:
        print(f"restart handoff failed: {exc}")
        return 1
    print(f"restart handoff: launched pid={pid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
