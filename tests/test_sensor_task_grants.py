"""Issue #146: sensor grants are bound to (task, tool) at the gate.

policy.grant("sensor", ...) is process-global — traced 2026-12-29, its
only caller in the tree is scripts/proof_gate.py, and production never
grants, so sensor calls already parked per-call. The latent hole: any
future/internal grant would silently open every sensor tool to every
task. custom_gate now additionally requires a task-bound record
(grant_sensor_task), issued by app code only; task_id comes from the
app-built call object, never from model arguments.
"""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core import custom_gate, policy

# screen_process is a whole-tool SENSOR in today's policy table; a global
# policy.grant("sensor", ...) flips it to allow — the latent cross-task
# bypass this issue closes at the gate. (desktop_control/screenshot also
# classifies SENSOR, but the boundary guard upgrades it to GUARDED first.)
TOOL = "screen_process"
ARGS = {"action": "capture"}


class SensorTaskGrantTests(unittest.TestCase):
    def setUp(self):
        policy.revoke()
        self.executed = []
        self.confirm_calls = []

        async def handler(fc):
            self.executed.append(fc.name)
            return SimpleNamespace(id=fc.id, name=fc.name,
                                   response={"result": "ran"})

        def resp(id, name, response):
            return SimpleNamespace(id=id, name=name, response=response)

        self._handler, self._resp = handler, resp
        confirm_patch = patch("core.confirm.request",
                              side_effect=self._confirm)
        pending_patch = patch("core.confirm.pending_title",
                              return_value=None)
        confirm_patch.start()
        pending_patch.start()
        self.addCleanup(confirm_patch.stop)
        self.addCleanup(pending_patch.stop)
        self.addCleanup(policy.revoke)
        self.addCleanup(custom_gate.revoke_sensor_task, "task-1")
        self.addCleanup(custom_gate.revoke_sensor_task, "task-2")

    def _confirm(self, *args, **kwargs):
        self.confirm_calls.append(args)
        return "awaiting confirmation"

    def _run(self, fc):
        return asyncio.run(custom_gate.dispatch(
            fc, self._handler, None, self._resp))

    def _fc(self, task_id=None, args=None):
        fc = SimpleNamespace(id="1", name=TOOL, args=dict(args or ARGS))
        if task_id is not None:
            fc.task_id = task_id
        return fc

    def test_global_policy_grant_alone_no_longer_bypasses_the_gate(self):
        # Precondition: with the global grant, policy itself allows.
        policy.grant("sensor", 600)
        self.assertTrue(policy.decide(TOOL, ARGS).allow)
        self._run(self._fc())
        self.assertEqual(self.executed, [])
        self.assertEqual(len(self.confirm_calls), 1)  # parked for a human

    def test_task_bound_grant_executes_once(self):
        custom_gate.grant_sensor_task("task-1", TOOL, 600)
        self._run(self._fc(task_id="task-1"))
        print(f"::error::DIAG sensor-exec: {self.executed} confirms={len(self.confirm_calls)}")
        self.assertEqual(self.executed, [TOOL])
        self.assertEqual(self.confirm_calls, [])

    def test_wrong_task_is_denied(self):
        custom_gate.grant_sensor_task("task-1", TOOL, 600)
        self._run(self._fc(task_id="task-2"))
        self.assertEqual(self.executed, [])

    def test_wrong_tool_is_denied(self):
        custom_gate.grant_sensor_task("task-1", "some_other_sensor_tool", 600)
        self._run(self._fc(task_id="task-1"))
        self.assertEqual(self.executed, [])

    def test_revoked_grant_is_denied(self):
        custom_gate.grant_sensor_task("task-1", TOOL, 600)
        custom_gate.revoke_sensor_task("task-1")
        self._run(self._fc(task_id="task-1"))
        self.assertEqual(self.executed, [])

    def test_expired_grant_is_denied(self):
        custom_gate.grant_sensor_task("task-1", TOOL, 0)
        self._run(self._fc(task_id="task-1"))
        self.assertEqual(self.executed, [])

    def test_task_id_in_model_arguments_does_not_count(self):
        # A model-supplied "task_id" argument is not the app-built
        # call-object attribute the gate reads.
        custom_gate.grant_sensor_task("task-1", TOOL, 600)
        forged = dict(ARGS, task_id="task-1")
        self._run(self._fc(args=forged))
        self.assertEqual(self.executed, [])

    def test_routine_tools_unaffected(self):
        fc = SimpleNamespace(id="2", name="video_player",
                             args={"action": "play"})
        self._run(fc)
        self.assertEqual(self.executed, ["video_player"])


if __name__ == "__main__":
    unittest.main()
