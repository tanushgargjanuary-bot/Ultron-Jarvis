"""The proof gate's verdicts must not be able to round up.

Every other instrument in this project reports what a check found. This one is
the gate that decides whether a *claim about the product* holds, so its failure
mode is not a wrong line in a log — it is the word PROVEN appearing next to
something that was never demonstrated. These tests pin the arithmetic that stops
that, in the order the verdicts outrank each other:

    FAILED  >  NOT PRESENT  >  PARTIAL  >  PROVEN

and the rule that a single skipped step is enough to stop a claim being PROVEN,
because "I could not test half of it" is not "it works".
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


class BrowserProofTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()

    def test_browser_claim_runs_headless_local_page_proof(self):
        result = SimpleNamespace(returncode=0, stdout="", stderr="")
        modules = {
            "playwright": ModuleType("playwright"),
            "actions.browser_control": ModuleType("actions.browser_control"),
        }
        claim = self.gate.Claim("browser", "browser", "real browser")
        with patch.dict(sys.modules, modules):
            with patch.object(self.gate.subprocess, "run", return_value=result) as run:
                self.gate.claim_browser(claim)
        self.assertEqual(claim.verdict(), self.gate.PROVEN)
        self.assertTrue(any(step[0] == "page" and step[1] == self.gate.PROVEN
                            for step in claim.steps))
        self.assertEqual(run.call_args.kwargs["timeout"], 120)
        self.assertIn("--browser", run.call_args.args[0])
        self.assertIn("chromium", run.call_args.args[0])

    def test_browser_claim_fails_when_chromium_proof_fails(self):
        result = SimpleNamespace(returncode=1, stdout="", stderr="Chromium did not launch")
        modules = {
            "playwright": ModuleType("playwright"),
            "actions.browser_control": ModuleType("actions.browser_control"),
        }
        claim = self.gate.Claim("browser", "browser", "real browser")
        with patch.dict(sys.modules, modules):
            with patch.object(self.gate.subprocess, "run", return_value=result):
                self.gate.claim_browser(claim)
        self.assertEqual(claim.verdict(), self.gate.FAILED)


class ActionExecutionProofTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()

    def test_validated_model_tool_call_executes_and_round_trips(self):
        claim = self.gate.Claim("acts", "acts", "safe model tool call")
        self.gate.claim_acts(claim, live=False)
        self.assertEqual(claim.verdict(), self.gate.PROVEN,
                         [(name, status, detail) for name, status, detail in claim.steps])
        self.assertTrue(any(name == "model-driven tool effect" and status == self.gate.PROVEN
                            for name, status, _detail in claim.steps))
        self.assertTrue(any(name == "tool result round-trip" and status == self.gate.PROVEN
                            for name, status, _detail in claim.steps))


class ProviderSwitchProofTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()

    def test_transcribed_provider_switch_changes_and_persists_route(self):
        claim = self.gate.Claim("provider_switch", "provider switch", "route switch")
        self.gate.claim_provider_switch(claim)
        self.assertEqual(claim.verdict(), self.gate.PROVEN,
                         [(name, status, detail) for name, status, detail in claim.steps])
        self.assertTrue(any(name == "transcribed command" and status == self.gate.PROVEN
                            for name, status, _detail in claim.steps))
        self.assertTrue(any(name == "persistence" and status == self.gate.PROVEN
                            for name, status, _detail in claim.steps))


class VerdictTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()

    def _verdict(self, *statuses):
        claim = self.gate.Claim("k", "a claim", "a requirement")
        for index, status in enumerate(statuses):
            claim.step(f"step{index}", status, "")
        return claim.verdict()

    def test_all_steps_proven_is_proven(self):
        self.assertEqual(self._verdict(*(self.gate.PROVEN,) * 4), self.gate.PROVEN)

    def test_one_failure_anywhere_fails_the_claim(self):
        self.assertEqual(self._verdict(self.gate.PROVEN, self.gate.PROVEN,
                                       self.gate.FAILED), self.gate.FAILED)

    def test_one_skip_stops_a_claim_being_proven(self):
        verdict = self._verdict(self.gate.PROVEN, self.gate.PROVEN, self.gate.SKIPPED)
        self.assertEqual(verdict, "PARTIAL")
        self.assertNotEqual(verdict, self.gate.PROVEN)

    def test_nothing_skipped_is_not_present(self):
        self.assertEqual(self._verdict(self.gate.SKIPPED, self.gate.SKIPPED),
                         "PARTIAL", "skipped work is not missing code")

    def test_missing_code_is_named_as_missing(self):
        self.assertEqual(self._verdict(self.gate.MISSING), self.gate.MISSING)

    def test_missing_early_evidence_is_missing_not_partial(self):
        """No evidence at all, only absence — say NOT PRESENT even if later steps
        could not run either."""
        self.assertEqual(self._verdict(self.gate.MISSING, self.gate.SKIPPED,
                                       self.gate.SKIPPED), self.gate.MISSING)

    def test_partial_evidence_plus_missing_code_is_partial(self):
        self.assertEqual(self._verdict(self.gate.PROVEN, self.gate.MISSING), "PARTIAL")

    def test_a_claim_with_no_steps_is_not_a_pass(self):
        self.assertEqual(self.gate.Claim("k", "t", "r").verdict(), self.gate.MISSING)

    def test_failure_outranks_missing(self):
        self.assertEqual(self._verdict(self.gate.FAILED, self.gate.MISSING),
                         self.gate.FAILED)


class ClaimTableTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()

    def test_every_claim_has_a_title_and_a_requirement(self):
        for key, title, requirement, fn in self.gate.CLAIMS:
            with self.subTest(claim=key):
                self.assertTrue(title, f"{key} has no title")
                self.assertTrue(requirement, f"{key} names no requirement it serves")
                self.assertTrue(callable(fn))

    def test_claim_keys_are_unique(self):
        keys = [key for key, _t, _r, _f in self.gate.CLAIMS]
        self.assertEqual(len(keys), len(set(keys)))

    def test_the_acceptance_criteria_are_all_represented(self):
        """The standing criteria must each own a claim, or the gate silently
        stops covering something the user asked for."""
        keys = {key for key, _t, _r, _f in self.gate.CLAIMS}
        for required in ("voice_in", "voice_out", "sees_screen", "consent",
                         "focus_safe", "memory_approval", "persona",
                         "provider_switch", "budgets"):
            with self.subTest(claim=required):
                self.assertIn(required, keys)

    def test_a_subset_run_exits_zero_and_says_a_verdict(self):
        # The gate prints a non-ASCII marker; a legacy Windows console
        # (cp1252) cannot encode it. CI sets PYTHONUTF8=1 for exactly this.
        # Ask for UTF-8 here too, so the test does not depend on the outer
        # console code page. The gate file itself is a referee and must not
        # be edited without owner approval.
        env = dict(os.environ, PYTHONUTF8="1")
        done = subprocess.run([sys.executable, str(SCRIPTS / "proof_gate.py"),
                               "--only", "persona"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=300, cwd=str(ROOT), env=env)
        self.assertEqual(done.returncode, 0, done.stderr[-600:])
        self.assertIn("PROOF GATE", done.stdout)
        self.assertIn("persona", done.stdout)



class VirtualAudioProofTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()
        self.gate._VIRTUAL_AUDIO_EVIDENCE = None

    def test_virtual_audio_roundtrip_synthesizes_records_and_transcribes(self):
        import numpy as np

        class FakeSoundDevice:
            @staticmethod
            def query_devices():
                return [
                    {"name": "default", "hostapi": 0,
                     "max_input_channels": 1, "max_output_channels": 1},
                    {"name": "pulse", "hostapi": 0,
                     "max_input_channels": 1, "max_output_channels": 1},
                ]

            @staticmethod
            def query_hostapis():
                return [{"name": "ALSA"}]

            @staticmethod
            def playrec(samples, **kwargs):
                FakeSoundDevice.playrec_kwargs = kwargs
                return np.asarray(samples, dtype=np.int16).reshape(-1, 1)

        class FakeTTS:
            async def speak(self, _text):
                yield b"\x00\x04" * 2400

        class FakeSTT:
            async def transcribe(self, _pcm, sample_rate, language=""):
                self.sample_rate = sample_rate
                self.language = language
                return "The audio proof is ready"

        stt = FakeSTT()
        with patch.dict(sys.modules, {"sounddevice": FakeSoundDevice}):
            with patch("providers.registry.discover",
                       side_effect=lambda kind: [{"id": "system_tts" if kind == "tts" else "whisper"}]):
                with patch("providers.registry.defaults", return_value={}):
                    with patch("providers.registry.build",
                               side_effect=lambda provider, _cfg: FakeTTS() if provider == "system_tts" else stt):
                        with patch.object(self.gate.subprocess, "run", side_effect=[
                            SimpleNamespace(returncode=0, stdout="ultron_ci\n"),
                            SimpleNamespace(returncode=0, stdout="ultron_ci.monitor\n"),
                        ]):
                            evidence = self.gate._virtual_audio_roundtrip()
        self.assertEqual(evidence["transcript"], "The audio proof is ready")
        self.assertEqual(evidence["input_peak"], 1024)
        self.assertEqual(evidence["source"], "ultron_ci.monitor")
        self.assertEqual(FakeSoundDevice.playrec_kwargs["device"], (1, 1))
        self.assertEqual(stt.sample_rate, 24_000)
        self.assertEqual(stt.language, "en")
        self.assertTrue(FakeSoundDevice.playrec_kwargs["blocking"])
        self.assertEqual(FakeSoundDevice.playrec_kwargs["samplerate"], 24_000)

    def test_capture_virtual_audio_bounds_stalled_playrec_and_falls_back(self):
        import numpy as np

        class FakeRawInputStream:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, frames):
                return np.full(frames, 1024, dtype=np.int16).tobytes(), False

        class FakeRawOutputStream:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def write(self, _data):
                return None

        class StalledPlayrecSoundDevice:
            @staticmethod
            def query_devices():
                return [{"name": "pulse", "hostapi": 0,
                         "max_input_channels": 1, "max_output_channels": 1}]

            @staticmethod
            def query_hostapis():
                return [{"name": "ALSA"}]

            @staticmethod
            def playrec(*_args, **_kwargs):
                raise TimeoutError("simulated C stall")

            RawInputStream = FakeRawInputStream
            RawOutputStream = FakeRawOutputStream

        samples = np.full(2400, 1024, dtype=np.int16)
        _in_d, _out_d, captured, peak = self.gate._capture_virtual_audio(
            StalledPlayrecSoundDevice, np, samples, 24_000
        )
        self.assertGreater(captured.size, 0)
        self.assertEqual(peak, 1024)


class LinuxFocusSafetyTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()

    def test_linux_atspi_snapshot_does_not_change_active_window(self):
        from core.ui_tree import Node

        adapter = Mock()
        adapter.snapshot.return_value = Node(
            role="window", name="Fixture",
            children=(Node(role="button", name="Action"),),
        )
        claim = self.gate.Claim("focus_safe", "focus safe", "background tree read")
        with patch.object(self.gate.platform, "system", return_value="Linux"):
            with patch("core.ui_atspi.available", return_value=(True, "system-Python AT-SPI sidecar")):
                with patch("core.ui_atspi.AtspiAdapter", return_value=adapter):
                    with patch.object(self.gate, "_active_x11_window", side_effect=["0x1", "0x1"]):
                        self.gate.claim_focus_safe(claim)
        self.assertEqual(claim.verdict(), self.gate.PROVEN)
        adapter.snapshot.assert_called_once()
        adapter.close.assert_called_once()

    def test_linux_focus_change_fails_the_claim(self):
        from core.ui_tree import Node

        adapter = Mock()
        adapter.snapshot.return_value = Node(
            role="window", name="Fixture",
            children=(Node(role="button", name="Action"),),
        )
        claim = self.gate.Claim("focus_safe", "focus safe", "background tree read")
        with patch.object(self.gate.platform, "system", return_value="Linux"):
            with patch("core.ui_atspi.available", return_value=(True, "system-Python AT-SPI sidecar")):
                with patch("core.ui_atspi.AtspiAdapter", return_value=adapter):
                    with patch.object(self.gate, "_active_x11_window", side_effect=["0x1", "0x2"]):
                        self.gate.claim_focus_safe(claim)
        self.assertEqual(claim.verdict(), self.gate.FAILED)


class LinuxConsoleProofTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()

    def test_detached_linux_child_has_no_controlling_tty(self):
        claim = self.gate.Claim("console", "console", "detached child")
        with patch.object(self.gate.platform, "system", return_value="Linux"):
            with patch.object(self.gate.subprocess, "run",
                              return_value=SimpleNamespace(returncode=0, stdout="0,0,0")) as run:
                self.gate.claim_console(claim)
        self.assertEqual(claim.verdict(), self.gate.PROVEN)
        self.assertTrue(run.call_args.kwargs["start_new_session"])
        self.assertEqual(run.call_args.kwargs["stdin"], self.gate.subprocess.DEVNULL)


class UiReadabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.gate = load()

    def _report(self, text, point_size, width=240, height=36):
        from PyQt6.QtGui import QFont
        from PyQt6.QtWidgets import QLabel, QWidget

        window = QWidget()
        window.resize(320, 80)
        label = QLabel(text, window)
        label.setGeometry(0, 0, width, height)
        font = QFont(label.font())
        font.setPointSizeF(point_size)
        label.setFont(font)
        window.show()
        self.app.processEvents()
        self.addCleanup(window.close)
        return self.gate._ui_readability_report(window)

    def test_readable_text_at_standard_viewport_passes(self):
        checked, minimum, issues = self._report("Readable UI text", 10.0)
        self.assertGreaterEqual(checked, 1)
        self.assertGreaterEqual(minimum, 8.0)
        self.assertEqual(issues, [])

    def test_too_small_text_is_not_proven(self):
        _checked, _minimum, issues = self._report("Tiny text", 5.0)
        self.assertTrue(any("below 8pt" in issue for issue in issues))

    def test_clipped_text_is_not_proven(self):
        _checked, _minimum, issues = self._report("Clipped text", 12.0, height=5)
        self.assertTrue(any("text height" in issue for issue in issues))


if __name__ == "__main__":
    unittest.main()


class StoreSnapshotTests(unittest.TestCase):
    """The digest claim compares the memory folder before and after a build.

    It used to count bytecode. On a clean clone the first run writes
    `memory/__pycache__/*.pyc`, so the claim failed on a program that had done
    nothing — a false accusation, which is the one failure mode a proof gate must
    not have. These tests pin the rule: bytecode and editor droppings are not the
    user's memory, everything else is.
    """

    def setUp(self):
        import tempfile
        self.root = Path(tempfile.mkdtemp(prefix="store-state-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        (self.root / "long_term.json").write_text('{"a": 1}', encoding="utf-8")
        self.gate = load()

    def test_bytecode_appearing_is_not_a_change(self):
        before = self.gate._store_state(self.root)
        cache = self.root / "__pycache__"
        cache.mkdir()
        (cache / "memory_manager.cpython-312.pyc").write_bytes(b"\x00\x00")
        self.assertEqual(self.gate._store_state(self.root), before)

    def test_a_real_file_changing_is_a_change(self):
        before = self.gate._store_state(self.root)
        (self.root / "long_term.json").write_text('{"a": 2, "b": 3}', encoding="utf-8")
        self.assertNotEqual(self.gate._store_state(self.root), before)

    def test_a_new_fact_is_a_change(self):
        before = self.gate._store_state(self.root)
        (self.root / "reminders.json").write_text("[]", encoding="utf-8")
        self.assertNotEqual(self.gate._store_state(self.root), before)


def load():
    """Import scripts/proof_gate.py by path, the way the gate tests already do."""
    path = Path(__file__).resolve().parents[1] / "scripts" / "proof_gate.py"
    spec = importlib.util.spec_from_file_location("proof_gate_for_tests", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AccessibilityTreeEvidenceTests(unittest.TestCase):
    """Linux uses AT-SPI; it must not pretend Windows UI Automation is portable."""

    def setUp(self):
        self.gate = load()

    def test_linux_accessibility_tree_uses_atspi_snapshot(self):
        from core.ui_tree import Node
        root = Node(role="window", name="private title",
                    children=(Node(role="button", name="Save"),))
        adapter = Mock()
        adapter.snapshot.return_value = root
        with patch.object(self.gate.platform, "system", return_value="Linux"):
            with patch("core.ui_atspi.available", return_value=(True, "pyatspi")):
                with patch("core.ui_atspi.AtspiAdapter", return_value=adapter):
                    available, detail = self.gate._accessibility_tree_evidence()
        self.assertTrue(available)
        self.assertIn("AT-SPI", detail)
        self.assertIn("2 nodes", detail)
        adapter.snapshot.assert_called_once()

    def test_linux_without_atspi_session_is_not_reported_as_proven(self):
        with patch.object(self.gate.platform, "system", return_value="Linux"):
            with patch("core.ui_atspi.available", return_value=(False, "no session bus")):
                available, detail = self.gate._accessibility_tree_evidence()
        self.assertFalse(available)
        self.assertEqual(detail, "no session bus")

    def test_windows_keeps_ui_automation_accessibility_probe(self):
        with patch.object(self.gate.platform, "system", return_value="Windows"):
            with patch("core.ui_windows.available", return_value=(True, "uiautomation")):
                available, detail = self.gate._accessibility_tree_evidence()
        self.assertTrue(available)
        self.assertIn("uiautomation", detail)


class BlockedByTests(unittest.TestCase):
    """A count of PARTIAL claims should say what was missing, not just how many.

    The owner asked what "13 PARTIAL" meant. The answer is a list of this machine's
    gaps — Windows APIs, a live key, an installed package — and it is also why the
    number drifts between runs: install PyQt6 and one claim closes itself.
    """

    def setUp(self):
        self.gate = load()

    def test_a_windows_only_step_is_classed_as_windows(self):
        results = [{"verdict": "PARTIAL", "steps": [
            {"status": "PROVEN", "detail": "the easy part"},
            {"status": "SKIPPED", "detail": "UI Automation is a Windows API; this is Linux"}]}]
        self.assertEqual(self.gate.blocked_by(results), {"Windows": 1})

    def test_a_live_key_step_is_classed_as_keys(self):
        results = [{"verdict": "PARTIAL", "steps": [
            {"status": "SKIPPED", "detail": "re-run with --live for a real judgement"}]}]
        self.assertEqual(self.gate.blocked_by(results), {"keys": 1})

    def test_a_missing_package_is_classed_as_packages(self):
        results = [{"verdict": "PARTIAL", "steps": [
            {"status": "SKIPPED", "detail": "playwright — not installed"}]}]
        self.assertEqual(self.gate.blocked_by(results), {"packages": 1})

    def test_proven_claims_are_not_counted(self):
        results = [{"verdict": "PROVEN", "steps": [
            {"status": "PROVEN", "detail": "fine"}]}]
        self.assertEqual(self.gate.blocked_by(results), {})

    def test_nothing_unproven_means_no_bucket(self):
        self.assertEqual(self.gate.blocked_by([]), {})



class MemoryMetricTests(unittest.TestCase):
    def setUp(self):
        self.gate = load()

    def test_unix_prefers_resource_peak_rss_and_converts_kib_to_mib(self):
        from types import SimpleNamespace
        resource = SimpleNamespace(
            RUSAGE_SELF=0,
            getrusage=lambda _who: SimpleNamespace(ru_maxrss=2048),
        )
        with patch.object(self.gate.platform, "system", return_value="Linux"), \
             patch.dict(sys.modules, {"resource": resource}):
            value, source, is_peak = self.gate._memory_usage_mb()
        self.assertEqual(value, 2.0)
        self.assertEqual(source, "resource.getrusage")
        self.assertTrue(is_peak)

    def test_windows_uses_psutil_current_rss_without_importing_resource(self):
        from types import SimpleNamespace
        psutil = SimpleNamespace(
            Process=lambda: SimpleNamespace(
                memory_info=lambda: SimpleNamespace(rss=3 * 1024 * 1024)
            )
        )
        with patch.object(self.gate.platform, "system", return_value="Windows"), \
             patch.dict(sys.modules, {"psutil": psutil}):
            value, source, is_peak = self.gate._memory_usage_mb()
        self.assertEqual(value, 3.0)
        self.assertEqual(source, "psutil.Process RSS")
        self.assertFalse(is_peak)

    def test_unix_falls_back_to_psutil_when_resource_is_unavailable(self):
        from types import SimpleNamespace
        psutil = SimpleNamespace(
            Process=lambda: SimpleNamespace(
                memory_info=lambda: SimpleNamespace(rss=4 * 1024 * 1024)
            )
        )
        with patch.object(self.gate.platform, "system", return_value="Linux"), \
             patch.dict(sys.modules, {"resource": None, "psutil": psutil}):
            value, source, is_peak = self.gate._memory_usage_mb()
        self.assertEqual(value, 4.0)
        self.assertEqual(source, "psutil.Process RSS")
        self.assertFalse(is_peak)

    def test_missing_psutil_is_an_explicit_unavailable_measurement(self):
        with patch.object(self.gate.platform, "system", return_value="Windows"), \
             patch.dict(sys.modules, {"psutil": None}):
            with self.assertRaisesRegex(RuntimeError, "psutil is required"):
                self.gate._memory_usage_mb()
