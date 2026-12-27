"""Unit tests for the math bug hunter engine itself (tools/math_bug_hunter.py).

The hunter's credibility rests on its machinery: AST constant mining,
boundary pools, pairwise covering arrays (incl. the None-sentinel regression),
the generic shrinker, and mutant-killing. These tests pin that machinery.
"""

from __future__ import annotations

import importlib.util
import math
import random
import sys
import unittest
from pathlib import Path

HUNTER_PATH = Path(__file__).resolve().parents[3] / "tools" / "math_bug_hunter.py"


def _load_hunter():
    spec = importlib.util.spec_from_file_location("math_bug_hunter", HUNTER_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["math_bug_hunter"] = module
    spec.loader.exec_module(module)
    return module


H = _load_hunter()


class MiningTests(unittest.TestCase):
    def test_constants_mined_from_source(self):
        self.assertIn(1000, H.MD and H.mine_constants(H.CU))
        self.assertIn(25, H.mine_constants(H.CU))
        self.assertIn(240, H.mine_constants(H.CM))
        self.assertIn(1200, H.mine_constants(H.CM))
        self.assertIn(0.8, H.mine_constants(H.EM))
        self.assertIn(2.2, H.mine_constants(H.MD))
        self.assertEqual(sum(len(v) for v in H.MINED.values()), 76)


class BoundaryPoolTests(unittest.TestCase):
    def test_int_neighbours(self):
        pool = H.boundary_pool([1000], 0, 2000)
        for v in (999, 1000, 1001):
            self.assertIn(v, pool)

    def test_float_neighbours(self):
        pool = H.boundary_pool([0.8], 0.0, 2.0)
        self.assertIn(0.8, pool)
        self.assertIn(math.nextafter(0.8, math.inf), pool)
        self.assertIn(math.nextafter(0.8, -math.inf), pool)

    def test_unhashable_extras_survive(self):
        pool = H.boundary_pool([5], 0, 10, extra=[[], None, "x", True])
        self.assertIn([], pool)
        self.assertIn(None, pool)


class PairwiseTests(unittest.TestCase):
    def test_full_pair_coverage_small(self):
        dims = [[0, 1, 2], ["a", "b"], ["y", "n"]]  # no 1/True equality collisions
        rows, total = H.pairwise(dims, random.Random(1))
        covered = set()
        for row in rows:
            for i in range(3):
                for j in range(i + 1, 3):
                    covered.add((i, j, row[i], row[j]))
        self.assertEqual(len(covered), total)
        self.assertEqual(total, 3 * 2 + 3 * 2 + 2 * 2)  # pairs: (3x2)+(3x2)+(2x2)

    def test_equal_but_distinct_values_not_conflated(self):
        # Regression: 1 == True == 1.0 under ==, but they are distinct
        # domain values. Pair removal must be repr-exact or pairs vanish.
        dims = [[1, True, 1.0, 2], ["a", "b"]]
        rows, total = H.pairwise(dims, random.Random(7))
        covered, total2 = H._count_coverage_values(rows, dims, 2)
        self.assertEqual(total2, total)
        self.assertEqual(covered, total2)

    def test_none_is_a_value_not_sentinel(self):
        # Regression: row-fill used None as "unset", so a (None, None) pair
        # could never be covered and the greedy loop never terminated.
        dims = [[None, 1], [None, 2], [3, 4]]
        rows, total = H.pairwise(dims, random.Random(2))
        covered = {(r[0], r[1]) for r in rows}
        self.assertIn((None, None), covered)
        self.assertEqual(total, 4 + 4 + 4)


class ShrinkerTests(unittest.TestCase):
    def test_shrinks_counterexample(self):
        def violates(case):
            return case.get("n", 0) >= 50 and sum(case.get("xs", [])) >= 10

        case = {"n": 100, "xs": [1, 2, 3, 4, 5]}
        shrunk = H.shrink(case, violates)
        self.assertTrue(violates(shrunk), f"shrunk case no longer violates: {shrunk}")
        self.assertTrue(shrunk["n"] < 100 or len(shrunk["xs"]) < 5,
                        f"shrinker made no progress: {shrunk}")

    def test_shrinker_respects_predicate_crashers(self):
        def violates(case):
            if not isinstance(case, dict) or "n" not in case:
                raise KeyError("bad case")  # shrinker must skip, not die
            return case["n"] >= 10

        shrunk = H.shrink({"n": 42}, violates)
        self.assertTrue(violates(shrunk))


class HunterSmokeTests(unittest.TestCase):
    def test_estimate_hunt_clean(self):
        res = H.hunt_estimate(H._rng_for("estimate", H.DEFAULT_SEED), "quick", H.DEFAULT_SEED)
        self.assertEqual(res.violations, 0)
        self.assertGreater(res.cases, 100)

    def test_switcher_graph_exploration_clean(self):
        res = H.hunt_switcher(H._rng_for("switcher", H.DEFAULT_SEED), "quick", H.DEFAULT_SEED)
        self.assertEqual(res.violations, 0)
        self.assertEqual(res.coverage["transitions"], "64/64 reachable")

    def test_mutants_killed_subset(self):
        outcomes = H.run_self_test(H.DEFAULT_SEED, only=["estimate+1", "gate-unknown-allow"])
        self.assertTrue(outcomes["estimate+1"]["killed"], outcomes)
        self.assertTrue(outcomes["gate-unknown-allow"]["killed"], outcomes)


class CoverHonestyTests(unittest.TestCase):
    """Regression: the ledger must recount coverage from rows actually used.

    (Pre-v2 bug: quick-mode emergencies sliced cover rows to 48 but the
    ledger still claimed the full pre-slice pair count.)"""

    def test_cover_recounts_to_complete(self):
        dims = [[0, 1, 2], [10, 20], [True, False]]
        rows, covered, total, t_used = H.cover(dims, random.Random(3))
        self.assertEqual((covered, total, t_used), (16, 16, 2))
        self.assertEqual(H._count_coverage_values(rows, dims, 2), (covered, total))

    def test_emergencies_quick_ledger_is_honest(self):
        res = H.hunt_emergencies(
            H._rng_for("emergencies", H.DEFAULT_SEED), "quick", H.DEFAULT_SEED)
        cov = res.coverage["numeric_cover"]
        frac = cov.split()[-1]
        covered_s, total_s = frac.split("/")
        self.assertEqual(int(total_s), 745)
        self.assertLess(int(covered_s), 745,
                        "48 sliced rows cannot cover 745 pairs; ledger must not claim so")


class VacuousRunTests(unittest.TestCase):
    """Regression: a run executing zero hunts must FAIL, never PASS vacuously."""

    def test_selftest_token_without_selftest_fails(self):
        self.assertEqual(H.main(["--hunts", "selftest", "--no-self-test"]), 1)

    def test_unknown_hunt_filter_is_an_error(self):
        self.assertEqual(H.main(["--hunts", "nonexistent-xyz"]), 2)


class MutationScoreTests(unittest.TestCase):
    def test_all_ast_mutants_killed(self):
        report = H.run_mutation_score()
        self.assertGreater(report["total"], 0)
        self.assertEqual(report["killed"] + len(report["survivors"]), report["total"])
        unexpected = [s for s in report["survivors"]
                      if not any(k in s for k in H.EXPECTED_SURVIVORS)]
        self.assertEqual(unexpected, [],
                         "surviving AST mutants (input-grid gaps?): " + "; ".join(unexpected))


class TracerTests(unittest.TestCase):
    def test_tracer_records_subject_lines(self):
        signals, lt, fl = H._eval_inputs()[0]
        with H._LineTracer([H.EM.__file__]) as tracer:
            H.EM.evaluate(signals, loop_threshold=lt, failure_limit=fl)
        report = H._coverage_report(tracer)
        self.assertGreater(report["emergencies"]["hit"], 0)
        self.assertGreater(report["emergencies"]["pct"], 0.0)


if __name__ == "__main__":
    unittest.main()
