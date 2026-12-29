"""Issue #144: failure injection per startup stage of ``main.main()``.

Stages: (1) build the window — ``JarvisUI``; (2) arm the boot guard;
(3) background runner: wait for the key, build the assistant, run it;
(4) event loop on the main thread; (5) mark healthy on normal close.

The UI and assistant are replaced with controllable fakes so each
stage can fail in isolation (Qt itself is not exercised here — this
pins ``main``'s orchestration). Skips where ``main`` cannot import
(no PyQt6/system libs), as the sandbox proves; CI runs it for real.
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

try:
    import main as app_main
except BaseException:  # ImportError, or main's SystemExit without PyQt6
    app_main = None


class _FakeRoot:
    def __init__(self, release):
        self._release = release

    def mainloop(self):
        self._release.wait(timeout=30)


class _FakeUI:
    def __init__(self, release):
        self.root = _FakeRoot(release)

    def wait_for_api_key(self):
        pass

    def write_log(self, *args, **kwargs):
        pass


class _FakeAssistant:
    def __init__(self, behaviour):
        self._behaviour = behaviour
        self.entered = threading.Event()

    async def run(self):
        self.entered.set()
        if self._behaviour == "fail":
            raise RuntimeError("assistant died")
        self._behaviour.wait(timeout=30)


@unittest.skipIf(app_main is None, "main is not importable in this environment")
class MainStartupStageTests(unittest.TestCase):
    def _drive(self, behaviour):
        """Run main() with fakes; returns (steps, hook_errors, assistant)."""
        steps = []
        hook_errors = []
        release_mainloop = threading.Event()
        assistant = _FakeAssistant(behaviour)
        ui = _FakeUI(release_mainloop)

        def fake_ui_ctor(path):
            return ui

        with mock.patch.object(app_main, "JarvisUI", side_effect=fake_ui_ctor), \
                mock.patch.object(app_main, "JarvisLive",
                                  return_value=assistant), \
                mock.patch.object(app_main, "_boot_guard",
                                  side_effect=lambda step: steps.append(step)), \
                mock.patch.object(
                    threading, "excepthook",
                    side_effect=lambda args: hook_errors.append(args)):
            driver = threading.Thread(target=app_main.main, daemon=True)
            driver.start()
            self.assertTrue(assistant.entered.wait(timeout=10),
                            "assistant thread never started")
            if behaviour != "fail":
                behaviour.set()       # let the assistant finish cleanly
            else:
                # Give the runner thread time to hit the failure path.
                for _ in range(100):
                    if "fail" in steps:
                        break
                    threading.Event().wait(0.05)
            release_mainloop.set()
            driver.join(timeout=10)
            # TEMP-DIAG (round-32 Windows hunt): see test_capability_harness.
            print(f"::error::STARTDIAG behaviour={behaviour!r} steps={steps} "
                  f"hooks={len(hook_errors)} alive={driver.is_alive()}")
            self.assertFalse(driver.is_alive(), "main() never returned")
        return steps, hook_errors, assistant

    def test_normal_run_arms_then_marks_healthy(self):
        steps, hook_errors, _ = self._drive(threading.Event())
        self.assertEqual(steps, ["arm", "mark_healthy"])
        self.assertEqual(hook_errors, [])

    def test_assistant_failure_marks_failed_before_close(self):
        steps, hook_errors, _ = self._drive("fail")
        self.assertEqual(steps[0], "arm")
        self.assertIn("fail", steps)
        self.assertEqual(steps[-1], "mark_healthy")
        # The dead runner re-raises in its thread; the hook saw it.
        self.assertEqual(len(hook_errors), 1)
        self.assertIsInstance(hook_errors[0].exc_value, RuntimeError)

    def test_window_construction_failure_propagates_before_arm(self):
        steps = []

        def boom(path):
            raise RuntimeError("no window")

        with mock.patch.object(app_main, "JarvisUI", side_effect=boom), \
                mock.patch.object(app_main, "_boot_guard",
                                  side_effect=lambda step: steps.append(step)):
            with self.assertRaises(RuntimeError):
                app_main.main()
        self.assertEqual(steps, [])


if __name__ == "__main__":
    unittest.main()
