"""tests/test_metacog_service.py — the metacognitive tools and skills, in the app.

`tests/test_metacog.py` tests the arithmetic. This tests the thing the assistant
actually reaches for: the tools registered in the real service, the skills that
compose them, and the workspace confinement that applies to all of it.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from custom_jarvis import plan_state
from custom_jarvis.planner import PlanStep
from custom_jarvis.service import CustomService


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        checkpoint = patch.object(plan_state, "FOLDER", self.base / "plan-state")
        checkpoint.start()
        self.addCleanup(checkpoint.stop)
        # Executing real tools notes their usage, and usage persists through
        # config_manager into config/api_keys.json — the owner's real settings
        # file. Point it at the temp workspace like plan_state above, or the
        # suite leaves a stray host file behind (scripts/verify.py exit 3).
        from memory import config_manager as settings
        settings_dir = self.base / "config"
        settings_dir.mkdir()
        for attr, value in (("CONFIG_DIR", settings_dir),
                            ("CONFIG_FILE", settings_dir / "api_keys.json")):
            patcher = patch.object(settings, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Usage notes flush on a writer thread (and at exit); drain the queue
        # while the temp settings path is still patched, so no late write can
        # land in the real config after these cleanups restore it.
        from core import tool_usage
        self.addCleanup(tool_usage.settle, 2.0)
        self.workspace = self.base / "ws"
        self.workspace.mkdir()
        (self.workspace / "app.py").write_text(
            "def main():\n"
            "    # TODO: remove the debug print\n"
            "    print('debug')\n"
            "    return 1\n",
            encoding="utf-8",
        )
        (self.workspace / "config.py").write_text(
            'API_KEY = "abcd1234efgh5678"\nname = "ultron"\n', encoding="utf-8")
        (self.workspace / "notes.md").write_text("# notes\nno secrets here\n",
                                                 encoding="utf-8")
        self.service = CustomService(self.base / "state", approval=lambda *_a: True)
        self.service.perform("set_workspace", {"path": str(self.workspace)})

    def tearDown(self):
        self.temp.cleanup()

    def tool(self, name, **arguments):
        return self.service.perform("tool", {"name": name, "arguments": arguments})

    def skill(self, identity, **extra):
        return self.service.perform("run_skill", {"id": identity, **extra})


class CheckpointControls(Base):
    def test_discard_requires_confirmation_and_removes_only_the_saved_plan(self):
        folder = self.base / "plan-state"
        step = PlanStep(1, "write", "write_file", {"path": "new.txt", "content": "x"})
        record = {
            "goal": "write a file",
            "workspace": str(self.workspace.resolve()),
            "current_step_index": 0,
            "steps": [step.to_dict()],
        }
        with patch.object(plan_state, "FOLDER", folder):
            self.assertTrue(plan_state.save(record))
            self.service.approve = lambda *_args: False
            with self.assertRaisesRegex(ValueError, "approval was denied"):
                self.service.perform("discard_checkpoint", {})
            self.assertIsNotNone(plan_state.load())

            self.service.approve = lambda *_args: True
            result = self.service.perform("discard_checkpoint", {})
            self.assertTrue(result["discarded"])
            self.assertIsNone(plan_state.load())


class ToolsRegistered(Base):
    def test_metacognitive_tools_are_registered(self):
        names = {row["name"] for row in self.service.perform("list_tools", {})}
        for expected in ("meta_tool_opportunities", "build_meta_tool",
                         "record_prediction", "resolve_prediction", "open_predictions",
                         "calibration_report", "coverage_report", "record_lesson", "recall_lessons",
                         "record_attempt", "choose_strategy", "self_review", "decide"):
            self.assertIn(expected, names)

    def test_the_two_workspace_tools_are_there(self):
        names = {row["name"] for row in self.service.perform("list_tools", {})}
        self.assertIn("search_text", names)
        self.assertIn("measure_code", names)


class RoundTrip(Base):
    def test_a_prediction_is_recorded_resolved_and_scored(self):
        recorded = self.tool("record_prediction", claim="the tests pass",
                            confidence=0.8, domain="ci")
        self.assertTrue(recorded["success"], recorded.get("error"))
        identifier = json.loads(recorded["output"])["id"]

        self.assertTrue(self.tool("resolve_prediction", id=identifier,
                                  outcome="correct")["success"])
        report = json.loads(self.tool("calibration_report")["output"])
        self.assertEqual(report["n"], 1)
        self.assertEqual(report["hits"], 1)
        self.assertLess(report["lower_bound"], 0.9)

    def test_coverage_tool_reports_domains_without_evidence(self):
        result = self.tool("coverage_report", domains=["windows", "browser"])
        self.assertTrue(result["success"], result.get("error"))
        rows = json.loads(result["output"])["domains"]
        self.assertEqual([row["status"] for row in rows],
                         ["no_evidence", "no_evidence"])

    def test_calibration_tool_accepts_a_recent_window(self):
        recorded = self.tool("record_prediction", claim="the latest build passes",
                             confidence=0.8, domain="ci")
        identifier = json.loads(recorded["output"])["id"]
        self.assertTrue(self.tool("resolve_prediction", id=identifier,
                                  outcome="correct")["success"])
        result = self.tool("calibration_report", domain="ci", days=30)
        self.assertTrue(result["success"], result.get("error"))
        report = json.loads(result["output"])
        self.assertEqual(report["window_days"], 30)
        self.assertEqual(report["n"], 1)

    def test_the_ledger_lives_beside_the_service_state(self):
        self.tool("record_prediction", claim="x", confidence=0.5)
        self.service.metacog.flush()  # batched writes land on flush/timer/exit
        self.assertTrue((self.base / "state" / "metacog.json").exists())

    def test_a_lesson_can_be_recalled(self):
        self.assertTrue(self.tool("record_lesson", trigger="running the test suite",
                                  mistake="assumed it was green",
                                  rule="run it before claiming it passes")["success"])
        rows = json.loads(self.tool("recall_lessons", task="run the tests")["output"])
        self.assertEqual(rows[0]["rule"], "run it before claiming it passes")

    def test_a_bad_outcome_is_a_clean_failure_not_a_crash(self):
        recorded = self.tool("record_prediction", claim="x", confidence=0.5)
        identifier = json.loads(recorded["output"])["id"]
        failed = self.tool("resolve_prediction", id=identifier, outcome="maybe")
        self.assertFalse(failed["success"])
        self.assertIn("correct", str(failed.get("error")))

    def test_open_predictions_lists_only_unresolved_claims(self):
        self.tool("record_prediction", claim="unresolved", confidence=0.4)
        rows = json.loads(self.tool("open_predictions")["output"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["claim"], "unresolved")


class WorkspaceTools(Base):
    def test_search_text_finds_a_planted_marker(self):
        result = self.tool("search_text", path=str(self.workspace), query="TODO")
        self.assertTrue(result["success"], result.get("error"))
        data = json.loads(result["output"])
        self.assertEqual(data["hits"][0]["file"], "app.py")
        self.assertEqual(data["hits"][0]["line"], 2)

    def test_search_text_treats_the_query_as_literal_by_default(self):
        result = self.tool("search_text", path=str(self.workspace), query="print('")
        self.assertTrue(result["success"])
        self.assertEqual(len(json.loads(result["output"])["hits"]), 1)

    def test_search_text_reports_a_bad_pattern(self):
        result = self.tool("search_text", path=str(self.workspace),
                           query="(unclosed", regex=True)
        self.assertFalse(result["success"])
        self.assertIn("compile", result["error"])

    def test_measure_code_counts_files_and_lines(self):
        data = json.loads(self.tool("measure_code", path=str(self.workspace))["output"])
        self.assertEqual(data["files"], 3)
        self.assertIn(".py", data["languages"])
        self.assertGreaterEqual(data["lines"], 7)

    def test_measure_code_leaves_no_file_open(self):
        # `sum(1 for _ in path.open("rb"))` never closed what it opened; the handle lived
        # until a collection, and on Windows a handle that is still open blocks the rename
        # or delete of that file.
        import gc
        import warnings
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            self.tool("measure_code", path=str(self.workspace))
            gc.collect()
        leaked = [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)]
        self.assertEqual(leaked, [])

    def test_measure_code_is_bounded(self):
        data = json.loads(self.tool("measure_code", path=str(self.workspace),
                                    max_files=1)["output"])
        self.assertEqual(data["files"], 1)
        self.assertTrue(data["truncated"])

    def test_a_path_outside_the_workspace_is_refused(self):
        result = self.tool("search_text", path=str(self.base), query="TODO")
        self.assertFalse(result["success"])
        self.assertIn("workspace", str(result.get("error")).lower())


class Skills(Base):
    NEEDS_GIT = ("debug_context", "release_checklist")

    def test_every_new_skill_is_listed(self):
        listed = {row["id"]: row for row in self.service.perform("list_skills", {})}
        for identity in ("meta_preflight", "meta_confidence", "meta_lessons_digest",
                         "meta_strategy_brief", "meta_debrief", "code_size",
                         "biggest_files", "todo_scan", "secret_scan",
                         "test_gap_scan", "debug_context", "release_checklist",
                         "docs_freshness"):
            self.assertIn(identity, listed)

    def test_the_skills_that_need_nothing_are_applicable_in_a_plain_folder(self):
        listed = {row["id"]: row for row in self.service.perform("list_skills", {})}
        for identity, row in listed.items():
            if identity in self.NEEDS_GIT:
                continue
            if identity.startswith("meta_") or identity in (
                    "code_size", "biggest_files", "todo_scan", "secret_scan",
                    "test_gap_scan", "docs_freshness"):
                self.assertTrue(row["applicable"], f"{identity}: {row['reason']}")

    def test_a_skill_that_needs_git_says_so_instead_of_failing_later(self):
        listed = {row["id"]: row for row in self.service.perform("list_skills", {})}
        for identity in self.NEEDS_GIT:
            row = listed[identity]
            self.assertFalse(row["applicable"], identity)
            self.assertIn(".git", row["reason"])

    def test_a_meta_skill_runs_and_returns_its_steps(self):
        result = self.skill("meta_confidence")
        self.assertTrue(result["success"], result)
        steps = result.get("plan", {}).get("steps") or result.get("steps") or []
        self.assertGreaterEqual(len(steps), 2)
        for step in steps:
            self.assertTrue(step["tool_name"])
            self.assertEqual(step["status"], "completed")

    def test_a_meta_skill_works_on_an_empty_record(self):
        # The first run of a fresh install: it must answer "nothing yet" rather
        # than fail.
        result = self.skill("meta_debrief")
        self.assertTrue(result["success"], result)

    def test_todo_scan_finds_the_marker(self):
        result = self.skill("todo_scan")
        self.assertTrue(result["success"], result)
        self.assertIn("app.py", json.dumps(result))

    def test_secret_scan_finds_the_key_and_ignores_the_prose(self):
        result = self.skill("secret_scan")
        self.assertTrue(result["success"], result)
        blob = json.dumps(result)
        self.assertIn("config.py", blob)
        self.assertNotIn("notes.md", blob)

    def test_code_size_measures_the_workspace(self):
        result = self.skill("code_size")
        self.assertTrue(result["success"], result)
        self.assertIn("lines", json.dumps(result))

    def test_a_meta_skill_needs_a_workspace_like_every_other(self):
        # `select_workspace` refuses None (it needs a real directory), so the
        # engine's workspace is cleared directly — the state a fresh install is
        # in before the user picks a folder.
        self.service.control.engine.workspace = None
        with self.assertRaises(ValueError):
            self.service.perform("run_skill", {"id": "meta_confidence"})


class MetaToolOpportunityRadar(Base):
    def _observe_repeated_read_sequence(self):
        steps = [
            {"tool_name": "background_status", "tool_args": {}},
            {"tool_name": "vision_capability_status", "tool_args": {}},
        ]
        for _ in range(3):
            result = self.service.planner.execute(
                "Read local background and vision capability status",
                prepared_steps=steps,
            )
            self.assertTrue(
                all(step.status.value == "completed" for step in result.plan.steps),
                result.final_message,
            )
            self.assertEqual(len(result.plan.workflow_observations), 2)
            self.assertNotIn("workflow_observations", result.plan.to_dict())

    def _candidate(self):
        report = self.tool("meta_tool_opportunities")
        self.assertTrue(report["success"], report.get("error"))
        data = json.loads(report["output"])
        return next(
            row for row in data["candidates"]
            if row["tools"] == ["background_status", "vision_capability_status"]
        )

    def test_radar_starts_empty_and_is_read_only(self):
        self.service.approval_override = lambda *_args: False
        result = self.tool("meta_tool_opportunities")
        self.assertTrue(result["success"], result.get("error"))
        self.assertEqual(json.loads(result["output"])["candidates"], [])

    def test_repeated_successful_plans_produce_an_approval_ready_pack(self):
        self._observe_repeated_read_sequence()
        candidate = self._candidate()
        self.assertEqual(candidate["successful_repeats"], 3)
        self.assertTrue(candidate["buildable"])
        self.assertEqual(len(candidate["proposed_pack"]["steps"]), 2)

        built = self.tool(
            "build_meta_tool",
            candidate_id=candidate["candidate_id"],
            pack=candidate["proposed_pack"],
        )
        self.assertTrue(built["success"], built.get("error"))
        data = json.loads(built["output"])
        self.assertTrue(data["installed"])
        from custom_jarvis.skills import unregister
        self.addCleanup(unregister, data["id"])
        self.assertFalse(data["code_generated"])
        self.assertTrue(data["read_only"])
        self.assertEqual(data["scope"], "local_state_only")
        self.assertFalse(data["shipped_to_github"])
        listed = self.service.perform("list_skills", {})
        self.assertTrue(any(row["id"] == data["id"] for row in listed))

    def test_build_is_denied_without_approval(self):
        self._observe_repeated_read_sequence()
        candidate = self._candidate()
        self.service.approval_override = lambda *_args: False
        result = self.tool(
            "build_meta_tool",
            candidate_id=candidate["candidate_id"],
            pack=candidate["proposed_pack"],
        )
        self.assertFalse(result["success"])
        target = self.service.packs_dir / "skills" / (candidate["skill_id"] + ".json")
        self.assertFalse(target.exists())

    def test_altered_pack_is_rejected_even_when_approval_is_granted(self):
        self._observe_repeated_read_sequence()
        candidate = self._candidate()
        altered = dict(candidate["proposed_pack"])
        altered["steps"] = list(altered["steps"])
        altered["steps"][0] = {"tool": "background_status", "args": {"path": "../../secret"}}
        result = self.tool(
            "build_meta_tool",
            candidate_id=candidate["candidate_id"],
            pack=altered,
        )
        self.assertFalse(result["success"])
        target = self.base / "state" / "skills" / (candidate["skill_id"] + ".json")
        self.assertFalse(target.exists())

    def test_unknown_model_generated_tool_names_are_not_stored(self):
        from types import SimpleNamespace

        plan = SimpleNamespace(workflow_observations=[
            {"tool_name": "background_status", "execution_time": 0.1, "success": True},
            {"tool_name": "private_secret_like_tool", "execution_time": 0.1, "success": False},
            {"tool_name": "vision_capability_status", "execution_time": 0.1, "success": True},
        ])
        self.service._record_workflow_pattern(plan)
        self.assertEqual(self.service.store.workflow_patterns(), [])

    def test_restored_completed_steps_are_not_counted_as_new_observations(self):
        from types import SimpleNamespace

        plan = SimpleNamespace(
            steps=[
                SimpleNamespace(tool_name="background_status", status="completed"),
                SimpleNamespace(tool_name="vision_capability_status", status="completed"),
            ],
            workflow_observations=[
                {"tool_name": "ship_status", "execution_time": 0.1, "success": True},
            ],
        )
        self.service._record_workflow_pattern(plan)
        self.assertEqual(self.service.store.workflow_patterns(), [])

    def test_attempted_skipped_step_is_recorded_as_a_failure(self):
        from types import SimpleNamespace

        plan = SimpleNamespace(
            steps=[
                SimpleNamespace(tool_name="background_status", status="completed"),
                SimpleNamespace(tool_name="vision_capability_status", status="skipped"),
            ],
            workflow_observations=[
                {"tool_name": "background_status", "execution_time": 0.1, "success": True},
                {"tool_name": "vision_capability_status", "execution_time": 0.2, "success": False},
            ],
        )
        self.service._record_workflow_pattern(plan)
        row = next(
            item for item in self.service.store.workflow_patterns()
            if item["tools"] == ["background_status", "vision_capability_status"]
        )
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["successes"], 0)

    def test_preview_plans_do_not_create_learning_patterns(self):
        steps = [
            {"tool_name": "background_status", "tool_args": {}},
            {"tool_name": "vision_capability_status", "tool_args": {}},
        ]
        self.service.planner.execute(
            "Preview local capability status",
            prepared_steps=steps,
            plan_only=True,
        )
        self.assertEqual(self.service.store.workflow_patterns(), [])

class ExplicitPlans(Base):
    def _plan(self, operation, path="planned.txt", save_checkpoint=False):
        payload = {
            "goal": "Create a small report file",
            "steps": [{
                "tool_name": "write_file",
                "description": "Write the report",
                "tool_args": {"path": path, "content": "prototype report"},
                "approval_recorded": True,
            }],
        }
        if save_checkpoint:
            payload["save_checkpoint"] = True
        return self.service.perform(operation, payload)

    def test_preview_plan_does_not_execute_or_trust_prior_approval(self):
        result = self._plan("preview_plan")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["total_steps_executed"], 0)
        self.assertFalse((self.workspace / "planned.txt").exists())
        self.assertFalse(result["plan"]["steps"][0]["approval_recorded"])

    def test_execute_plan_runs_registered_tool_through_approval_gate(self):
        calls = []
        self.service.approval_override = lambda name, args: calls.append(name) or True
        result = self._plan("execute_plan")
        self.assertTrue(result["success"], result)
        self.assertEqual((self.workspace / "planned.txt").read_text(encoding="utf-8"), "prototype report")
        self.assertIn("write_file", calls)

    def test_saved_plan_forms_include_the_selected_workspace(self):
        self.service.approval_override = lambda *_args: True
        saved = []
        original = self.service.store.checkpoint

        def capture(identity, status, plan):
            saved.append(plan)
            return original(identity, status, plan)

        with patch.object(self.service.store, "checkpoint", side_effect=capture):
            result = self._plan("execute_plan", save_checkpoint=True)
        expected = str(self.workspace.resolve())
        self.assertEqual(result["plan"]["workspace"], expected)
        self.assertEqual(saved[0]["workspace"], expected)
        self.assertEqual(saved[-1]["plan"]["workspace"], expected)

    def test_denied_plan_action_does_not_mutate_workspace(self):
        self.service.approval_override = lambda *_args: False
        result = self._plan("execute_plan", path="denied.txt")
        self.assertFalse(result["success"], result)
        self.assertFalse((self.workspace / "denied.txt").exists())

    def test_plan_rejects_unknown_tools_and_unbounded_step_lists(self):
        with self.assertRaisesRegex(ValueError, "unknown tool"):
            self.service.perform("preview_plan", {
                "goal": "do something",
                "steps": [{"tool_name": "execute_arbitrary_code", "tool_args": {}}],
            })
        with self.assertRaisesRegex(ValueError, "between 1 and"):
            self.service.perform("preview_plan", {"goal": "too many", "steps": []})

    def test_preview_never_accepts_checkpoint_persistence(self):
        with self.assertRaisesRegex(ValueError, "never persists"):
            self._plan("preview_plan", save_checkpoint=True)




if __name__ == "__main__":
    unittest.main()
