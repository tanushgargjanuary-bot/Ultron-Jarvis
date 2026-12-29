"""Issue #179: one owner confirmation must mean exactly one execution.

restart/shutdown/toggle_wifi used to park twice — once at the outer
core.custom_gate banner, then again at the handler's own gate — so the
owner confirmed the same act twice and the first log line already said
"Confirmed" while nothing had happened. Now run_approved mints a
single-use receipt bound to the frozen tool+args digest; the handler
consumes it (via the execution context, never model args) and executes.
Without a receipt — direct/internal calls — the handler's own gate still
applies and nothing executes. These tests drive the real handler with
ACTION_MAP entries replaced by recorders, so no machine is restarted.
"""

from __future__ import annotations

import asyncio
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions import computer_settings as cs
from core import custom_gate

ROOT = Path(__file__).resolve().parents[1]
IRREVERSIBLE = ("restart", "shutdown", "toggle_wifi")


class _Recorder:
    def __init__(self):
        self.calls = []

    def fake(self, action):
        def _run():
            self.calls.append(action)
            return f"{action} done (fake)"
        return _run


class ReceiptTestCase(unittest.TestCase):
    def setUp(self):
        self.rec = _Recorder()
        patcher = patch.dict(
            cs.ACTION_MAP,
            {a: self.rec.fake(a) for a in IRREVERSIBLE})
        patcher.start()
        self.addCleanup(patcher.stop)
        pyauto = patch.object(cs, "_PYAUTOGUI", True)
        pyauto.start()
        self.addCleanup(pyauto.stop)


class DirectCallTests(ReceiptTestCase):
    def test_no_receipt_asks_once_and_executes_nothing(self):
        with patch("core.confirm.pending_title", return_value=None), \
                patch("core.confirm.request",
                      return_value="PENDING-SENTINEL") as req:
            result = cs.computer_settings({"action": "restart"})
        self.assertEqual(result, "PENDING-SENTINEL")
        self.assertEqual(self.rec.calls, [])
        self.assertEqual(req.call_count, 1)
        self.assertEqual(req.call_args.kwargs["title"], "Restart this computer")

    def test_bogus_receipt_never_executes(self):
        with patch("core.confirm.pending_title", return_value=None), \
                patch("core.confirm.request", return_value="pending"):
            cs.computer_settings({"action": "shutdown"},
                                 approval_token="deadbeef" * 6)
        self.assertEqual(self.rec.calls, [])


class ReceiptConsumptionTests(ReceiptTestCase):
    def test_valid_receipt_executes_once_with_no_second_prompt(self):
        token = custom_gate.mint_receipt(
            "computer_settings", {"action": "restart"})
        with patch("core.confirm.pending_title", return_value=None), \
                patch("core.confirm.request", return_value="pending") as req:
            result = cs.computer_settings({"action": "restart"},
                                          approval_token=token)
        self.assertEqual(self.rec.calls, ["restart"])
        self.assertEqual(req.call_count, 0)
        self.assertIn("done", result)

    def test_receipt_is_single_use_replay_blocked(self):
        token = custom_gate.mint_receipt(
            "computer_settings", {"action": "toggle_wifi"})
        with patch("core.confirm.pending_title", return_value=None), \
                patch("core.confirm.request", return_value="pending"):
            cs.computer_settings({"action": "toggle_wifi"},
                                 approval_token=token)
            cs.computer_settings({"action": "toggle_wifi"},
                                 approval_token=token)
        self.assertEqual(self.rec.calls, ["toggle_wifi"])

    def test_receipt_for_other_args_does_not_authorize(self):
        token = custom_gate.mint_receipt(
            "computer_settings", {"action": "restart"})
        with patch("core.confirm.pending_title", return_value=None), \
                patch("core.confirm.request", return_value="pending"):
            cs.computer_settings({"action": "shutdown"},
                                 approval_token=token)
        self.assertEqual(self.rec.calls, [])

    def test_expired_receipt_does_not_authorize(self):
        token = custom_gate.mint_receipt(
            "computer_settings", {"action": "restart"})
        with patch.object(custom_gate, "_RECEIPT_TTL_S", -1.0), \
                patch("core.confirm.pending_title", return_value=None), \
                patch("core.confirm.request", return_value="pending"):
            cs.computer_settings({"action": "restart"},
                                 approval_token=token)
        self.assertEqual(self.rec.calls, [])


class EndToEndGateTests(ReceiptTestCase):
    def test_one_prompt_one_execution_through_custom_gate(self):
        captured = {}

        async def handler(fc):
            # Mirrors main._execute_tool_approved's forwarding: the token
            # rides the frozen call object into the execution context.
            result = cs.computer_settings(
                dict(fc.args or {}),
                approval_token=getattr(fc, "_approval_token", None))
            return SimpleNamespace(id=fc.id, name=fc.name,
                                   response={"result": result})

        def resp(id, name, response):
            return SimpleNamespace(id=id, name=name, response=response)

        def fake_request(key, title, detail, run):
            captured["run"] = run
            captured["title"] = title
            return "awaiting confirmation"

        async def go():
            fc = SimpleNamespace(
                id="9", name="computer_settings",
                args={"action": "restart"})
            with patch("core.confirm.pending_title", return_value=None), \
                    patch("core.confirm.request", fake_request):
                out = await custom_gate.dispatch(fc, handler, None, resp)
                self.assertEqual(self.rec.calls, [])  # parked, not run
                worker = threading.Thread(
                    target=captured["run"], daemon=True)
                worker.start()
                for _ in range(200):
                    await asyncio.sleep(0.02)
                    if self.rec.calls:
                        break
                worker.join(timeout=5)
            return out

        out = asyncio.run(go())
        self.assertEqual(self.rec.calls, ["restart"])
        self.assertEqual(captured["title"],
                         "Approve action: computer_settings")
        # dispatch's own reply is the parked message (by design); the
        # execution result goes to the player surface, proven above by
        # the recorder firing exactly once after the single approval.
        self.assertIn("awaiting", out.response["result"])


class WiringSourceTests(unittest.TestCase):
    def test_token_travels_outside_model_args(self):
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn(
            '"approval_token": getattr(fc, "_approval_token", None)', main_src)
        loader_src = (ROOT / "core" / "action_loader.py").read_text(
            encoding="utf-8")
        self.assertIn('"approval_token"', loader_src)
        gate_src = (ROOT / "core" / "custom_gate.py").read_text(
            encoding="utf-8")
        self.assertIn("frozen._approval_token = mint_receipt(", gate_src)


if __name__ == "__main__":
    unittest.main()
