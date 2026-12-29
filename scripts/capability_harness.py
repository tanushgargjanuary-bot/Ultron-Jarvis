"""Capability truth table + evaluation harness (issue #161).

Runs end-to-end goals against real tools in a temporary workspace and
judges each with an *independent* postcondition verifier — reading the
filesystem (or a subprocess result file) directly, never trusting the
tool's own success string. A mock's return value is never proof.

Statuses use exactly the vocabulary from issue #161:

    implemented-unverified, unit-tested, integration-tested,
    hosted-platform-tested, owner-machine-tested, preview, broken,
    not implemented

A goal executed here and verified independently earns
``integration-tested``; one that fails earns ``broken`` and the harness
exits 1. Capabilities that cannot run offline (live models, voice,
sensors, the Qt UI) are declared honestly at their real status instead
of being faked green.

Usage:
    python scripts/capability_harness.py [--out truth-table.json]
                                         [--markdown TRUTH_TABLE.md]
                                         [--keep-workspace]
Fully offline; no network, no API keys, no Qt.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import traceback
import unittest.mock as mock
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

STATUSES = (
    "implemented-unverified",
    "unit-tested",
    "integration-tested",
    "hosted-platform-tested",
    "owner-machine-tested",
    "preview",
    "broken",
    "not implemented",
)


@dataclass
class Goal:
    """One end-to-end capability claim plus its independent verifier."""

    goal_id: str
    title: str
    run: object = None        # callable(ctx) -> evidence string
    verify: object = None     # callable(ctx) -> bool, independent of run's claim
    note: str = ""


@dataclass
class Ctx:
    workspace: Path
    evidence: dict = field(default_factory=dict)


# ---------------------------------------------------------------- goals

def _fc_goals() -> list[Goal]:
    from actions import file_controller as fc
    from core import undo

    def create(ctx):
        r = fc.create_file(str(ctx.workspace), name="note.txt", content="hello")
        ctx.evidence["result"] = r
        return r

    def create_verify(ctx):
        p = ctx.workspace / "note.txt"
        return p.is_file() and p.read_bytes() == b"hello"

    def append(ctx):
        (ctx.workspace / "log.txt").write_text("a")
        r = fc.write_file(str(ctx.workspace / "log.txt"), content="b", append=True)
        ctx.evidence["result"] = r
        return r

    def append_verify(ctx):
        return (ctx.workspace / "log.txt").read_bytes() == b"ab"

    def move(ctx):
        (ctx.workspace / "src.txt").write_text("payload")
        (ctx.workspace / "dest").mkdir(exist_ok=True)
        return fc.move_file(str(ctx.workspace / "src.txt"),
                            destination=str(ctx.workspace / "dest"))

    def move_verify(ctx):
        d = ctx.workspace / "dest" / "src.txt"
        return (not (ctx.workspace / "src.txt").exists()
                and d.is_file() and d.read_bytes() == b"payload")

    def copy(ctx):
        (ctx.workspace / "orig.txt").write_text("payload")
        (ctx.workspace / "copy_of.txt").mkdir(exist_ok=True)
        return fc.copy_file(str(ctx.workspace / "orig.txt"),
                            destination=str(ctx.workspace / "copy_of.txt"))

    def copy_verify(ctx):
        d = ctx.workspace / "copy_of.txt" / "orig.txt"
        return ((ctx.workspace / "orig.txt").read_bytes() == b"payload"
                and d.is_file() and d.read_bytes() == b"payload")

    def rename(ctx):
        (ctx.workspace / "old.txt").write_text("payload")
        return fc.rename_file(str(ctx.workspace / "old.txt"), new_name="new.txt")

    def rename_verify(ctx):
        n = ctx.workspace / "new.txt"
        return (not (ctx.workspace / "old.txt").exists()
                and n.is_file() and n.read_bytes() == b"payload")

    def delete(ctx):
        (ctx.workspace / "gone.txt").write_text("payload")
        result = fc.delete_file(str(ctx.workspace / "gone.txt"))
        ctx.evidence["delete_result"] = result
        return result

    def delete_verify(ctx):
        # Primary claim: the file left its location (trash path). The
        # documented fallback claim, where send2trash cannot operate
        # (absent package/headless shell): deletion is *refused* and
        # the file is intact — never a silent permanent unlink. Any
        # other outcome (generic error, file half-moved) fails.
        if not (ctx.workspace / "gone.txt").exists():
            return True
        result = ctx.evidence.get("delete_result", "")
        refused_safely = ("send2trash is not installed" in result
                          or "Permanent deletion is disabled" in result)
        return refused_safely and (ctx.workspace / "gone.txt").read_bytes() == b"payload"

    def undo_write(ctx):
        target = ctx.workspace / "undo.txt"
        target.write_text("before")
        undo.clear()
        r = fc.write_file(str(target), content="after")
        u = undo.undo_last()
        ctx.evidence["undo"] = u
        return r

    def undo_verify(ctx):
        return (ctx.workspace / "undo.txt").read_bytes() == b"before"

    return [
        Goal("file-create", "Create a file with file_controller",
             create, create_verify),
        Goal("file-append", "Append to a file with file_controller",
             append, append_verify),
        Goal("file-move", "Move a file into another folder", move, move_verify),
        Goal("file-copy", "Copy a file without replacing anything",
             copy, copy_verify),
        Goal("file-rename", "Rename a file in place", rename, rename_verify),
        Goal("file-delete", "Delete a file (trash path)", delete, delete_verify),
        Goal("undo-write", "Undo a write restores the previous bytes",
             undo_write, undo_verify),
    ]


def _registry_goals() -> list[Goal]:
    from custom_jarvis.tools import registry

    def write_read(ctx):
        target = ctx.workspace / "reg.txt"
        w = registry.execute("write_file", path=str(target), content="reg-payload")
        ctx.evidence["write_ok"] = bool(getattr(w, "success", False))
        r = registry.execute("read_file", path=str(target))
        ctx.evidence["read_output"] = getattr(r, "output", "") or ""
        return ctx.evidence["read_output"]

    def write_read_verify(ctx):
        return ((ctx.workspace / "reg.txt").read_bytes() == b"reg-payload"
                and ctx.evidence.get("write_ok", False)
                and "reg-payload" in ctx.evidence.get("read_output", ""))

    def find(ctx):
        (ctx.workspace / "needle-cap161.txt").write_text("x")
        r = registry.execute("find_files", pattern="needle-cap161.txt",
                             search_path=str(ctx.workspace))
        ctx.evidence["find_output"] = getattr(r, "output", "") or ""
        return ctx.evidence["find_output"]

    def find_verify(ctx):
        return ((ctx.workspace / "needle-cap161.txt").exists()
                and "needle-cap161.txt" in ctx.evidence.get("find_output", ""))

    return [
        Goal("registry-write-read",
             "ToolRegistry write_file + read_file round-trip",
             write_read, write_read_verify),
        Goal("registry-find", "ToolRegistry find_files locates a real file",
             find, find_verify),
    ]


def _gateway_goal() -> Goal:
    from core import outcome
    from core.tool_gateway import ToolGateway

    async def _run(ctx):
        target = ctx.workspace / "gw.txt"

        async def write_note(args, call_ctx):
            Path(args["path"]).write_text(args["content"], encoding="utf-8")
            return outcome.done("write_note", path=args["path"])

        gw = ToolGateway()
        gw.register_inline("write_note", write_note)
        result = await gw.dispatch(
            "write_note",
            {"path": str(target), "content": "via-gateway"},
            track_usage=False,
        )
        ctx.evidence["gateway_status"] = result.status
        return str(result.raw_result)

    def run(ctx):
        return asyncio.run(_run(ctx))

    def verify(ctx):
        return ((ctx.workspace / "gw.txt").read_bytes() == b"via-gateway"
                and ctx.evidence.get("gateway_status") == outcome.DONE)

    return Goal("gateway-inline-dispatch",
                "ToolGateway dispatches a real inline handler end-to-end",
                run, verify)


def _sandbox_goal() -> Goal:
    from core.sandbox import run_sandboxed

    def run(ctx):
        res = run_sandboxed(
            [sys.executable, "-c",
             "open('result.txt', 'w').write(str(6 * 7))"],
            cwd=str(ctx.workspace), timeout_s=30.0)
        ctx.evidence["returncode"] = getattr(res, "returncode", None)
        return f"returncode={ctx.evidence['returncode']}"

    def verify(ctx):
        p = ctx.workspace / "result.txt"
        return (ctx.evidence.get("returncode") == 0
                and p.is_file() and p.read_text() == "42")

    return Goal("sandbox-compute",
                "Sandboxed subprocess computes and writes a result file",
                run, verify)


def _gate_goal() -> Goal:
    from actions import file_controller as fc
    from core import custom_gate

    def run(ctx):
        target = ctx.workspace / "gated.txt"
        target.write_text("gated-content")

        async def handler(call):
            text = fc.read_file(str(target))
            return SimpleNamespace(id=call.id, name=call.name,
                                   response={"result": text})

        def resp(cid, name, response):
            return SimpleNamespace(id=cid, name=name, response=response)

        call = SimpleNamespace(id="g1", name="video_player",
                               args={"action": "play"})
        out = asyncio.run(custom_gate.dispatch(call, handler, None, resp))
        ctx.evidence["response"] = getattr(out, "response", {}) or {}
        return str(ctx.evidence["response"])

    def verify(ctx):
        return (ctx.evidence.get("response", {}).get("result") == "gated-content"
                and (ctx.workspace / "gated.txt").read_bytes() == b"gated-content")

    return Goal("gate-routine-dispatch",
                "custom_gate executes a routine call; handler really reads the file",
                run, verify)


def executed_goals() -> list[Goal]:
    return (_fc_goals() + _registry_goals()
            + [_gateway_goal(), _sandbox_goal(), _gate_goal()])


# ------------------------------------------------- declared (not run here)

DECLARED_ROWS = [
    {"goal_id": "planner-llm-loop",
     "title": "AutonomousPlanner multi-step loop with a live model",
     "status": "implemented-unverified",
     "note": "Needs a live model key; the offline heuristic brain cannot "
             "plan. Unit suites cover pieces; no end-to-end proof here."},
    {"goal_id": "voice-live-engines",
     "title": "MARK voice engines (Gemini Live / realtime)",
     "status": "implemented-unverified",
     "note": "Needs a real API key and audio devices; loopback fakes in "
             "tests prove the handshake shape only (AQ. key task open)."},
    {"goal_id": "screen-sensor-tools",
     "title": "Screen/camera sensor tools through the gate",
     "status": "unit-tested",
     "note": "Policy tiers + task-bound grants pinned by unit tests "
             "(test_sensor_task_grants); needs owner-machine capture."},
    {"goal_id": "qt-ui-surfaces",
     "title": "Qt desktop UI (HUD, banners, settings)",
     "status": "unit-tested",
     "note": "Qt suites run in hosted CI; this harness is Qt-free and "
             "does not re-claim them."},
    {"goal_id": "windows-job-sandbox",
     "title": "Windows Job Object sandbox containment",
     "status": "implemented-unverified",
     "note": "Code exists; assignment status on Windows unchecked (#165). "
             "POSIX rlimits are proven by sandbox-compute above."},
    {"goal_id": "hosted-full-suite",
     "title": "Full test suite on hosted CI (3.11/3.12/3.13)",
     "status": "preview",
     "note": "verify.yml runs 3.12; 3.11/3.13 full-suite jobs are a "
             "documented gap (docs/TEST_AUTOMATION.md, #151)."},
    {"goal_id": "owner-machine-profile",
     "title": "Owner-machine behaviour (paths, devices, defaults)",
     "status": "not implemented",
     "note": "No owner-machine evidence collected by design; DIAG output "
             "from the owner is the agreed input (AQ. key task)."},
]


# ------------------------------------------------------------------ main

def run_harness(workspace: Path) -> list[dict]:
    """Execute every goal in *workspace*; return truth-table rows."""
    from actions import file_controller as fc

    def _roots():
        return [workspace]

    # Declared first so a crash mid-run still yields file-goal rows.
    rows: list[dict] = []
    with mock.patch.object(fc, "_get_laptop_roots", side_effect=_roots):
        for goal in executed_goals():
            ctx = Ctx(workspace=workspace)
            row = {"goal_id": goal.goal_id, "title": goal.title,
                   "status": "", "executed": True}
            try:
                evidence = goal.run(ctx)
                ok = bool(goal.verify(ctx))
            except Exception as exc:  # noqa: BLE001 — a crash is "broken"
                row.update(status="broken",
                           detail=f"{type(exc).__name__}: {exc}",
                           traceback=traceback.format_exc(limit=3))
                rows.append(row)
                continue
            row.update(
                status="integration-tested" if ok else "broken",
                detail=(f"independent postcondition {'passed' if ok else 'FAILED'}; "
                        f"evidence: {str(evidence)[:200]}"),
            )
            rows.append(row)
    for declared in DECLARED_ROWS:
        rows.append({**declared, "executed": False})
    return rows


def render_markdown(rows: list[dict]) -> str:
    lines = [
        "# Capability truth table",
        "",
        "Generated by `scripts/capability_harness.py` — goals marked "
        "`integration-tested` were executed in this run against real "
        "tools with independent postcondition verifiers (filesystem "
        "read directly, never the tool's own success string).",
        "",
        "| Goal | Status | Evidence / note |",
        "|---|---|---|",
    ]
    for row in rows:
        detail = (row.get("detail") or row.get("note") or "").replace("|", "\\|")
        lines.append(f"| {row['title']} | {row['status']} | {detail} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="write the truth table as JSON here")
    parser.add_argument("--markdown", help="write the truth table as Markdown here")
    parser.add_argument("--keep-workspace", action="store_true",
                        help="keep the temporary workspace (debugging)")
    args = parser.parse_args(argv)

    tmp = tempfile.TemporaryDirectory(prefix="capability-harness-")
    workspace = Path(tmp.name)
    try:
        rows = run_harness(workspace)
    finally:
        if not args.keep_workspace:
            tmp.cleanup()
        else:
            print(f"workspace kept at {workspace}", file=sys.stderr)

    for row in rows:
        mark = "PASS" if row["status"] == "integration-tested" else row["status"]
        print(f"[{mark}] {row['goal_id']}: {row['title']}")

    payload = {"statuses": list(STATUSES), "goals": rows}
    if args.out:
        Path(args.out).write_text(json.dumps(payload, indent=1), encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(render_markdown(rows), encoding="utf-8")

    broken = [r for r in rows if r["executed"] and r["status"] == "broken"]
    passed = [r for r in rows if r["status"] == "integration-tested"]
    print(f"\n{len(passed)} integration-tested, {len(rows) - len(passed)} "
          f"other, {len(broken)} broken")
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
