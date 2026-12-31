"""#163: crash-resume end-to-end — kill a real process mid-DAG, resume.

The child runs a->b->c, persisting every checkpoint to plan_state in
a temp folder, and hangs inside b. The parent kills it (SIGKILL —
no cleanup runs), loads the persisted record, and resumes: `a` must
NOT run again, `b` (outcome unknown) re-runs, `c` runs, result ok.
"""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from custom_jarvis import plan_state
from custom_jarvis.task_dag import TaskNode
from custom_jarvis.task_dag_executor import (
    DagExecutor,
    completed_from_plan_record,
)
from custom_jarvis.tools import ToolResult

ROOT = Path(__file__).resolve().parents[1]

CHILD = '''
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from custom_jarvis import plan_state
from custom_jarvis.task_dag import TaskNode
from custom_jarvis.task_dag_executor import DagExecutor, plan_record_from_checkpoint
from custom_jarvis.tools import ToolResult

folder = Path(sys.argv[2]); log = Path(sys.argv[3])
nodes = [TaskNode("a", "tool"), TaskNode("b", "tool", depends_on=("a",)),
         TaskNode("c", "tool", depends_on=("b",))]

def run_tool(node):
    with log.open("a") as fh:
        fh.write(node.node_id + "\\n")
    if node.node_id == "b":
        time.sleep(120)  # the parent kills us here
    return ToolResult(True, output=node.node_id)

def on_checkpoint(cp):
    plan_state.save(plan_record_from_checkpoint(cp, nodes, goal="crash-test"), folder)

DagExecutor(run_tool, task_id="crash", on_checkpoint=on_checkpoint).run(nodes)
'''


def _nodes():
    return [TaskNode("a", "tool"),
            TaskNode("b", "tool", depends_on=("a",)),
            TaskNode("c", "tool", depends_on=("b",))]


class CrashResumeTests(unittest.TestCase):

    def test_killed_child_resumes_without_rerunning_finished_nodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "state"
            log = Path(tmp) / "exec.log"
            script = Path(tmp) / "child.py"
            script.write_text(CHILD, encoding="utf-8")
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            child = subprocess.Popen(
                [sys.executable, str(script), str(ROOT), str(folder), str(log)],
                cwd=str(ROOT), env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            # Wait until node a's checkpoint is durable, then SIGKILL.
            deadline = time.time() + 60
            record = None
            try:
                while time.time() < deadline:
                    record = plan_state.load(folder)
                    if record and completed_from_plan_record(record) == {"a"}:
                        break
                    if child.poll() is not None:
                        break
                    time.sleep(0.1)
                self.assertIsNotNone(record, "child never checkpointed a")
                self.assertEqual(completed_from_plan_record(record), {"a"})
            finally:
                if child.poll() is None:
                    child.kill()  # SIGKILL / TerminateProcess — no cleanup
                child.wait(timeout=30)

            ran_before = log.read_text(encoding="utf-8").split()
            self.assertEqual(ran_before, ["a", "b"])  # b started, never finished

            # Resume in THIS process from the dead child's durable record.
            def run_tool(node):
                with log.open("a") as fh:
                    fh.write(node.node_id + "\n")
                return ToolResult(True, output=node.node_id)

            result = DagExecutor(
                run_tool, task_id="crash",
                completed=completed_from_plan_record(record)).run(_nodes())
            self.assertTrue(result.ok, result.statuses)
            self.assertEqual(result.statuses["a"], "completed")

            final = log.read_text(encoding="utf-8").split()
            self.assertEqual(final.count("a"), 1)   # never re-run
            self.assertEqual(final.count("c"), 1)
            self.assertEqual(final, ["a", "b", "b", "c"])  # b re-ran (unknown)


if __name__ == "__main__":
    unittest.main()
