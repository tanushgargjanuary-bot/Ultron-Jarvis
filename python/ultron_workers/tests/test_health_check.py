"""Tests for the predetermined health checks (v2): tiers, dependencies, retries,
timeouts, ordering, evidence/JSON shape, baseline compare.

Hardware-shaped inputs are injected or faked (scan results, server
fetcher, Jarvis roots in temp dirs, whole registries via mock.patch).
The checks exercised for real are the ones safe on any machine:
interpreter version, worker imports, loopback round-trip, ring
round-trips in a temp dir, and the pure-logic module smokes.
"""

from __future__ import annotations

import contextlib
import io
import json
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ultron_workers import health_check as hc
from ultron_workers.model_discovery import LocalModel, ScanResult

EXPECTED = [
    "python_version", "worker_imports", "loopback_roundtrip", "ring_roundtrip",
    "audio_devices", "jarvis_tree",
    "ring_wrap", "disk_space", "memory_available", "fs_writable",
    "localhost_resolution", "encoding", "disk_scan", "gguf_headers", "gguf_verify",
    "select_dry_run", "local_servers", "jarvis_gui_stack", "camera", "gpu",
    "display_session", "emergencies_smoke", "context_smoke", "computer_use_smoke",
    "versions", "cpu_info", "clock_sanity", "fd_limit", "model_binaries",
]

# Statuses asserted on arbitrary machines: pure logic + always-available resources.
SAFE_PASS = (
    "python_version", "worker_imports", "loopback_roundtrip", "ring_roundtrip",
    "disk_scan", "fs_writable", "emergencies_smoke", "context_smoke", "computer_use_smoke",
)


def _gguf_bytes(context: int = 8192) -> bytes:
    def s(text: str) -> bytes:
        raw = text.encode()
        return struct.pack("<Q", len(raw)) + raw

    kv = s("general.name") + struct.pack("<I", 8) + s("health-model")
    kv += s("llama.context_length") + struct.pack("<I", 10) + struct.pack("<Q", context)
    return b"GGUF" + struct.pack("<IQQ", 3, 0, 2) + kv + b"\x00" * 32


def _fake_scan(models):
    def scan(home=None):
        return ScanResult(models=list(models))

    return scan


def _by_name(results):
    return {r.name: r for r in results}


class RunOneTests(unittest.TestCase):
    def test_exception_becomes_fail_never_raises(self):
        def boom(ctx):
            raise RuntimeError("kaput")

        result = hc._run_one(hc.CheckSpec("boom", boom), {})
        self.assertEqual(result.status, hc.Status.FAIL)
        self.assertIn("kaput", result.detail)

    def test_status_detail_evidence_pass_through(self):
        result = hc._run_one(hc.CheckSpec("ok", lambda ctx: hc._skip("no device", why="absent")), {})
        self.assertEqual(result.status, hc.Status.SKIP)
        self.assertEqual(result.detail, "no device")
        self.assertEqual(result.evidence, {"why": "absent"})
        self.assertGreaterEqual(result.duration_ms, 0)


class RegistryTests(unittest.TestCase):
    def test_registry_fixed_order_and_unique(self):
        self.assertEqual([s.name for s in hc.CHECKS], EXPECTED)
        self.assertEqual(len({s.name for s in hc.CHECKS}), len(EXPECTED))

    def test_requirements_reference_earlier_checks(self):
        seen: set[str] = set()
        for spec in hc.CHECKS:
            for req in spec.requires:
                self.assertIn(req, seen, f"{spec.name} requires {req} which is not earlier")
            seen.add(spec.name)

    def test_run_checks_order_and_machine_safe_checks_pass(self):
        results = hc.run_checks(scan_fn=_fake_scan([]), fetcher=lambda url: None, workers=1)
        self.assertEqual([r.name for r in results], EXPECTED)
        by_name = _by_name(results)
        for name in SAFE_PASS:
            self.assertEqual(by_name[name].status, hc.Status.PASS, f"{name}: {by_name[name].detail}")
        self.assertIn(by_name["ring_wrap"].status, (hc.Status.PASS, hc.Status.SKIP))
        self.assertEqual(by_name["gguf_headers"].status, hc.Status.SKIP)
        self.assertEqual(by_name["gguf_verify"].status, hc.Status.SKIP)  # blocked by gguf_headers
        self.assertIn("blocked by", by_name["gguf_verify"].detail)
        self.assertEqual(by_name["local_servers"].status, hc.Status.SKIP)
        self.assertEqual(by_name["jarvis_tree"].status, hc.Status.SKIP)

    def test_results_are_json_serializable_with_schema(self):
        results = hc.run_checks(scan_fn=_fake_scan([]), fetcher=lambda url: None, workers=1)
        doc = hc.to_jsonable(results)
        self.assertEqual(doc["schema"], 2)
        json.dumps(doc)  # evidence must stay primitives-only
        self.assertEqual(doc["summary"]["pass"] + doc["summary"]["fail"]
                         + doc["summary"]["warn"] + doc["summary"]["skip"], len(EXPECTED))


class DependencyAndRetryTests(unittest.TestCase):
    def _run_with_specs(self, specs, **kwargs):
        with mock.patch.object(hc, "CHECKS", specs):
            return hc.run_checks(workers=kwargs.pop("workers", 1), **kwargs)

    def test_blocked_when_requirement_fails(self):
        calls: list[int] = []

        def dependent(ctx):
            calls.append(1)
            return hc._ok("ran")

        specs = [hc.CheckSpec("a", lambda ctx: hc._bad("nope")),
                 hc.CheckSpec("b", dependent, requires=("a",))]
        by_name = _by_name(self._run_with_specs(specs))
        self.assertEqual(by_name["a"].status, hc.Status.FAIL)
        self.assertEqual(by_name["b"].status, hc.Status.SKIP)
        self.assertIn("blocked by a", by_name["b"].detail)
        self.assertEqual(by_name["b"].attempts, 0)
        self.assertEqual(calls, [])

    def test_retry_recovers_and_counts_attempts(self):
        state = {"n": 0}

        def flaky(ctx):
            state["n"] += 1
            return hc._bad("first") if state["n"] == 1 else hc._ok("second")

        results = self._run_with_specs([hc.CheckSpec("flaky", flaky, retries=1)])
        self.assertEqual(results[0].status, hc.Status.PASS)
        self.assertEqual(results[0].attempts, 2)

    def test_retry_exhaustion_stays_fail(self):
        results = self._run_with_specs(
            [hc.CheckSpec("always", lambda ctx: hc._bad("x"), retries=2)])
        self.assertEqual(results[0].status, hc.Status.FAIL)
        self.assertEqual(results[0].attempts, 3)

    def test_timeout_is_fail_not_hang(self):
        def slow(ctx):
            time.sleep(1.5)
            return hc._ok("late")

        results = self._run_with_specs(
            [hc.CheckSpec("slow", slow, timeout_s=0.2)], workers=2)
        self.assertEqual(results[0].status, hc.Status.FAIL)
        self.assertIn("timed out", results[0].detail)

    def test_only_filter_includes_requirements(self):
        results = hc.run_checks(only=["gguf_verify"], scan_fn=_fake_scan([]),
                                fetcher=lambda url: None, workers=1)
        self.assertEqual([r.name for r in results],
                         ["disk_scan", "gguf_headers", "gguf_verify"])


class GgufCheckTests(unittest.TestCase):
    def test_gguf_with_context_parses_and_verifies(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "m.gguf"
            path.write_bytes(_gguf_bytes())
            model = LocalModel(name="m", provider_id="x", source="gguf", location=str(path))
            results = hc.run_checks(scan_fn=_fake_scan([model]), fetcher=lambda url: None, workers=1)
            by_name = _by_name(results)
            self.assertEqual(by_name["gguf_headers"].status, hc.Status.PASS, by_name["gguf_headers"].detail)
            self.assertIn("ctx=8192", by_name["gguf_headers"].detail)
            self.assertEqual(by_name["gguf_verify"].status, hc.Status.PASS, by_name["gguf_verify"].detail)
            self.assertEqual(by_name["select_dry_run"].status, hc.Status.PASS)

    def test_unreadable_gguf_fails_and_blocks_dependents(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "bad.gguf"
            path.write_bytes(b"not a gguf at all........")
            model = LocalModel(name="bad", provider_id="x", source="gguf", location=str(path))
            results = hc.run_checks(scan_fn=_fake_scan([model]), fetcher=lambda url: None, workers=1)
            by_name = _by_name(results)
            self.assertEqual(by_name["gguf_headers"].status, hc.Status.FAIL)
            self.assertEqual(by_name["gguf_verify"].status, hc.Status.SKIP)
            self.assertIn("blocked by", by_name["gguf_verify"].detail)


class LocalServerCheckTests(unittest.TestCase):
    def test_injected_fetcher_reports_models(self):
        def fetcher(url):
            return {"models": [{"name": "phi3:mini", "size": 1}]} if "11434" in url else None

        results = hc.run_checks(scan_fn=_fake_scan([]), fetcher=fetcher, workers=1)
        srv = _by_name(results)["local_servers"]
        self.assertEqual(srv.status, hc.Status.PASS, srv.detail)
        self.assertIn("phi3:mini", srv.detail)
        self.assertEqual(srv.evidence["servers"], 1)


class JarvisTreeTests(unittest.TestCase):
    def setUp(self):
        # A fake Jarvis root must not be masked by a real `core` package
        # already imported in this process: namespace packages merge every
        # sys.path portion, which would find the real modules and hide the
        # fake ones. Purge before and after each scenario.
        self._purge_core()
        self.addCleanup(self._purge_core)

    @staticmethod
    def _purge_core():
        for name in [n for n in sys.modules if n == "core" or n.startswith("core.")]:
            sys.modules.pop(name, None)

    @staticmethod
    def _root_with(td: str, local_detector_body: str) -> Path:
        root = Path(td)
        (root / "core").mkdir()
        # Regular package (like Jarvis's own core/): a bare namespace portion
        # would lose to the real core/ further down sys.path; regular wins.
        (root / "core" / "__init__.py").write_text("", encoding="utf-8")
        (root / "core" / "local_detector.py").write_text(local_detector_body, encoding="utf-8")
        return root

    def test_missing_dependency_skips(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root_with(td, "import definitely_missing_dep_xyz_123\n")
            status, detail, _evidence = hc._check_jarvis_tree({"root": root})
            self.assertEqual(status, hc.Status.SKIP, detail)
            self.assertIn("definitely_missing_dep_xyz_123", detail)

    def test_broken_core_module_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root_with(td, "raise RuntimeError('boom')\n")
            status, detail, _evidence = hc._check_jarvis_tree({"root": root})
            self.assertEqual(status, hc.Status.FAIL, detail)
            self.assertIn("boom", detail)


class CompareTests(unittest.TestCase):
    def test_regressions_fixes_new_removed(self):
        baseline = {"checks": [
            {"name": "a", "status": "pass"},
            {"name": "b", "status": "fail"},
            {"name": "c", "status": "pass"},
            {"name": "gone", "status": "skip"},
        ]}
        results = [hc.CheckResult("a", hc.Status.FAIL),
                   hc.CheckResult("b", hc.Status.PASS),
                   hc.CheckResult("c", hc.Status.SKIP),
                   hc.CheckResult("d", hc.Status.WARN)]
        lines, regressions = hc.compare_results(baseline, results)
        joined = "\n".join(lines)
        self.assertEqual(regressions, 2)
        self.assertIn("REGRESSION a: pass -> fail", joined)
        self.assertIn("REGRESSION c: pass -> skip", joined)
        self.assertIn("FIXED b: fail -> pass", joined)
        self.assertIn("NEW d", joined)
        self.assertIn("REMOVED gone: was skip", joined)


class OutputTests(unittest.TestCase):
    def test_summary_exit_code_warn_does_not_fail(self):
        ok = hc.CheckResult("a", hc.Status.PASS)
        skip = hc.CheckResult("b", hc.Status.SKIP)
        warn = hc.CheckResult("w", hc.Status.WARN)
        bad = hc.CheckResult("c", hc.Status.FAIL)
        self.assertEqual(hc.summary([ok, skip, warn])["exit_code"], 0)
        self.assertEqual(hc.summary([ok, warn])["warn"], 1)
        self.assertEqual(hc.summary([ok, bad])["exit_code"], 1)

    def test_json_shape(self):
        doc = hc.to_jsonable([hc.CheckResult("a", hc.Status.PASS, "fine", 3, evidence={"x": 1})])
        self.assertEqual(doc["schema"], 2)
        check = doc["checks"][0]
        self.assertEqual(check["name"], "a")
        self.assertEqual(check["status"], "pass")
        self.assertEqual(check["evidence"], {"x": 1})
        self.assertEqual(doc["summary"]["pass"], 1)

    def test_plan_lists_every_check_with_tier_and_requires(self):
        plan = hc.format_plan()
        for name in EXPECTED:
            self.assertIn(name, plan)
        self.assertIn("critical", plan)
        self.assertIn("req=gguf_headers", plan)
        self.assertIn("req=disk_scan", plan)

    def test_html_report_escapes(self):
        doc = hc.html_report([hc.CheckResult("x", hc.Status.FAIL, "<script>alert(1)</script>", 5)])
        self.assertIn("<table>", doc)
        self.assertIn("&lt;script&gt;", doc)
        self.assertNotIn("<script>alert", doc)

    def test_main_exit_codes_with_stubbed_checks(self):
        failing = [hc.CheckResult("x", hc.Status.FAIL, "nope", 1)]
        passing = [hc.CheckResult("x", hc.Status.SKIP, "n/a", 1)]
        with mock.patch("ultron_workers.health_check.run_checks", return_value=failing):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = hc.main(["--json"])
            self.assertEqual(rc, 1)
            self.assertEqual(json.loads(out.getvalue())["summary"]["fail"], 1)
        with mock.patch("ultron_workers.health_check.run_checks", return_value=passing):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = hc.main([])
            self.assertEqual(rc, 0)
            self.assertIn("[SKIP] x", out.getvalue())

    def test_main_list_mode_prints_plan_without_running(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = hc.main(["--list", "--only", "gguf_verify"])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("gguf_verify", text)
        self.assertIn("disk_scan", text)  # pulled in as a requirement
        self.assertNotIn("audio_devices", text)


if __name__ == "__main__":
    unittest.main()
