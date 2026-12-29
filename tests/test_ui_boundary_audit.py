"""Issue #143: pin the UI boundary contract proven by the audit.

The audit (docs/UI_BOUNDARY_AUDIT.md) found no concrete cross-thread
defect and therefore extracted nothing. What it did find is a contract
worth freezing mechanically:

* exactly one ``QApplication`` construction site in the app surface,
  in ``JarvisUI.__init__``, guarded by ``QApplication.instance()``;
* every ``JarvisUI`` method whose docstring starts "Thread-safe" —
  the marker ``core/code_checks.py`` trusts as the player API — either
  emits a Qt signal or delegates to the four allowlisted pure-Python
  callees (HUD float/tuple stores, camera Event flag + thread spawn);
* those callee bodies contain no widget-mutating Qt calls, so the
  "plain store is thread-safe" rationale stays true;
* ``_RootShim.mainloop`` still runs ``app.exec()`` — the event loop
  lives on the main thread, where ``main.main()`` calls it.

AST-only: runs without Qt, in any environment.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# JarvisUI "Thread-safe" delegations that are not signal emits. Each is
# a pure-Python store or a threading.Event/thread spawn — pinned below
# at the callee body too.
ALLOWED_DELEGATIONS = {
    "_win.hud.set_audio_level",
    "_win.hud.push_visemes",
    "_win.start_camera_stream",
    "_win.stop_camera_stream",
}

# Qt calls that mutate widget/GUI state: forbidden inside the callee
# bodies above, whose thread-safety rests on touching no Qt state.
FORBIDDEN_WIDGET_CALLS = {
    "update", "repaint", "setVisible", "show", "hide", "setLayout",
    "addWidget", "setText", "setPixmap", "drawPixmap", "QPainter",
    "QPixmap", "QIcon", "style", "render",
}


def _tree(name):
    return ast.parse((ROOT / name).read_text(encoding="utf-8"))


def _class(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError(f"class {name} not found")


def _methods(cls):
    return {n.name: n for n in cls.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _self_chains(call: ast.Call) -> str | None:
    """Dotted chain for `self._win.hud.foo(...)` calls, else None."""
    if not isinstance(call.func, ast.Attribute):
        return None
    parts = []
    cur = call.func
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name) and cur.id == "self":
        return ".".join(reversed(parts))
    return None


class UiBoundaryAuditTests(unittest.TestCase):
    def test_one_qapplication_construction_site(self):
        sites = []
        for name in ("ui.py", "main.py"):
            for node in ast.walk(_tree(name)):
                if (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == "QApplication"):
                    sites.append((name, node.lineno))
        self.assertEqual(len(sites), 1, sites)
        self.assertEqual(sites[0][0], "ui.py")

    def test_qapplication_creation_is_instance_guarded(self):
        method = _methods(_class(_tree("ui.py"), "JarvisUI"))["__init__"]
        src = ast.dump(method)
        self.assertIn("instance", src)          # QApplication.instance() or …
        self.assertIn("QApplication", src)

    def test_thread_safe_methods_only_emit_or_delegate_allowlisted(self):
        ui = _methods(_class(_tree("ui.py"), "JarvisUI"))
        marked = [name for name, fn in ui.items()
                  if (ast.get_docstring(fn) or "").startswith("Thread-safe")]
        self.assertGreaterEqual(len(marked), 12)
        for name in marked:
            for sub in ast.walk(ui[name]):
                if isinstance(sub, ast.Call):
                    chain = _self_chains(sub)
                    if chain is None or chain == name:
                        continue
                    self.assertTrue(
                        chain.endswith(".emit") or chain in ALLOWED_DELEGATIONS,
                        f"{name} calls {chain} — not an emit and not allowlisted",
                    )

    def test_allowlisted_callee_bodies_touch_no_qt_state(self):
        hud = _methods(_class(_tree("ui_hud.py"), "HudCanvas"))
        main_window = _methods(_class(_tree("ui.py"), "MainWindow"))
        callees = {
            "HudCanvas.set_audio_level": hud["set_audio_level"],
            "HudCanvas.push_visemes": hud["push_visemes"],
            "MainWindow.start_camera_stream":
                main_window["start_camera_stream"],
            "MainWindow.stop_camera_stream":
                main_window["stop_camera_stream"],
        }
        for label, fn in callees.items():
            for sub in ast.walk(fn):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
                    self.assertNotIn(
                        sub.func.attr, FORBIDDEN_WIDGET_CALLS,
                        f"{label} calls .{sub.func.attr}() — would break its "
                        "thread-safety rationale",
                    )

    def test_mainloop_runs_the_event_loop(self):
        shim = _methods(_class(_tree("ui.py"), "_RootShim"))["mainloop"]
        attr_calls = [n.func.attr for n in ast.walk(shim)
                      if isinstance(n, ast.Call)
                      and isinstance(n.func, ast.Attribute)]
        self.assertIn("exec", attr_calls)


if __name__ == "__main__":
    unittest.main()
