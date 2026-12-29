"""Issue #147: malformed tool-call inputs must fail closed, never allow.

policy.decide already converts exceptions into guarded denials; what was
unproven (and partly false) is the layer around it. Probe findings this
suite locks in:

- a non-string file_processor action (5, ["run"], {...}, b"run") used to
  slip the boundary guard's missing-source pass and come back
  routine-allow — with an uploaded file filled in later by main, the
  handler would then run its unknown-action path unconfirmed;
- non-mapping argument payloads (list/str) reached the guard as errors
  (denied, but by accident);
- a guarded call whose arguments cannot be JSON-frozen raised out of
  dispatch instead of refusing in words (nothing executed either way).

Also pinned: every runtime authorization caller goes through
policy.decide (the safe wrapper); the only policy.classify caller in
runtime code is actions/reasoning.py's informational "may" query, which
authorizes nothing. Representative known-good calls keep their tiers.
"""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import custom_gate, policy

ROOT = Path(__file__).resolve().parents[1]


class _Hostile(dict):
    def get(self, *args, **kwargs):
        raise RuntimeError("hostile get")


# (label, tool, args) — every one must come back allow=False from _decide.
DENIED = [
    ("unknown-tool", "no_such_tool", {}),
    ("unknown-tool-run", "no_such_tool", {"action": "run"}),
    ("none-name", None, {"action": "run"}),
    ("unicode-name", "file_processor\u200b",
     {"action": "run", "file_path": "x.py"}),
    ("fp-run-no-path", "file_processor", {"action": "run"}),
    ("fp-run-spaced", "file_processor",
     {"action": " RUN ", "file_path": "x.py"}),
    ("fp-int-action-no-path", "file_processor", {"action": 5}),
    ("fp-int-action-with-path", "file_processor",
     {"action": 5, "file_path": "x.py"}),
    ("fp-list-action", "file_processor", {"action": ["run"]}),
    ("fp-dict-action", "file_processor", {"action": {"x": 1}}),
    ("fp-bytes-action", "file_processor", {"action": b"run"}),
    ("fp-list-args", "file_processor", ["action=run"]),
    ("fp-str-args", "file_processor", "run"),
    ("fp-hostile-map", "file_processor",
     _Hostile(action="run", file_path="x.py")),
    ("desktop-int-action", "desktop_control", {"action": 5}),
    ("desktop-list-action", "desktop_control", {"action": ["clean"]}),
    ("copy-int-action", "file_controller", {"action": 5}),
    ("copy-list-action", "file_controller", {"action": ["copy"]}),
]

KNOWN_GOOD = [
    # (tool, args, expected tier, via _decide)
    ("system_status", {}, policy.Tier.OBSERVE),
    ("video_player", {"action": "play"}, policy.Tier.ROUTINE),
    ("github_tool", {"action": "trending"}, policy.Tier.ROUTINE),
    ("dev_json", {}, policy.Tier.ROUTINE),
    ("file_processor", {"action": "info", "file_path": "/x"},
     policy.Tier.ROUTINE),
    ("file_processor",
     {"action": "summarize", "save": False, "file_path": "/x"},
     policy.Tier.OBSERVE),
]


class MalformedDecideTests(unittest.TestCase):
    def setUp(self):
        policy.set_workspace_roots([])
        self.addCleanup(policy.set_workspace_roots, [])

    def test_every_malformed_case_is_denied(self):
        for label, name, args in DENIED:
            with self.subTest(label=label):
                decision = custom_gate._decide(name, args)
                self.assertFalse(decision.allow, label)
                self.assertIs(decision.tier, policy.Tier.GUARDED, label)

    def test_decide_never_raises_on_any_case(self):
        for label, name, args in DENIED + [
                (t, t, a) for t, a, _tier in KNOWN_GOOD]:
            with self.subTest(label=label):
                decision = policy.decide(name, args)
                self.assertIsInstance(decision, policy.Decision)

    def test_known_good_calls_keep_their_tiers(self):
        for name, args, tier in KNOWN_GOOD:
            with self.subTest(tool=name, args=args):
                decision = custom_gate._decide(name, args)
                self.assertTrue(decision.allow, (name, args, decision))
                self.assertIs(decision.tier, tier)


class DispatchFreezeTests(unittest.TestCase):
    def _run(self, name, args):
        executed = []

        async def handler(fc):
            executed.append(fc.name)
            return SimpleNamespace(
                id=fc.id, name=fc.name, response={"result": "ran"})

        def resp(id, name, response):
            return SimpleNamespace(id=id, name=name, response=response)

        async def go():
            fc = SimpleNamespace(id="1", name=name, args=args)
            with patch("core.confirm.pending_title", return_value=None), \
                    patch("core.confirm.request",
                          return_value="awaiting confirmation"):
                return await custom_gate.dispatch(fc, handler, None, resp)

        out = asyncio.run(go())
        return out.response["result"], executed

    def test_unfreezable_arguments_refuse_in_words(self):
        result, executed = self._run("unknown_tool", {"x": object()})
        self.assertIn("Nothing executed", result)
        self.assertEqual(executed, [])

    def test_list_arguments_refuse_in_words(self):
        result, executed = self._run("unknown_tool", ["a"])
        self.assertIn("Nothing executed", result)
        self.assertEqual(executed, [])

    def test_hostile_mapping_parks_without_executing(self):
        result, executed = self._run("unknown_tool", _Hostile(x=1))
        self.assertIn("awaiting", result)
        self.assertEqual(executed, [])


class ClassifyCallerTripwire(unittest.TestCase):
    def test_no_runtime_authorization_caller_bypasses_decide(self):
        # policy.classify (the non-defensive inner function) may be read by
        # actions/reasoning.py's informational "may" query — it authorizes
        # nothing — and by scripts (proof_gate/bench), which are not
        # runtime authorization paths. Any new runtime caller fails here.
        offenders = set()
        roots = [ROOT / d for d in ("core", "actions", "custom_jarvis",
                                    "providers")]
        files = [p for r in roots for p in r.rglob("*.py")]
        files += [ROOT / "main.py", ROOT / "ui.py"]
        for path in files:
            if path == ROOT / "core" / "policy.py":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "policy.classify" in text:
                offenders.add(path.relative_to(ROOT).as_posix())
        self.assertEqual(offenders, {"actions/reasoning.py"})


if __name__ == "__main__":
    unittest.main()
