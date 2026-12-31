"""Durable task-DAG executor: runs validated graphs, resumes safely (#163).

custom_jarvis/task_dag.py defines and validates the graph; this module
executes it. The executor is deliberately tool-agnostic — the caller
injects `run_tool(node) -> result` — so the same loop can drive the
planner's ToolRegistry today and the gateway tomorrow without either
side knowing the other's types.

Semantics, all fail-closed:

* an invalid graph (validate_dag errors) raises ValueError before
  anything runs;
* nodes run level by level (levels() generations are parallel-safe by
  construction; `parallel=True` runs a level in a thread pool — the
  injected run_tool must then be thread-safe);
* a node runs only when every dependency completed (here or in a
  previous, resumed run); failed/unverified/timed-out dependencies
  block their transitive dependents, never silently skip them;
* retry happens only up to max_attempts for a node whose idempotency
  is *known* True (TaskNode.safe_to_auto_retry). A TimeoutError from
  run_tool is an outcome_unknown: the effect may already have
  happened, so it is retried only under that same known-idempotent
  rule (the #148 rule, at graph level);
* when capability contracts are supplied, each node is validate_call'd
  before running — an unknown tool or missing required argument is a
  refusal, not an execution;
* when an AuthRegistry is supplied, each node runs under a freshly
  minted AuthorizationContext bound to (tool, args); a context that
  does not validate stops that node before run_tool is called;
* a node with a postcondition label runs the injected verifier
  (verifier(node, result) -> bool) after execution. No verifier
  wired, or verifier says no -> status "unverified", dependents
  blocked. "Executed" is never reported as "verified".

Resume: pass `completed=` (node ids, or a checkpoint dict from a
previous DagResult.to_checkpoint()) and those nodes are marked
completed without re-running — completed non-idempotent work is
never repeated. `on_checkpoint(state)` fires after every node reaches
a terminal status with a JSON-safe dict; persisting it (plan_state or
elsewhere) is the caller's choice.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from core.capability_contract import validate_call
from custom_jarvis.task_dag import levels, validate_dag

COMPLETED = "completed"
FAILED = "failed"
BLOCKED = "blocked"
UNVERIFIED = "unverified"
OUTCOME_UNKNOWN = "outcome_unknown"
CANCELLED = "cancelled"

_OK_STATUSES = frozenset({COMPLETED})


@dataclass
class DagResult:
    """Terminal state of one executor run, per node id."""

    task_id: str
    statuses: dict = field(default_factory=dict)
    attempts: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)  # in-memory only; never checkpointed
    cancelled: bool = False  # a cancel event stopped new work from starting

    @property
    def ok(self) -> bool:
        """True when every node completed (here or in a resumed run)."""
        return bool(self.statuses) and all(
            status in _OK_STATUSES for status in self.statuses.values())

    def to_checkpoint(self) -> dict:
        """JSON-safe resume state: who finished, who did not, and how often tried."""
        return {
            "task_id": self.task_id,
            "statuses": dict(self.statuses),
            "attempts": dict(self.attempts),
            "errors": dict(self.errors),
            "cancelled": self.cancelled,
        }


# plan_state's durable-store vocabulary (custom_jarvis/plan_state.py).
_PLAN_STATUS = {
    COMPLETED: "completed",
    FAILED: "failed",
    OUTCOME_UNKNOWN: "failed",   # may have happened; certainly not completed
    BLOCKED: "pending",          # never ran; a resume may still attempt it
    UNVERIFIED: "pending",       # ran, not proven; a resume must re-verify
    CANCELLED: "pending",        # never ran; a resume may still attempt it
}


def plan_record_from_checkpoint(checkpoint, nodes, *, goal="") -> dict:
    """Convert an executor checkpoint to a plan_state record (#163).

    One step per node, in node order: `description` carries the node
    id (the resume key — plan_state has no node column), tool_name and
    tool_args come from the node, and the executor status maps into
    plan_state's vocabulary (blocked/unverified become pending: never
    completed, still resumable). The record passes plan_state's own
    `_valid_record` after a save/load round trip.
    """
    statuses = {}
    if isinstance(checkpoint, dict):
        statuses = checkpoint.get("statuses") or {}
    if not goal and isinstance(checkpoint, dict):
        goal = str(checkpoint.get("task_id") or "")
    steps = []
    completed_count = 0
    for index, node in enumerate(nodes, start=1):
        status = _PLAN_STATUS.get(statuses.get(node.node_id, "pending"),
                                  "pending")
        if status == "completed":
            completed_count += 1
        steps.append({
            "step_id": index,
            "description": str(node.node_id),
            "tool_name": str(node.tool_name),
            "tool_args": dict(node.args or {}),
            "status": status,
            "approval_recorded": False,
        })
    return {
        "goal": str(goal),
        "steps": steps,
        "current_step_index": completed_count,
        "saved": time.time(),
    }


def completed_from_plan_record(record) -> set:
    """Node ids a plan_state record says already completed.

    Inverse of plan_record_from_checkpoint: description is the node
    id, status "completed" is the only completed state. Anything
    malformed yields an empty set — resume must never skip work on a
    guess.
    """
    if not isinstance(record, dict):
        return set()
    done = set()
    for row in record.get("steps") or ():
        if isinstance(row, dict) and row.get("status") == "completed":
            node_id = str(row.get("description") or "")
            if node_id:
                done.add(node_id)
    return done


def completed_from_checkpoint(state) -> set:
    """Node ids a checkpoint dict (or DagResult) says already completed."""
    if state is None:
        return set()
    if hasattr(state, "statuses"):
        state = state.to_checkpoint()
    if not isinstance(state, dict):
        return set()
    return {node_id for node_id, status in (state.get("statuses") or {}).items()
            if status == COMPLETED}


def _result_ok(result) -> bool:
    """The run_tool result protocol: .success attr, dict flag, or bare bool."""
    if isinstance(result, bool):
        return result
    if isinstance(result, dict):
        return bool(result.get("success", True))
    success = getattr(result, "success", None)
    return bool(success) if success is not None else result is not None


def _result_error(result) -> str:
    if isinstance(result, dict):
        return str(result.get("error") or "tool reported failure")
    error = getattr(result, "error", None)
    return str(error) if error else "tool reported failure"


class DagExecutor:
    """Execute a validated TaskNode graph through an injected run_tool."""

    def __init__(self, run_tool, *, contracts=None, auth_registry=None,
                 principal="owner", verifier=None, on_checkpoint=None,
                 completed=(), task_id="dag", parallel=False,
                 cancel_event=None):
        self._run_tool = run_tool
        self._contracts = contracts
        self._auth = auth_registry
        self._principal = principal
        self._verifier = verifier
        self._on_checkpoint = on_checkpoint
        self._completed = completed_from_checkpoint(completed) \
            if isinstance(completed, (dict, DagResult)) else set(completed or ())
        self._task_id = str(task_id)
        self._parallel = bool(parallel)
        # Cooperative cancellation (#163): threads cannot be killed, so
        # cancel means "start no new work". Nodes already running finish
        # and report their real outcome; unstarted nodes are marked
        # cancelled — the executor never claims a running node stopped.
        self._cancel = cancel_event
        # Serializes on_checkpoint callbacks: in parallel runs several
        # workers finish at once, and checkpoint persistence (file writes)
        # must not interleave.
        self._checkpoint_lock = threading.Lock()

    # -- per-node gates ---------------------------------------------------

    def _refusal(self, node) -> str:
        """Pre-flight refusal reason for this node, or "" when it may run."""
        if self._contracts is not None:
            decision = validate_call(self._contracts.get(node.tool_name),
                                     dict(node.args or {}))
            if not decision.allow:
                return "contract refusal: " + "; ".join(decision.violations)
        if self._auth is not None:
            from core.auth_context import mint

            ctx = self._auth.issue(mint(
                task_id=self._task_id, principal=self._principal,
                capability_id=node.tool_name, action="execute",
                args=dict(node.args or {}),
                approval_receipt=f"dag:{node.node_id}",
                operation_id=f"{self._task_id}:{node.node_id}"))
            ok, why = self._auth.validate(
                ctx, capability_id=node.tool_name, action="execute",
                args=dict(node.args or {}))
            if not ok:
                return f"authorization refused: {why}"
        return ""

    # -- single node --------------------------------------------------------

    def _attempt(self, node, result: DagResult) -> str:
        """Run one node (with its retry budget); return its terminal status."""
        refusal = self._refusal(node)
        if refusal:
            result.errors[node.node_id] = refusal
            return FAILED
        budget = node.max_attempts if node.safe_to_auto_retry else 1
        status = FAILED
        for attempt in range(max(1, budget)):
            if attempt and self._cancel_requested():
                result.errors[node.node_id] = "cancelled between attempts"
                result.cancelled = True
                return CANCELLED
            result.attempts[node.node_id] = result.attempts.get(node.node_id, 0) + 1
            try:
                outcome = self._run_tool(node)
            except TimeoutError as exc:
                result.errors[node.node_id] = f"outcome unknown (timeout): {exc}"
                status = OUTCOME_UNKNOWN
                continue  # loop re-checks budget: unknown outcome retries only if known-idempotent
            if _result_ok(outcome):
                result.outputs[node.node_id] = outcome
                status = self._postcondition(node, result, outcome)
                if status == COMPLETED:
                    result.errors.pop(node.node_id, None)
                return status
            result.errors[node.node_id] = _result_error(outcome)
            status = FAILED
        return status

    def _postcondition(self, node, result: DagResult, outcome) -> str:
        """Verify a successful execution when the node demands a postcondition."""
        if not node.postcondition:
            return COMPLETED
        if self._verifier is None:
            result.errors[node.node_id] = (
                f"postcondition '{node.postcondition}' has no verifier wired")
            return UNVERIFIED
        if self._verifier(node, outcome):
            return COMPLETED
        result.errors[node.node_id] = (
            f"postcondition '{node.postcondition}' not satisfied")
        return UNVERIFIED

    # -- graph run ----------------------------------------------------------

    def _deps_satisfied(self, node, result: DagResult) -> bool:
        return all(result.statuses.get(dep) in _OK_STATUSES
                   for dep in node.depends_on)

    def _cancel_requested(self) -> bool:
        return self._cancel is not None and self._cancel.is_set()

    def _mark_cancelled(self, result: DagResult, node) -> None:
        result.statuses[node.node_id] = CANCELLED
        result.errors[node.node_id] = "cancelled before execution"
        result.cancelled = True

    def _run_node(self, node, result: DagResult) -> None:
        if node.node_id in self._completed:
            result.statuses[node.node_id] = COMPLETED
        elif self._cancel_requested():
            self._mark_cancelled(result, node)
        elif not self._deps_satisfied(node, result):
            result.statuses[node.node_id] = BLOCKED
            result.errors[node.node_id] = "dependency did not complete"
        else:
            result.statuses[node.node_id] = self._attempt(node, result)
        if self._on_checkpoint is not None:
            with self._checkpoint_lock:
                self._on_checkpoint(result.to_checkpoint())

    def run(self, nodes) -> DagResult:
        """Validate, then execute level by level. Raises ValueError if invalid."""
        nodes = list(nodes)
        errors = validate_dag(nodes)
        if errors:
            raise ValueError("invalid task graph: " + "; ".join(errors))
        result = DagResult(task_id=self._task_id)
        for node_id in self._completed:
            result.statuses[node_id] = COMPLETED
        graph_levels = list(levels(nodes))
        for index, level in enumerate(graph_levels):
            runnable = [n for n in level if n.node_id not in result.statuses]
            if runnable and self._cancel_requested():
                # Start no new work: this level and every later level are
                # cancelled sight unseen (in-flight nodes from an earlier
                # parallel level have already reported real outcomes).
                for node in runnable:
                    self._mark_cancelled(result, node)
                for later_level in graph_levels[index + 1:]:
                    for node in later_level:
                        if node.node_id not in result.statuses:
                            self._mark_cancelled(result, node)
                if self._on_checkpoint is not None:
                    with self._checkpoint_lock:
                        self._on_checkpoint(result.to_checkpoint())
                break
            if self._parallel and len(runnable) > 1:
                with ThreadPoolExecutor(max_workers=len(runnable)) as pool:
                    list(pool.map(lambda n: self._run_node(n, result), runnable))
            else:
                for node in runnable:
                    self._run_node(node, result)
        return result
