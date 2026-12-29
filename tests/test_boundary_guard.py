"""Regression tests for the boundary guard in core/custom_gate.py (#178, #177).

core/policy.py is a protected referee file (AGENTS.md) and is NOT edited by
the fix this suite covers: policy.decide alone still returns the old
missing-action verdict (asserted in CentralPolicyLimitationTests, so the day
the owner applies docs/engineering/POLICY_PATCH_PROPOSAL.md through
core/self_change.py, that test fails loudly and must be updated on purpose).
What is proven here is the runtime closure: through the real conversational
dispatch (core.custom_gate.dispatch / dispatch_batch, the path both voice
engines use), the previously waved-through calls no longer reach a handler
before a human confirmation, confirmed calls run exactly once with the
frozen arguments, and cancelled ones never run at all.

Also covers actions/file_controller.py refusing a Windows Startup copy
destination outright (defense in depth behind the copy guard).
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from actions import file_controller
from core import custom_gate, policy


class _Harness:
    """One fake conversational dispatch, with confirmations captured."""

    def setUp(self):
        policy.set_workspace_roots([])
        self.addCleanup(policy.set_workspace_roots, [])
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name) / "ws"
        self.outside = Path(self._tmp.name) / "outside"
        self.ws.mkdir()
        self.outside.mkdir()

    def _dispatch(self, name, args, approve=False):
        executed = []
        captured = {}

        async def handler(fc):
            executed.append((fc.name, dict(fc.args or {})))
            return SimpleNamespace(
                id=fc.id, name=fc.name, response={"result": "ran"})

        def fake_request(key, title, detail, run):
            captured["run"] = run
            captured["detail"] = detail
            return "awaiting confirmation"

        async def go():
            fc = SimpleNamespace(id="1", name=name, args=args)
            with patch("core.confirm.pending_title", return_value=None), \
                    patch("core.confirm.request", fake_request):
                out = await custom_gate.dispatch(fc, handler, None, _resp)
            if approve and "run" in captured:
                import threading

                worker = threading.Thread(
                    target=captured["run"], daemon=True)
                worker.start()
                for _ in range(200):
                    await asyncio.sleep(0.02)
                    if executed:
                        break
                worker.join(timeout=5)
            return out

        out = asyncio.run(go())
        return out.response["result"], executed, captured


def _resp(id, name, response):
    return SimpleNamespace(id=id, name=name, response=response)


class FileProcessorGuardTests(_Harness, unittest.TestCase):
    def test_run_does_not_execute_before_confirmation(self):
        result, executed, captured = self._dispatch(
            "file_processor",
            {"action": "run", "file_path": str(self.outside / "hello.py")})
        self.assertEqual(executed, [])
        self.assertIn("run", captured)
        self.assertIn("awaiting", result)

    def test_run_executes_exactly_once_after_confirmation(self):
        args = {"action": "run", "file_path": str(self.outside / "hello.py")}
        _result, executed, _captured = self._dispatch(
            "file_processor", args, approve=True)
        self.assertEqual(executed, [("file_processor", args)])

    def test_run_guarded_even_inside_workspace(self):
        policy.set_workspace_roots([self.ws])
        _result, executed, captured = self._dispatch(
            "file_processor",
            {"action": "run", "file_path": str(self.ws / "hello.py")})
        self.assertEqual(executed, [])
        self.assertIn("run", captured)

    def test_convert_guarded_outside_allowed_inside(self):
        _r, executed, captured = self._dispatch(
            "file_processor",
            {"action": "convert", "file_path": str(self.outside / "a.png")})
        self.assertEqual(executed, [])
        self.assertIn("run", captured)

        policy.set_workspace_roots([self.ws])
        _r, executed, captured = self._dispatch(
            "file_processor",
            {"action": "convert", "file_path": str(self.ws / "a.png")})
        self.assertEqual(len(executed), 1)
        self.assertNotIn("run", captured)

    def test_summarize_save_default_guarded_outside_save_off_allowed(self):
        _r, executed, _c = self._dispatch(
            "file_processor",
            {"action": "summarize",
             "file_path": str(self.outside / "doc.pdf")})
        self.assertEqual(executed, [])

        _r, executed, _c = self._dispatch(
            "file_processor",
            {"action": "summarize", "save": False,
             "file_path": str(self.outside / "doc.pdf")})
        self.assertEqual(len(executed), 1)

    def test_pure_reads_still_run(self):
        for action in ("info", "word_count", "stats", "validate", "list",
                       "explain", "review", "test"):
            with self.subTest(action=action):
                _r, executed, captured = self._dispatch(
                    "file_processor",
                    {"action": action,
                     "file_path": str(self.outside / "f.bin")})
                self.assertEqual(len(executed), 1)
                self.assertNotIn("run", captured)

    def test_unknown_and_empty_actions_fail_closed(self):
        for args in ({"action": "frobnicate",
                      "file_path": str(self.outside / "f.bin")},
                     {"file_path": str(self.outside / "f.bin")}):
            with self.subTest(args=args):
                _r, executed, captured = self._dispatch(
                    "file_processor", args)
                self.assertEqual(executed, [])
                self.assertIn("run", captured)
        policy.set_workspace_roots([self.ws])
        _r, executed, _c = self._dispatch(
            "file_processor",
            {"action": "frobnicate", "file_path": str(self.ws / "f.bin")})
        self.assertEqual(executed, [])

    def test_missing_source_left_to_handler_except_execution(self):
        # `run` is guarded whatever the arguments (execution is execution).
        _r, executed, captured = self._dispatch(
            "file_processor", {"action": "run"})
        self.assertEqual(executed, [])
        self.assertIn("run", captured)
        # Other write actions without a source pass through: the real
        # handler refuses a missing path before any side effect, so the
        # guard does not manufacture a confirmation for a no-op.
        _r, executed, captured = self._dispatch(
            "file_processor", {"action": "convert"})
        self.assertEqual(len(executed), 1)
        self.assertNotIn("run", captured)


class DesktopGuardTests(_Harness, unittest.TestCase):
    def test_clean_organize_and_wallpaper_url_are_guarded(self):
        for action in ("clean", "organize", "wallpaper_url", "frobnicate"):
            with self.subTest(action=action):
                _r, executed, captured = self._dispatch(
                    "desktop_control", {"action": action})
                self.assertEqual(executed, [])
                self.assertIn("run", captured)

    def test_desktop_reads_and_wallpaper_still_run(self):
        for action in ("list", "stats", "current_wallpaper", "wallpaper"):
            with self.subTest(action=action):
                _r, executed, captured = self._dispatch(
                    "desktop_control", {"action": action})
                self.assertEqual(len(executed), 1)
                self.assertNotIn("run", captured)


class CopyGuardTests(_Harness, unittest.TestCase):
    def test_copy_outside_workspace_guarded_inside_allowed(self):
        policy.set_workspace_roots([self.ws])
        _r, executed, captured = self._dispatch(
            "file_controller",
            {"action": "copy", "path": "a.txt",
             "destination": str(self.outside / "a.txt")})
        self.assertEqual(executed, [])
        self.assertIn("run", captured)
        self.assertIn("outside the approved workspace", captured["detail"])

        _r, executed, captured = self._dispatch(
            "file_controller",
            {"action": "copy", "path": "a.txt",
             "destination": str(self.ws / "a.txt")})
        self.assertEqual(len(executed), 1)
        self.assertNotIn("run", captured)

    def test_destination_shortcuts_resolve_like_the_handler(self):
        home = Path.home()
        self.assertEqual(
            custom_gate._resolved_destination("desktop/notes/a.txt"),
            home / "Desktop" / "notes" / "a.txt")
        self.assertEqual(
            custom_gate._resolved_destination("home/a.txt"),
            home / "a.txt")
        self.assertEqual(
            custom_gate._resolved_destination("plain/relative.txt"),
            Path("plain/relative.txt"))

    def test_copy_without_destination_passes_to_handler_refusal(self):
        _r, executed, captured = self._dispatch(
            "file_controller", {"action": "copy", "path": "a.txt"})
        self.assertEqual(len(executed), 1)
        self.assertNotIn("run", captured)


class BatchAtomicityTests(_Harness, unittest.TestCase):
    def test_batch_with_run_blocks_routine_sibling(self):
        calls = [
            SimpleNamespace(id="1", name="file_processor", args={
                "action": "run",
                "file_path": str(self.outside / "hello.py")}),
            SimpleNamespace(id="2", name="computer_control",
                            args={"action": "click"}),
        ]
        executed = []

        async def handler(fc):
            executed.append(fc.name)
            return SimpleNamespace(
                id=fc.id, name=fc.name, response={"result": "ran"})

        with patch("core.confirm.pending_title", return_value=None), \
                patch("core.confirm.request",
                      return_value="awaiting confirmation"):
            out = asyncio.run(
                custom_gate.dispatch_batch(calls, handler, None, _resp))
        self.assertEqual(executed, [])
        self.assertIn("awaiting", out[0].response["result"])
        self.assertIn("Another call in this turn requires user confirmation",
                      out[1].response["result"])


class CentralPolicyLimitationTests(unittest.TestCase):
    def test_policy_alone_still_shows_old_verdict_until_owner_patch(self):
        # core/policy.py is protected; the owner applies
        # docs/engineering/POLICY_PATCH_PROPOSAL.md via core/self_change.py.
        # When that lands, this assertion must be updated deliberately.
        decision = policy.decide(
            "file_processor", {"action": "run", "file_path": "x.py"})
        self.assertTrue(decision.allow)
        self.assertIn("run", str(custom_gate._decide(
            "file_processor", {"action": "run", "file_path": "x.py"})))


class StartupDestinationTests(unittest.TestCase):
    def test_startup_folder_is_sensitive_on_any_platform(self):
        target = (Path.home() / "AppData/Roaming/Microsoft/Windows"
                  / "Start Menu/Programs/Startup" / "evil.bat")
        self.assertTrue(file_controller._is_sensitive(target))
        with patch.object(file_controller, "_SAFE_ROOTS", [Path.home()]):
            self.assertFalse(file_controller._is_safe_path(target))

    def test_copy_into_startup_creates_nothing(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            src = Path(tmp) / "payload.bat"
            src.write_text("echo hi\n", encoding="utf-8")
            startup = (Path(tmp) / "AppData/Roaming/Microsoft/Windows"
                       / "Start Menu/Programs/Startup")
            # Point the sensitive check at a Startup-shaped tree by using a
            # home-relative destination string instead of the temp tree:
            result = file_controller.copy_file(
                str(src),
                destination=(
                    "AppData/Roaming/Microsoft/Windows/Start Menu"
                    "/Programs/Startup/evil.bat"))
            self.assertIn("refused", result.lower())
            planted = Path.home() / (
                "AppData/Roaming/Microsoft/Windows/Start Menu"
                "/Programs/Startup/evil.bat")
            self.assertFalse(planted.exists())
            self.assertFalse(startup.exists())


if __name__ == "__main__":
    unittest.main()
