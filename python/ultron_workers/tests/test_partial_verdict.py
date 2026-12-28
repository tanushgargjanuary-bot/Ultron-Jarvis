"""Partial-verdict states for the health check (fractal SYS2, batch D8).

overall_verdict must name three honest states: pass (everything that ran
passed, criticals included), partial (nothing failed, but a critical check
did not pass or something warned — absence of evidence is not evidence of
health), and fail (at least one failure). Tallies travel with the verdict
so the state is recomputable, and the legacy summary() shape is untouched.
"""

from __future__ import annotations

import unittest

from ultron_workers.health_check import (
    CheckResult,
    Status,
    Tier,
    overall_verdict,
    summary,
    verdict_detail,
)


def _result(name: str, status: Status, tier: Tier = Tier.STANDARD) -> CheckResult:
    return CheckResult(name=name, status=status, tier=tier)


def _all_criticals_pass() -> list[CheckResult]:
    # Every CRITICAL check in the registry, passing — a run that evidences
    # less than this is (correctly, since the audit) only ever partial.
    return [_result(name, Status.PASS, Tier.CRITICAL) for name in (
        "python_version", "worker_imports", "loopback_roundtrip",
        "ring_roundtrip", "audio_devices", "jarvis_tree")]


class PartialVerdictTests(unittest.TestCase):
    def test_all_pass_is_pass(self) -> None:
        results = _all_criticals_pass() + [_result("b", Status.PASS)]
        self.assertEqual(overall_verdict(results), "pass")
        detail = verdict_detail(results)
        self.assertEqual(detail["verdict"], "pass")
        self.assertEqual(detail["critical_not_pass"], [])
        self.assertEqual(detail["critical_absent"], [])

    def test_any_fail_is_fail(self) -> None:
        results = [_result("a", Status.PASS, Tier.CRITICAL),
                   _result("b", Status.FAIL)]
        self.assertEqual(overall_verdict(results), "fail")

    def test_critical_skip_is_partial_not_pass(self) -> None:
        results = [_result("a", Status.SKIP, Tier.CRITICAL),
                   _result("b", Status.PASS)]
        self.assertEqual(overall_verdict(results), "partial")
        self.assertEqual(verdict_detail(results)["critical_not_pass"], ["a"])

    def test_standard_warn_is_partial(self) -> None:
        results = [_result("a", Status.PASS, Tier.CRITICAL),
                   _result("b", Status.WARN)]
        self.assertEqual(overall_verdict(results), "partial")

    def test_standard_skip_alone_stays_pass(self) -> None:
        # Optional STANDARD checks skipping (no camera on a headless box) must
        # not cry wolf: only criticals and warnings make a run partial.
        results = _all_criticals_pass() + [_result("camera", Status.SKIP)]
        self.assertEqual(overall_verdict(results), "pass")

    def test_empty_run_is_partial(self) -> None:
        self.assertEqual(overall_verdict([]), "partial")

    def test_info_warn_alone_stays_pass(self) -> None:
        # INFO warns are tallied, not verdict-forcing (fd_limit-style
        # chronic warns must not cry partial on every run forever).
        results = _all_criticals_pass() + [_result("fd_limit", Status.WARN, Tier.INFO)]
        self.assertEqual(overall_verdict(results), "pass")
        self.assertEqual(verdict_detail(results)["warn"], 1)

    def test_absent_criticals_are_partial_not_pass(self) -> None:
        # An --only subset (or any run that never evidenced a critical
        # check) must not read as a healthy system.
        results = [_result("camera", Status.PASS)]
        self.assertEqual(overall_verdict(results), "partial")
        absent = verdict_detail(results)["critical_absent"]
        self.assertIn("python_version", absent)
        self.assertIn("worker_imports", absent)

    def test_detail_carries_recomputable_tallies(self) -> None:
        results = [_result("a", Status.PASS, Tier.CRITICAL),
                   _result("b", Status.SKIP, Tier.CRITICAL),
                   _result("c", Status.WARN)]
        detail = verdict_detail(results)
        self.assertEqual(detail["pass"], 1)
        self.assertEqual(detail["skip"], 1)
        self.assertEqual(detail["warn"], 1)
        self.assertEqual(detail["fail"], 0)
        self.assertEqual(detail["critical_not_pass"], ["b"])
        # Legacy summary shape unchanged (no verdict key smuggled in).
        legacy = summary(results)
        self.assertEqual(set(legacy), {"pass", "fail", "skip", "warn", "exit_code"})
        self.assertEqual(legacy["exit_code"], 0)


if __name__ == "__main__":
    unittest.main()
