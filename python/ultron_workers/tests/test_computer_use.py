"""Safety-contract tests for the Ultron computer-use loop.

Fake screen/model/executor only: nothing here captures a real screen,
moves a real mouse, or calls a network model. Runnable under both
unittest and pytest (stdlib only):

    PYTHONPATH=python python -m unittest python.ultron_workers.tests.test_computer_use
    PYTHONPATH=python python -m pytest python/ultron_workers/tests/test_computer_use.py
"""

import hashlib
import threading
import unittest
from unittest import mock

from ultron_workers import computer_use
from ultron_workers.computer_use import (
    Action,
    ComputerUseError,
    ComputerUseSession,
    ExecutionInterrupted,
    PolicyGate,
    PyAutoGuiExecutor,
    PyAutoGuiScreen,
    ScreenFrame,
    parse_action,
    to_pixels,
)


class FakeScreen:
    def __init__(self, width=1920, height=1080, payload=b"fake-png-bytes"):
        self.frame = ScreenFrame(payload, width, height, 123)
        self.captures = 0

    def capture(self):
        self.captures += 1
        return self.frame


class FakeModel:
    """Plays back a scripted list of raw actions, then repeats `done`."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def propose(self, frame, goal, history):
        self.calls.append((frame, goal, history))
        if self.script:
            return self.script.pop(0)
        return {"type": "done"}


class FakeExecutor:
    def __init__(self):
        self.executed = []

    def execute(self, action, width, height):
        self.executed.append((action, width, height))


def make_session(script, *, mode="supervised", approver=None, screen=None,
                 model=None, interrupt=None, max_steps=10, audit_sink=None):
    screen = screen or FakeScreen()
    model = model or FakeModel(script)
    executor = FakeExecutor()
    session = ComputerUseSession(
        screen=screen, model=model, executor=executor,
        gate=PolicyGate(mode=mode, approver=approver),
        audit_sink=audit_sink, interrupt=interrupt, max_steps=max_steps)
    return session, screen, model, executor


class ParseActionTests(unittest.TestCase):
    def test_valid_actions(self):
        click = parse_action({"type": "click", "x": 250, "y": 500})
        self.assertEqual((click.kind, click.x, click.y), ("click", 250, 500))
        typed = parse_action({"type": "type", "text": "hello"})
        self.assertEqual(typed.text, "hello")
        key = parse_action({"type": "key", "keys": ["ctrl", "s"]})
        self.assertEqual(key.keys, ("ctrl", "s"))

    def test_rejects_bad_actions(self):
        bad = [
            "click",  # not an object
            {"type": "explode"},
            {"type": "click", "x": 1001, "y": 0},
            {"type": "click", "x": True, "y": 0},
            {"type": "click", "x": 0},  # missing y
            {"type": "type", "text": ""},
            {"type": "type", "text": "x" * 2001},
            {"type": "key", "keys": []},
            {"type": "key", "keys": "enter"},
            {"type": "scroll", "dx": 0, "dy": 0},
            {"type": "click", "x": 0, "y": 0, "shell": "rm -rf"},  # unknown field
            {"type": "click", "x": 0, "y": 0, "category": "bogus"},
        ]
        for raw in bad:
            with self.subTest(raw=str(raw)[:40]):
                with self.assertRaises(ComputerUseError):
                    parse_action(raw)

    def test_coordinate_mapping_corners(self):
        action = parse_action({"type": "click", "x": 1000, "y": 0})
        self.assertEqual(to_pixels(action, 1920, 1080), (1919, 0))
        origin = parse_action({"type": "click", "x": 0, "y": 1000})
        self.assertEqual(to_pixels(origin, 1920, 1080), (0, 1079))


class GateAndSessionTests(unittest.TestCase):
    def test_read_only_default_blocks_clicks_but_allows_done(self):
        session, _, _, executor = make_session(
            [{"type": "click", "x": 10, "y": 10}], mode="read_only")
        result = session.run("click the settings button")
        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(executor.executed, [])
        self.assertEqual(result.audit[-1]["reason"], "read_only_mode")

    def test_read_only_observation_only_session_completes(self):
        session, _, _, executor = make_session(
            [{"type": "wait", "duration_ms": 1}, {"type": "done"}], mode="read_only")
        result = session.run("look at the screen and report")
        self.assertEqual(result.outcome, "completed")
        self.assertEqual([a.kind for a, _, _ in executor.executed], ["wait", "done"])

    def test_supervised_ordinary_click_executes_with_frame_size(self):
        session, _, _, executor = make_session(
            [{"type": "click", "x": 500, "y": 500}, {"type": "done"}])
        result = session.run("close the dialog")
        self.assertEqual(result.outcome, "completed")
        action, width, height = executor.executed[0]
        self.assertEqual((action.kind, width, height), ("click", 1920, 1080))

    def test_sensitive_action_without_approver_is_blocked(self):
        session, _, _, executor = make_session(
            [{"type": "type", "text": "hi", "category": "send"}])
        result = session.run("send a message")
        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(executor.executed, [])
        self.assertEqual(result.audit[-1]["reason"], "approval_unavailable")

    def test_sensitive_action_declined_by_approver_is_blocked(self):
        seen = []

        def approver(action, reason):
            seen.append((action.kind, action.category, reason))
            return False

        session, _, _, executor = make_session(
            [{"type": "key", "keys": ["Delete"], "category": "delete"}],
            approver=approver)
        result = session.run("delete the file")
        self.assertEqual(result.outcome, "blocked")
        self.assertEqual(executor.executed, [])
        self.assertEqual(seen[0][1], "delete")

    def test_whitespace_padded_sensitive_keys_require_review(self):
        gate = PolicyGate(mode="supervised")
        for keys in [(" delete ",), ("DELETE ",), (" backspace",)]:
            decision = gate.decide(Action(kind="key", keys=keys, category="general"))
            self.assertEqual(decision.verdict, "review", keys)
        allowed = gate.decide(Action(kind="key", keys=("a",), category="general"))
        self.assertEqual(allowed.verdict, "allow")

    def test_sensitive_action_approved_executes(self):
        session, _, _, executor = make_session(
            [{"type": "type", "text": "hello", "category": "send"}, {"type": "done"}],
            approver=lambda action, reason: True)
        result = session.run("send the greeting")
        self.assertEqual(result.outcome, "completed")
        self.assertEqual(executor.executed[0][0].kind, "type")

    def test_invalid_model_action_stops_without_executing(self):
        session, _, _, executor = make_session(
            [{"type": "click", "x": 5000, "y": 0}])
        result = session.run("click somewhere")
        self.assertEqual(result.outcome, "invalid_action")
        self.assertEqual(executor.executed, [])

    def test_step_limit_stops_the_loop(self):
        session, _, model, executor = make_session(
            [{"type": "wait", "duration_ms": 0}] * 10, max_steps=3)
        result = session.run("wait forever")
        self.assertEqual(result.outcome, "step_limit")
        self.assertEqual(len(executor.executed), 3)
        self.assertEqual(len(model.calls), 3)

    def test_interrupt_stops_before_execution(self):
        interrupt = threading.Event()

        class InterruptingModel(FakeModel):
            def propose(self, frame, goal, history):
                interrupt.set()
                return {"type": "click", "x": 1, "y": 1}

        session, _, _, executor = make_session([], model=InterruptingModel([]),
                                               interrupt=interrupt)
        result = session.run("click it")
        self.assertEqual(result.outcome, "interrupted")
        self.assertEqual(executor.executed, [])

    def test_audit_never_contains_raw_text_or_image_bytes(self):
        sink = []
        secret_text = "my-password-is-hunter2"
        session, _, _, _ = make_session(
            [{"type": "type", "text": secret_text}, {"type": "done"}],
            audit_sink=sink.append)
        result = session.run("log in")
        self.assertEqual(result.outcome, "completed")
        blob = repr(result.audit) + repr(sink)
        self.assertNotIn(secret_text, blob)
        self.assertNotIn("fake-png-bytes", blob)
        typed = [r for r in result.audit if r.get("action", {}).get("kind") == "type"][0]
        self.assertEqual(typed["action"]["text_sha256"],
                         hashlib.sha256(secret_text.encode()).hexdigest())
        self.assertEqual(typed["action"]["text_len"], len(secret_text))
        self.assertEqual(typed["frame_sha256"],
                         hashlib.sha256(b"fake-png-bytes").hexdigest())

    def test_real_adapters_import_without_side_effects(self):
        # Construction must not capture the screen or import pyautogui:
        # platform adapters are explicit opt-ins, created by the caller.
        screen = PyAutoGuiScreen()
        executor = PyAutoGuiExecutor()
        self.assertIsNotNone(screen)
        self.assertIsNotNone(executor)


class ChangingScreen:
    """Screen whose frame payload differs on every capture."""

    def __init__(self):
        self.captures = 0

    def capture(self):
        self.captures += 1
        return ScreenFrame(f"frame-{self.captures}".encode(), 800, 600, 123)


class FrameAndTimingSignalTests(unittest.TestCase):
    def test_frame_changed_signal_static_screen(self):
        session, _, _, _ = make_session(
            [{"type": "wait", "duration_ms": 0},
             {"type": "wait", "duration_ms": 0},
             {"type": "done"}])
        result = session.run("watch the screen")
        self.assertEqual(result.outcome, "completed")
        self.assertEqual([h["frame_changed"] for h in result.history],
                         [True, False, False])

    def test_frame_changed_signal_changing_screen(self):
        session, _, _, _ = make_session(
            [{"type": "wait", "duration_ms": 0}, {"type": "done"}],
            screen=ChangingScreen())
        result = session.run("watch the screen")
        self.assertEqual(result.outcome, "completed")
        self.assertEqual([h["frame_changed"] for h in result.history], [True, True])

    def test_audit_records_step_timing(self):
        sink = []
        session, _, _, _ = make_session(
            [{"type": "wait", "duration_ms": 0}, {"type": "done"}],
            audit_sink=sink.append)
        result = session.run("timed steps")
        self.assertEqual(result.outcome, "completed")
        for entry in list(result.audit) + sink:
            self.assertIn("step_ms", entry)
            self.assertIsInstance(entry["step_ms"], int)
            self.assertGreaterEqual(entry["step_ms"], 0)


class InterruptWiringTests(unittest.TestCase):
    def test_executor_interrupt_mid_action_ends_session_as_interrupted(self):
        class StopAwareExecutor:
            def __init__(self):
                self.wired = None

            def set_should_stop(self, should_stop):
                self.wired = should_stop

            def execute(self, action, width, height):
                raise ExecutionInterrupted("stop requested")

        interrupt = threading.Event()
        executor = StopAwareExecutor()
        session = ComputerUseSession(
            screen=FakeScreen(),
            model=FakeModel([{"type": "click", "x": 1, "y": 1}]),
            executor=executor, gate=PolicyGate(mode="supervised"),
            interrupt=interrupt)
        # Construction wired the session's interrupt predicate in.
        self.assertIsNotNone(executor.wired)
        self.assertFalse(executor.wired())
        interrupt.set()
        self.assertTrue(executor.wired())
        interrupt.clear()

        result = session.run("click it")
        self.assertEqual(result.outcome, "interrupted")
        self.assertEqual(result.steps, 0)
        self.assertEqual(result.audit[-1]["reason"], "human_interrupted")
        self.assertEqual(result.audit[-1]["outcome"], "interrupted")


class PyAutoGuiExecutorInterruptTests(unittest.TestCase):
    def _executor_with_fake_module(self, should_stop=None):
        writes = []

        class FakeModule:
            @staticmethod
            def write(text, interval=0.0):
                writes.append(text)

        executor = PyAutoGuiExecutor(should_stop=should_stop)
        patcher = mock.patch.object(computer_use, "_load_pyautogui",
                                    return_value=FakeModule)
        return executor, writes, patcher

    def test_type_chunks_and_stops_midway(self):
        polls = iter([False, False, True])
        executor, writes, patcher = self._executor_with_fake_module(
            should_stop=lambda: next(polls, True))
        action = parse_action({"type": "type", "text": "x" * 60})
        with patcher:
            with self.assertRaises(ExecutionInterrupted):
                executor.execute(action, 800, 600)
        # Two 25-char chunks landed before the stop poll fired.
        self.assertEqual([len(w) for w in writes], [25, 25])

    def test_type_without_stop_writes_everything_in_chunks(self):
        executor, writes, patcher = self._executor_with_fake_module()
        action = parse_action({"type": "type", "text": "y" * 60})
        with patcher:
            executor.execute(action, 800, 600)
        self.assertEqual("".join(writes), "y" * 60)
        self.assertEqual([len(w) for w in writes], [25, 25, 10])

    def test_wait_slices_and_stops(self):
        sleeps = []
        executor, _writes, patcher = self._executor_with_fake_module(
            should_stop=lambda: len(sleeps) >= 2)
        action = parse_action({"type": "wait", "duration_ms": 100})
        with patcher, mock.patch.object(computer_use.time, "sleep", sleeps.append):
            with self.assertRaises(ExecutionInterrupted):
                executor.execute(action, 800, 600)
        self.assertEqual(sleeps, [0.025, 0.025])


if __name__ == "__main__":
    unittest.main()
