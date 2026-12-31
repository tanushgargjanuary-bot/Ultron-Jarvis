"""Issue #163 foundation: the task graph validates before anything runs.

Cycles, dangling dependencies, duplicate ids and same-level resource
conflicts are structural errors caught up front; levels() yields
parallel-safe generations in deterministic order.
"""

from __future__ import annotations

import unittest

from custom_jarvis.task_dag import TaskNode, levels, validate_dag


def n(node_id, deps=(), resources=(), **kw):
    return TaskNode(node_id=node_id, tool_name="tool", depends_on=tuple(deps),
                    resources=tuple(resources), **kw)


class TaskDagTests(unittest.TestCase):
    def test_linear_chain_levels(self):
        nodes = [n("a"), n("b", ["a"]), n("c", ["b"])]
        self.assertEqual(validate_dag(nodes), [])
        self.assertEqual([[x.node_id for x in lvl] for lvl in levels(nodes)],
                         [["a"], ["b"], ["c"]])

    def test_diamond_parallel_level(self):
        nodes = [n("a"), n("b", ["a"]), n("c", ["a"]), n("d", ["b", "c"])]
        self.assertEqual(validate_dag(nodes), [])
        lv = [[x.node_id for x in lvl] for lvl in levels(nodes)]
        self.assertEqual(lv, [["a"], ["b", "c"], ["d"]])

    def test_cycle_is_rejected(self):
        nodes = [n("a", ["b"]), n("b", ["a"])]
        self.assertTrue(any("cycle" in e for e in validate_dag(nodes)))

    def test_dangling_dependency_is_rejected(self):
        errors = validate_dag([n("a", ["ghost"])])
        self.assertTrue(any("missing" in e for e in errors))

    def test_duplicate_ids_are_rejected(self):
        errors = validate_dag([n("a"), n("a")])
        self.assertTrue(any("duplicate" in e for e in errors))

    def test_self_dependency_is_rejected(self):
        errors = validate_dag([n("a", ["a"])])
        self.assertTrue(any("itself" in e for e in errors))

    def test_same_level_resource_conflict_is_flagged(self):
        nodes = [n("a", resources=("file:/ws/x",)),
                 n("b", resources=("file:/ws/x",))]
        errors = validate_dag(nodes)
        self.assertTrue(any("resource" in e for e in errors))

    def test_serialized_resources_pass(self):
        nodes = [n("a", resources=("file:/ws/x",)),
                 n("b", ["a"], resources=("file:/ws/x",))]
        self.assertEqual(validate_dag(nodes), [])

    def test_unknown_idempotency_is_never_auto_retryable(self):
        self.assertFalse(n("a", max_attempts=3).safe_to_auto_retry)
        self.assertTrue(n("a", max_attempts=3, idempotent=True)
                        .safe_to_auto_retry)
        self.assertFalse(n("a", max_attempts=1, idempotent=True)
                         .safe_to_auto_retry)

    def test_levels_raise_on_cycle(self):
        with self.assertRaises(ValueError):
            levels([n("a", ["b"]), n("b", ["a"])])


if __name__ == "__main__":
    unittest.main()
