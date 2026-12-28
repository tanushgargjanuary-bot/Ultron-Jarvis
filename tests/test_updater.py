"""Offline tests for core/updater.py — GitHub is faked, the filesystem is real.

Run:  python -m unittest tests.test_updater -v
"""

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.updater import (
    carry_config,
    latest_remote,
    prepare,
    prune_staged,
    read_state,
    should_check,
    stage_update,
    write_state,
)

SHA_A = "a" * 40
SHA_B = "b" * 40
STAMP = "20990101-000000"


def _remote_payload(sha=SHA_B, date="2026-12-28T09:31:39Z"):
    return {"sha": sha, "commit": {"committer": {"date": date}}}


def _zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _new_zip(keys='{"gemini_api_key": "placeholder"}'):
    return _zip_bytes({
        "Ultron-Jarvis-main/main.py": "# new build\n",
        "Ultron-Jarvis-main/run.ps1": "# launcher\n",
        "Ultron-Jarvis-main/config/api_keys.json": keys,
    })


class _Install(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # resolve(): stage_update returns paths under the resolved install
        # parent, and on Windows the temp dir carries an 8.3 short name
        # (RUNNER~1) that resolve() expands — comparing unresolved to
        # resolved fails there while passing everywhere else.
        self.root = Path(self._tmp.name).resolve()
        self.install = self.root / "Ultron-Jarvis-inst"
        (self.install / "config").mkdir(parents=True)
        (self.install / "main.py").write_text("# installed build\n", encoding="utf-8")
        (self.install / "config" / "api_keys.json").write_text(
            '{"gemini_api_key": "REAL-KEY"}', encoding="utf-8")

    def siblings(self):
        return sorted(p.name for p in self.root.iterdir())


class TestRemote(_Install):
    def test_latest_remote_parses(self):
        got = latest_remote(fetch_json=lambda url: _remote_payload())
        self.assertEqual(got, {"sha": SHA_B, "date": "2026-12-28"})

    def test_latest_remote_rejects_garbage(self):
        self.assertIsNone(latest_remote(fetch_json=lambda url: {"sha": "nope"}))
        self.assertIsNone(latest_remote(fetch_json=lambda url: (_ for _ in ()).throw(OSError("down"))))


class TestPrepare(_Install):
    def test_current_when_state_matches(self):
        write_state(self.install, sha=SHA_B, checked_at=1.0)
        called = []
        res = prepare(self.install, fetch_json=lambda u: _remote_payload(),
                      fetch_zip=lambda: called.append(1) or _new_zip(), now=100.0)
        self.assertEqual(res["status"], "current")
        self.assertEqual(called, [])  # never downloads when current
        self.assertEqual(self.siblings(), ["Ultron-Jarvis-inst"])

    def test_ready_stages_beside_and_carries_config(self):
        res = prepare(self.install, fetch_json=lambda u: _remote_payload(),
                      fetch_zip=_new_zip, now=100.0, stamp=STAMP)
        self.assertEqual(res["status"], "ready")
        new = Path(res["path"])
        self.assertEqual(new.name, f"Ultron-Jarvis-{STAMP}")
        self.assertEqual(new.parent, self.root)
        self.assertTrue((new / "main.py").exists())
        # The real keys came across; the archive's placeholder did not overwrite them.
        keys = json.loads((new / "config" / "api_keys.json").read_text(encoding="utf-8"))
        self.assertEqual(keys["gemini_api_key"], "REAL-KEY")
        # The new copy knows its own build; the old copy is untouched.
        self.assertEqual(read_state(new)["sha"], SHA_B)
        self.assertIsNone(read_state(self.install).get("sha"))
        self.assertEqual((self.install / "main.py").read_text(encoding="utf-8"), "# installed build\n")
        # No staging litter left behind.
        self.assertFalse(any(n.startswith(".ultron-staging") for n in self.siblings()))

    def test_staged_hit_skips_redownload(self):
        calls = []
        def fetch_zip():
            calls.append(1)
            return _new_zip()
        prepare(self.install, fetch_json=lambda u: _remote_payload(),
                fetch_zip=fetch_zip, now=100.0, stamp=STAMP)
        res = prepare(self.install, fetch_json=lambda u: _remote_payload(),
                      fetch_zip=fetch_zip, now=200.0, stamp="20990101-010101")
        self.assertEqual(res["status"], "staged")
        self.assertEqual(len(calls), 1)  # downloaded once only

    def test_check_only_reports_newer_without_downloading(self):
        res = prepare(self.install, download=False,
                      fetch_json=lambda u: _remote_payload(), now=100.0)
        self.assertEqual(res["status"], "newer")
        self.assertEqual(self.siblings(), ["Ultron-Jarvis-inst"])
        # ...but the sighting is remembered, so the button can say UPDATE READY.
        self.assertEqual(read_state(self.install)["latest_seen_sha"], SHA_B)

    def test_unreachable_github_fails_quietly_and_throttles(self):
        def boom(url):
            raise OSError("no network")
        res = prepare(self.install, fetch_json=boom, now=100.0)
        self.assertEqual(res["status"], "failed")
        self.assertTrue(res["detail"])
        self.assertFalse(should_check(self.install, now=100.0 + 60))  # attempt recorded


class TestStaging(_Install):
    def test_zip_slip_is_refused_and_cleaned_up(self):
        evil = _zip_bytes({"Ultron-Jarvis-main/main.py": "x\n", "../evil.txt": "boom\n"})
        with self.assertRaises(ValueError):
            stage_update(self.install, evil, SHA_B, stamp=STAMP)
        self.assertFalse((self.root / "evil.txt").exists())
        self.assertFalse(any(n.startswith(".ultron-staging") for n in self.siblings()))
        self.assertEqual(self.siblings(), ["Ultron-Jarvis-inst"])

    def test_archive_without_entry_point_is_refused(self):
        junk = _zip_bytes({"Ultron-Jarvis-main/readme.txt": "hi\n"})
        with self.assertRaises(ValueError):
            stage_update(self.install, junk, SHA_B, stamp=STAMP)

    def test_carry_config_without_config_is_harmless(self):
        bare = self.root / "bare"
        bare.mkdir()
        self.assertFalse(carry_config(bare, self.install))


class TestShouldCheck(_Install):
    def test_fresh_stale_and_missing(self):
        self.assertTrue(should_check(self.install, now=1000.0))  # never checked
        write_state(self.install, checked_at=900.0)
        self.assertFalse(should_check(self.install, now=1000.0, interval=3600))
        self.assertTrue(should_check(self.install, now=1000.0 + 7200, interval=3600))
        write_state(self.install, checked_at="not-a-number")
        self.assertTrue(should_check(self.install, now=1000.0))


class TestPruneStaged(_Install):
    """Keep-two housekeeping: the running copy + the newest staged update."""

    def _dummy_staged(self, name):
        path = self.root / name
        (path / "config").mkdir(parents=True)
        (path / "main.py").write_text("# old staged build\n", encoding="utf-8")
        return path

    def test_prepare_prunes_older_staged_but_keeps_manual_and_install(self):
        manual = self._dummy_staged("Ultron-Jarvis-main")
        older = self._dummy_staged("Ultron-Jarvis-20990101-000000")
        res = prepare(self.install, fetch_json=lambda u: _remote_payload(),
                      fetch_zip=_new_zip, now=100.0, stamp="20990102-000000")
        self.assertEqual(res["status"], "ready")
        self.assertTrue(Path(res["path"]).is_dir())
        self.assertFalse(older.exists(), "older staged copy pruned")
        self.assertTrue(manual.exists(),
                        "a folder the owner unzipped is never touched")
        self.assertTrue(self.install.is_dir())

    def test_prune_never_removes_the_running_install(self):
        # Running from a previously staged copy: it matches the staged
        # pattern, but it is this install — `keep` protects the newest
        # staged update, everything older than both goes.
        running = self._dummy_staged("Ultron-Jarvis-20990101-000000")
        older = self._dummy_staged("Ultron-Jarvis-20800101-000000")
        newest = self._dummy_staged("Ultron-Jarvis-20990102-000000")
        removed = prune_staged(running, newest)
        self.assertTrue(running.exists())
        self.assertTrue(newest.exists())
        self.assertFalse(older.exists())
        self.assertEqual([p.name for p in removed],
                         ["Ultron-Jarvis-20800101-000000"])

    def test_prune_ignores_non_staged_names(self):
        other = self._dummy_staged("my-backup-folder")
        keep = self._dummy_staged("Ultron-Jarvis-20990101-000000")
        removed = prune_staged(self.install, keep)
        self.assertTrue(other.exists())
        self.assertEqual(removed, [])


class TestRestartHandoff(unittest.TestCase):
    """scripts/restart_handoff.py — the detached launcher an update hands
    off to. Loaded by path: scripts/ is not a package from the app's side,
    and the handoff must stay importable with nothing but the stdlib."""

    def _load(self):
        import importlib.util

        path = Path(__file__).resolve().parents[1] / "scripts" / "restart_handoff.py"
        spec = importlib.util.spec_from_file_location("restart_handoff", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_launch_spawns_detached_with_cwd_and_logs(self):
        import subprocess as sp
        import sys as _sys

        handoff = self._load()
        captured = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = list(argv)
            captured["kwargs"] = kwargs
            return type("P", (), {"pid": 777})()

        slept = []
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "logs" / "restart-handoff.log"
            pid = handoff.launch(
                {"exe": _sys.executable, "main": "new/main.py", "cwd": "new",
                 "log": str(log), "grace": "0.25"},
                ["--flag", "x"], popen=fake_popen, sleep=slept.append)
            self.assertEqual(pid, 777)
            self.assertIn("launched pid=777", log.read_text(encoding="utf-8"))

        self.assertEqual(slept, [0.25])
        self.assertEqual(captured["argv"][0], _sys.executable)
        self.assertEqual(captured["argv"][1], "new/main.py")
        self.assertEqual(captured["argv"][2:], ["--flag", "x"])
        self.assertEqual(captured["kwargs"].get("cwd"), "new")
        if _sys.platform == "win32":
            self.assertTrue(captured["kwargs"].get("creationflags", 0)
                            & sp.DETACHED_PROCESS)
        else:
            self.assertTrue(captured["kwargs"].get("start_new_session"))

    def test_launch_failure_is_logged_and_reraised(self):
        handoff = self._load()

        def boom(argv, **kwargs):
            raise OSError("cannot spawn")

        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "handoff.log"
            with self.assertRaises(OSError):
                handoff.launch({"main": "new/main.py", "cwd": "new",
                                "log": str(log)}, [], popen=boom,
                               sleep=lambda _s: None)
            self.assertIn("FAILED", log.read_text(encoding="utf-8"))

    def test_wait_for_exit_polls_until_the_pid_is_gone(self):
        handoff = self._load()
        answers = iter([True, True, False])
        slept = []
        gone = handoff.wait_for_exit(4242, timeout=5.0, poll=0.02,
                                     alive=lambda _pid: next(answers),
                                     sleep=slept.append,
                                     monotonic=lambda: 0.0)
        self.assertTrue(gone)
        self.assertEqual(slept, [0.02, 0.02])

    def test_wait_for_exit_times_out_while_pid_lives(self):
        handoff = self._load()
        clock = [0.0]
        gone = handoff.wait_for_exit(
            4242, timeout=0.05, poll=0.02, alive=lambda _pid: True,
            sleep=lambda s: clock.__setitem__(0, clock[0] + s),
            monotonic=lambda: clock[0])
        self.assertFalse(gone)

    def test_launch_waits_for_old_pid_then_launches_and_logs(self):
        handoff = self._load()
        captured = {}

        def fake_popen(argv, **kwargs):
            captured["argv"] = list(argv)
            return type("P", (), {"pid": 31337})()

        answers = iter([True, False])
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "handoff.log"
            pid = handoff.launch(
                {"main": "new/main.py", "cwd": "new", "log": str(log),
                 "wait_pid": "4242", "wait_timeout": "3.0"},
                [], popen=fake_popen, sleep=lambda _s: None,
                alive=lambda _pid: next(answers), monotonic=lambda: 0.0)
            self.assertEqual(pid, 31337)
            text = log.read_text(encoding="utf-8")
            self.assertIn("pid=4242 exited", text)
            self.assertIn("launched pid=31337", text)
        self.assertEqual(captured["argv"][1], "new/main.py")

    def test_parse_splits_options_from_app_args(self):
        handoff = self._load()
        opts, app_args = handoff.parse(
            ["--cwd", "new", "--main", "new/main.py", "--grace", "1.0",
             "--", "--flag", "x"])
        self.assertEqual(opts["cwd"], "new")
        self.assertEqual(opts["main"], "new/main.py")
        self.assertEqual(app_args, ["--flag", "x"])


if __name__ == "__main__":
    unittest.main()
