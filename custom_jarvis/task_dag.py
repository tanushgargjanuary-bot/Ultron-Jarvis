"""Durable dependency-aware task DAG: model + validation (issue #163).

The planner's Plan is an ordered step list; issue #163 needs a task
graph that can run independent steps concurrently, serialize resource
conflicts, and resume after restart without re-running completed
non-idempotent work. This module is the graph core that executor will
consume:

* TaskNode — stable id, tool, dependency ids, exclusive resource keys,
  a postcondition label, idempotency class, retry budget, deadline;
* validate_dag — rejects duplicate ids, dangling dependencies,
  self-dependencies and cycles, and flags resource conflicts *within*
  one parallel level (those nodes must be serialized by construction,
  not discovered at runtime);
* levels — topological generations: every node in a level has all
  dependencies in earlier levels, so a level is a parallel-safe batch.

Checkpoint/resume semantics live in custom_jarvis/plan_state.py
(existing, hardened); this module deliberately does not invent a
second state store. The executor loop over these nodes is
custom_jarvis/task_dag_executor.py; until the planner consumes that
executor directly, converting executor checkpoints into plan_state
rows remains the caller's job.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TaskNode:
    """One unit of work in the task graph."""

    node_id: str
    tool_name: str
    args: dict = field(default_factory=dict)  # exact arguments the tool runs with
    depends_on: tuple = ()
    resources: tuple = ()          # exclusive locks, e.g. ("file:/ws/a.txt",)
    postcondition: str = ""        # verifier label; "" = unverified
    idempotent: bool | None = None  # None = unknown -> treated as not safe to auto-retry
    max_attempts: int = 1
    timeout_s: float | None = None

    @property
    def safe_to_auto_retry(self) -> bool:
        return self.idempotent is True and self.max_attempts > 1


def _index_nodes(nodes) -> tuple[dict, list[str]]:
    """Map id -> node, collecting duplicate/missing-id errors."""
    by_id: dict[str, TaskNode] = {}
    errors: list[str] = []
    for node in nodes:
        if not node.node_id:
            errors.append("a node has no id")
            continue
        if node.node_id in by_id:
            errors.append(f"duplicate node id: {node.node_id}")
        by_id[node.node_id] = node
    return by_id, errors


def _dependency_errors(nodes, by_id) -> list[str]:
    errors: list[str] = []
    for node in nodes:
        for dep in node.depends_on:
            if dep == node.node_id:
                errors.append(f"{node.node_id} depends on itself")
            elif dep not in by_id:
                errors.append(f"{node.node_id} depends on missing node {dep}")
    return errors


def _has_cycle(nodes) -> bool:
    """Kahn's algorithm; leftovers are in or under a cycle."""
    indegree = {n.node_id: 0 for n in nodes}
    children: dict[str, list[str]] = {n.node_id: [] for n in nodes}
    for node in nodes:
        for dep in set(node.depends_on):
            indegree[node.node_id] += 1
            children[dep].append(node.node_id)
    ready = [nid for nid, deg in indegree.items() if deg == 0]
    seen = 0
    while ready:
        nid = ready.pop()
        seen += 1
        for child in children[nid]:
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
    return seen != len(nodes)


def _resource_conflicts(nodes) -> list[str]:
    """Exclusive resources claimed twice inside one parallel level."""
    errors: list[str] = []
    for depth, level in enumerate(levels(nodes)):
        owners: dict[str, str] = {}
        for node in level:
            for resource in node.resources:
                if resource in owners:
                    errors.append(
                        f"resource {resource} claimed by both "
                        f"{owners[resource]} and {node.node_id} "
                        f"at parallel level {depth}")
                owners[resource] = node.node_id
    return errors


def validate_dag(nodes) -> list[str]:
    """Structural errors; empty list means the graph may execute."""
    nodes = list(nodes)
    by_id, errors = _index_nodes(nodes)
    errors += _dependency_errors(nodes, by_id)
    if errors:
        return errors
    if _has_cycle(nodes):
        return ["dependency cycle detected"]
    return _resource_conflicts(nodes)


def levels(nodes) -> list[list[TaskNode]]:
    """Topological generations; each level is a parallel-safe batch."""
    nodes = list(nodes)
    by_id = {n.node_id: n for n in nodes}
    placed: set[str] = set()
    remaining = dict(by_id)
    out: list[list[TaskNode]] = []
    while remaining:
        ready = [n for n in remaining.values()
                 if all(dep in placed for dep in n.depends_on)]
        if not ready:
            raise ValueError("dependency cycle or dangling dependency")
        ready.sort(key=lambda n: n.node_id)
        out.append(ready)
        for node in ready:
            placed.add(node.node_id)
            del remaining[node.node_id]
    return out
