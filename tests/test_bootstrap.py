"""tests/test_bootstrap.py — the double-click path.

A launcher is the only part of this project with no Python in it, so it gets no
coverage from anything else. run.bat is what a stranger touches first, and the
failure mode that matters is not "it printed the wrong thing" — it is "it exited
without saying anything", or "it edited the line endings and now cmd.exe reads a
stray carriage return". This file asserts the properties that would break the
launcher, and exercises the recovery logic behind it that can be tested here.

The one thing that cannot be tested on this machine is whether cmd.exe runs the
file. It is checked for the mistakes that make it not run: a bare LF, a non-ASCII
byte, a `goto` to a label that does not exist, a launcher pointed at a script
that was renamed.
"""

from __future__ import annotations

import hashlib
import http.server
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import bootstrap


def bat_text() -> str:
    return (ROOT / "run.bat").read_bytes().decode("ascii")


class RunBatTests(unittest.TestCase):
    def test_it_exists_and_is_plain_ascii(self):
        data = (ROOT / "run.bat").read_bytes()
        bad = [(i, b) for i, b in enumerate(data) if b > 127]
        self.assertEqual(bad, [], f"run.bat has non-ASCII bytes at {bad[:5]}")

    def test_it_uses_windows_line_endings(self):
        data = (ROOT / "run.bat").read_bytes()
        self.assertIn(b"\r\n", data)
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), "run.bat has a bare LF")

    def test_every_goto_and_call_lands_on_a_label(self):
        text = bat_text()
        labels = {line.strip()[1:].lower() for line in text.splitlines()
                  if line.strip().startswith(":") and not line.strip().startswith("::")}
        labels.add("eof")  # goto :eof is built into cmd's extensions, not a label
        targets = {
            match.group(1).lower()
            for match in re.finditer(r"(?:goto|call)\s+:?([A-Za-z_][\w]*)", text)
        }
        self.assertTrue(targets)
        self.assertEqual(sorted(targets - labels), [], "run.bat jumps to a missing label")

    def test_it_installs_nothing_by_itself_and_launches_through_bootstrap(self):
        text = bat_text()
        self.assertIn("scripts\\bootstrap.py", text)
        self.assertIn("main.py", text)
        # The launcher must not grow its own installer: pip belongs in bootstrap.
        self.assertNotIn("pip", text)

    def test_a_failure_never_closes_the_window_silently(self):
        text = bat_text()
        self.assertIn("pause", text)
        for label in (":setupfailed", ":appfailed", ":missing", ":nopython", ":envfailed"):
            self.assertIn(f"{label}", text, f"{label} is not reachable")

    def test_it_offers_python_before_giving_up(self):
        # The one manual step left in a fresh-machine install. If winget exists the
        # user is asked, once, instead of being sent to a web page.
        text = bat_text()
        self.assertIn("winget install", text)
        self.assertIn("www.python.org", text)
        self.assertIn("set /p", text)

    def test_a_broken_venv_is_moved_aside_not_deleted(self):
        text = bat_text()
        self.assertIn("move \".venv\" \".venv.old\"", text)
        self.assertNotIn("rmdir /s /q \".venv\"", text)


class RunShTests(unittest.TestCase):
    """The one approved Linux preview launcher; it must stay narrow and auditable."""

    SCRIPT = ROOT / "run.sh"
    BASH = shutil.which("bash")

    def test_it_exists_and_uses_the_shared_bootstrap(self):
        text = self.SCRIPT.read_text(encoding="utf-8")
        self.assertIn("scripts/bootstrap.py", text)
        self.assertIn("main.py", text)
        self.assertIn(".venv/bin/python", text)
        self.assertIn("set -Eeuo pipefail", text)

    @unittest.skipUnless(shutil.which("bash"), "Bash is not installed")
    def test_bash_syntax_is_valid(self):
        done = subprocess.run(
            [self.BASH, "-n", str(self.SCRIPT)],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)

    @unittest.skipUnless(shutil.which("bash"), "Bash is not installed")
    def test_help_is_safe_and_exits_before_startup(self):
        done = subprocess.run(
            [self.BASH, str(self.SCRIPT), "--help"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Usage:", done.stdout)
        self.assertIn("--skip-browsers", done.stdout)
        self.assertIn("--force-setup", done.stdout)

    @unittest.skipUnless(shutil.which("bash"), "Bash is not installed")
    def test_unknown_options_are_rejected(self):
        done = subprocess.run(
            [self.BASH, str(self.SCRIPT), "--not-a-real-option"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(done.returncode, 2)
        self.assertIn("Unknown option", done.stderr)

    def test_it_reuses_uv_managed_python_without_downloading_it(self):
        text = self.SCRIPT.read_text(encoding="utf-8")
        self.assertIn("uv python find", text)
        self.assertNotIn("uv python install", text)
        self.assertIn("scripts/linux_compat.sh", text)

    def test_it_cannot_install_system_packages_or_download_code(self):
        text = self.SCRIPT.read_text(encoding="utf-8")
        for forbidden in ("sudo", "pacman", "apt-get", "dnf", "zypper",
                          "curl", "wget", "pip install"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, text)

    def test_exception_is_limited_and_documented(self):
        decisions = (ROOT / "DECISIONS.md").read_text(encoding="utf-8")
        philosophy = (ROOT / "WORKING-PHILOSOPHY.md").read_text(encoding="utf-8")
        install = (ROOT / "docs" / "INSTALL.md").read_text(encoding="utf-8")
        for document in (decisions, philosophy, install):
            self.assertIn("run.sh", document)
            self.assertIn("2026-12-04", document)
        self.assertIn("sole exception", decisions)
        self.assertIn("No other launcher or installer is authorized", install)

class GitignoreTests(unittest.TestCase):
    """The .gitignore is plumbing, and it is the plumbing run.bat touches.

    This class exists because the file looked right and ignored nothing: every
    pattern had a trailing `# comment`, which git reads as part of the pattern.
    `config/api_keys.json` was not ignored, on a project whose own header says
    committing it publishes the key.
    """

    GIT = shutil.which("git")

    def patterns(self) -> list[str]:
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        return [line for line in lines if line.strip() and not line.lstrip().startswith("#")]

    def test_no_pattern_carries_a_trailing_comment(self):
        offenders = [line for line in self.patterns() if "#" in line]
        self.assertEqual(offenders, [], "git has no trailing comments; these match nothing")

    def test_the_launcher_output_is_ignored(self):
        patterns = self.patterns()
        self.assertIn("setup-log.txt", patterns)
        self.assertIn(".ultron-collect-state.json", patterns)
        self.assertIn(".venv.old/", patterns)

    @unittest.skipUnless(GIT, "git is not installed here")
    def test_the_secrets_are_actually_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            subprocess.run([self.GIT, "init", "-q", str(repo)], check=True)
            (repo / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
            (repo / "config").mkdir()
            (repo / "config" / "api_keys.json").write_text("{}", encoding="utf-8")
            (repo / "config" / "certs").mkdir()
            (repo / "config" / "certs" / "tls.key").write_text("k", encoding="utf-8")
            (repo / "setup-log.txt").write_text("x", encoding="utf-8")

            for name in ("config/api_keys.json", "config/certs/tls.key", "setup-log.txt"):
                with self.subTest(name=name):
                    done = subprocess.run(
                        [self.GIT, "check-ignore", "-q", name], cwd=repo, check=False
                    )
                    self.assertEqual(done.returncode, 0, f"{name} is not ignored")

    @unittest.skipUnless(GIT, "git is not installed here")
    def test_the_project_files_are_not_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            subprocess.run([self.GIT, "init", "-q", str(repo)], check=True)
            (repo / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
            for name in ("run.bat", "main.py", "requirements.txt", "log.txt",
                         "ALGORITHMS.md"):
                with self.subTest(name=name):
                    done = subprocess.run(
                        [self.GIT, "check-ignore", "-q", name], cwd=repo, check=False
                    )
                    self.assertEqual(done.returncode, 1, f"{name} must never be ignored")


class RequirementsParsingTests(unittest.TestCase):
    def test_comments_and_blank_lines_are_dropped(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "requirements.txt"
            path.write_text("# a comment\n\nnumpy>=1.24,<3   # trailing\n", encoding="utf-8")
            self.assertEqual(bootstrap.requirement_specs(path), ["numpy>=1.24,<3"])

    def test_environment_markers_survive(self):
        # They are the reason one file serves Windows, macOS and Linux.
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "requirements.txt"
            path.write_text('comtypes;   sys_platform == "win32"\n', encoding="utf-8")
            specs = bootstrap.requirement_specs(path)
            self.assertEqual(len(specs), 1)
            self.assertIn('sys_platform == "win32"', specs[0])

    def test_the_real_file_yields_installable_specs(self):
        specs = bootstrap.requirement_specs(ROOT / "requirements.txt")
        self.assertGreater(len(specs), 30)
        self.assertIn("PyQt6", " ".join(specs))
        for spec in specs:
            self.assertFalse(spec.startswith("-"), f"{spec} is an option, not a package")
            self.assertTrue(bootstrap.distribution_name(spec))

    def test_a_distribution_name_survives_a_version_bound(self):
        self.assertEqual(bootstrap.distribution_name("PyQt6>=6.6,<6.12"), "PyQt6")
        self.assertEqual(bootstrap.distribution_name('wmi; sys_platform == "win32"'), "wmi")
        self.assertEqual(bootstrap.distribution_name("uvicorn[standard]>=0.27"), "uvicorn")


class StartupCheckTests(unittest.TestCase):
    def test_the_critical_list_is_read_out_of_main_py(self):
        # Not a hardcoded list: if main.py grows a top-level import, the check
        # follows it. Audio is optional at startup and must stay lazy.
        imports = bootstrap.critical_imports()
        self.assertIn("numpy", imports)
        self.assertNotIn("sounddevice", imports)
        self.assertIn("PyQt6.QtWidgets", imports)

    def test_this_projects_own_packages_are_not_demanded_from_pip(self):
        imports = bootstrap.critical_imports()
        for local in ("core", "actions", "memory", "ui"):
            self.assertNotIn(local, imports)

    def test_a_module_that_imports_is_not_reported(self):
        self.assertEqual(bootstrap.missing_imports(["json", "pathlib"]), [])

    def test_every_broken_module_is_named_not_just_the_first(self):
        broken = bootstrap.missing_imports(["json", "definitely_not_installed_one",
                                           "definitely_not_installed_two"])
        self.assertEqual(broken, ["definitely_not_installed_one",
                                 "definitely_not_installed_two"])

    def test_an_empty_list_costs_nothing(self):
        self.assertEqual(bootstrap.missing_imports([]), [])


class FingerprintTests(unittest.TestCase):
    def test_editing_requirements_invalidates_the_marker(self):
        # Otherwise a new dependency would never be installed on an existing install.
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "requirements.txt"
            path.write_text("numpy\n", encoding="utf-8")
            before = bootstrap.ready_marker(path)
            path.write_text("numpy\nscipy\n", encoding="utf-8")
            self.assertNotEqual(before, bootstrap.ready_marker(path))

    def test_the_same_inputs_produce_the_same_marker(self):
        path = ROOT / "requirements.txt"
        self.assertEqual(bootstrap.ready_marker(path), bootstrap.ready_marker(path))


class EntryPointTests(unittest.TestCase):
    def test_it_refuses_to_install_outside_a_virtual_environment(self):
        with mock.patch.object(sys, "prefix", sys.base_prefix):
            self.assertEqual(bootstrap.main([]), 1)

    def test_it_refuses_a_python_it_does_not_support(self):
        with mock.patch.object(sys, "prefix", "/tmp/fake-venv"), \
             mock.patch.object(sys, "version_info", (3, 14, 0)):
            self.assertEqual(bootstrap.main([]), 1)

    def test_the_console_is_reconfigured_rather_than_allowed_to_crash(self):
        # A cp1251 console must not turn a status line into a UnicodeEncodeError
        # in the middle of an install.
        bootstrap.configure_console()  # must not raise on any stream shape
        with mock.patch.object(sys, "stdout", object()):
            bootstrap.configure_console()


@unittest.skipIf(os.name == "nt", "Linux shell diagnostics are exercised in Linux CI")
class LinuxCompatTests(unittest.TestCase):
    SCRIPT = ROOT / "scripts" / "linux_compat.sh"

    def _run_diagnostic(self, release_text, manager_executable, manager_label, guidance):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            release = root / "os-release"
            release.write_text(release_text, encoding="utf-8")
            fake_bin = root / "bin"
            fake_bin.mkdir()
            marker = root / "package-manager-was-run"
            fake_manager = fake_bin / manager_executable
            fake_manager.write_text(
                "#!/bin/sh\nprintf called > " + str(marker) + "\n",
                encoding="utf-8",
            )
            fake_manager.chmod(0o755)
            env = os.environ.copy()
            env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
            env["ULTRON_PYTHON"] = sys.executable
            result = subprocess.run(
                ["bash", str(self.SCRIPT), "--feature", "all",
                 "--os-release", str(release)],
                capture_output=True, text=True, env=env, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(guidance, result.stdout)
            self.assertIn("No package manager", result.stdout)
            self.assertFalse(marker.exists(), "diagnostics must not execute package managers")
            self.assertIn("Package manager detected: " + manager_label, result.stdout)

    def test_debian_package_guidance_is_read_only(self):
        self._run_diagnostic(
            'ID=debian\nID_LIKE=debian\nPRETTY_NAME="Debian GNU/Linux"\n',
            "apt-get", "apt", "apt install python3-pyatspi at-spi2-core",
        )

    def test_arch_and_omarchy_guidance_is_read_only(self):
        self._run_diagnostic(
            'ID=omarchy\nID_LIKE=arch\nPRETTY_NAME="Omarchy Linux"\n',
            "pacman", "pacman", "pacman -S python-atspi at-spi2-core",
        )

    def test_helper_shell_syntax(self):
        for path in (self.SCRIPT, ROOT / "run.sh"):
            result = subprocess.run(
                ["bash", "-n", str(path)], capture_output=True, text=True, check=False
            )
            self.assertEqual(result.returncode, 0, result.stderr)


class SkipBrowsersTests(unittest.TestCase):
    def test_the_escape_hatch_is_honoured(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "setup-log.txt"
            with (
                mock.patch.dict(os.environ, {"ULTRON_SKIP_BROWSERS": "1"}),
                mock.patch.object(bootstrap, "run_logged") as runner,
            ):
                bootstrap.install_browsers(log)
            runner.assert_not_called()

    def test_it_installs_them_when_asked_for(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "setup-log.txt"
            with (
                mock.patch.dict(os.environ, {"ULTRON_SKIP_BROWSERS": ""}),
                mock.patch.object(bootstrap, "run_logged", return_value=0) as runner,
            ):
                bootstrap.install_browsers(log)
            self.assertTrue(runner.called)


class SiblingVenvAdoptionTests(unittest.TestCase):
    """A fresh folder reuses a sibling install's proven .venv by link —
    instead of re-installing everything (the multi-minute path)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.root = base / "Ultron-Jarvis-new"
        self.own = self.root / ".venv"
        self.own.mkdir(parents=True)
        (self.own / "pyvenv.cfg").write_text("", encoding="utf-8")
        self.sibling = base / "Ultron-Jarvis-old" / ".venv"
        self.sibling.mkdir(parents=True)

    def test_matching_sibling_marker_is_adopted(self):
        (self.sibling / bootstrap.MARKER_NAME).write_text("hash123", encoding="ascii")
        self.assertTrue(bootstrap._adopt_sibling_venv(self.own, self.root, "hash123"))
        self.assertEqual(
            (self.own / bootstrap.MARKER_NAME).read_text(encoding="ascii").strip(),
            "hash123",
        )

    def test_mismatched_sibling_marker_is_not_adopted(self):
        (self.sibling / bootstrap.MARKER_NAME).write_text("other-hash", encoding="ascii")
        self.assertFalse(bootstrap._adopt_sibling_venv(self.own, self.root, "hash123"))
        self.assertTrue((self.own / "pyvenv.cfg").exists())
        self.assertFalse((self.own / bootstrap.MARKER_NAME).exists())

    def test_no_sibling_venv_leaves_own_untouched(self):
        self.assertFalse(bootstrap._adopt_sibling_venv(self.own, self.root, "hash123"))
        self.assertTrue((self.own / "pyvenv.cfg").exists())


class PrefetchTests(unittest.TestCase):
    """The prefetch phase: pip's report becomes a verified local directory.

    Downloads run against a real loopback HTTP server (no mocks for the
    network part); the install wiring is mocked at run_logged, the seam
    every other install test here uses.
    """

    PAYLOADS = {
        "alpha.whl": b"alpha-bytes" * 5000,
        "beta.whl": b"beta!" * 3000,
        "gamma.tar.gz": b"gamma" * 7000,
    }

    @classmethod
    def setUpClass(cls):
        cls.served = tempfile.TemporaryDirectory()
        for name, data in cls.PAYLOADS.items():
            (Path(cls.served.name) / name).write_bytes(data)

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D102 - silence the fixture
                pass

        def handler(*args, **kwargs):
            return Quiet(*args, directory=cls.served.name, **kwargs)
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.served.cleanup()

    def _items(self, *names):
        return [
            (name, f"http://127.0.0.1:{self.port}/{name}",
             hashlib.sha256(self.PAYLOADS[name]).hexdigest())
            for name in names
        ]

    def _outdir(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _log(self):
        return self._outdir() / "setup-log.txt"

    def test_report_items_carry_url_and_hash(self):
        report = {"install": [{
            "download_info": {
                "url": "https://files.pythonhosted.org/packages/aa/bb/pkg-1.0.whl",
                "archive_info": {"hashes": {"sha256": "cafe"}},
            },
        }]}
        self.assertEqual(
            bootstrap.prefetch_items_from_report(report),
            [("pkg-1.0.whl", "https://files.pythonhosted.org/packages/aa/bb/pkg-1.0.whl", "cafe")],
        )

    def test_report_without_hashes_is_not_prefetchable(self):
        # No hash -> no verification -> the caller must not prefetch.
        report = {"install": [{"download_info": {"url": "https://x.invalid/y.whl"}}]}
        self.assertIsNone(bootstrap.prefetch_items_from_report(report))
        self.assertIsNone(bootstrap.prefetch_items_from_report({"install": []}))

    def test_python_prefetch_downloads_every_file_verified(self):
        out = self._outdir()
        items = self._items(*self.PAYLOADS)
        self.assertTrue(bootstrap.download_prefetch(items, out))
        for name, data in self.PAYLOADS.items():
            self.assertEqual((out / name).read_bytes(), data)

    def test_prefetch_repairs_a_corrupt_file_already_on_disk(self):
        out = self._outdir()
        (out / "alpha.whl").write_bytes(b"corrupt")
        items = self._items("alpha.whl")
        self.assertTrue(bootstrap.download_prefetch(items, out))
        self.assertEqual((out / "alpha.whl").read_bytes(), self.PAYLOADS["alpha.whl"])

    def test_prefetch_fails_loudly_on_a_missing_url(self):
        out = self._outdir()
        items = [("nope.whl", f"http://127.0.0.1:{self.port}/nope.whl", "0" * 64)]
        self.assertFalse(bootstrap.download_prefetch(items, out))
        self.assertFalse((out / "nope.whl").exists())

    def test_no_blood_binary_means_python_downloads(self):
        out = self._outdir()
        items = self._items("beta.whl")
        with mock.patch.object(bootstrap, "_blood_prefetch_binary", return_value=None):
            self.assertTrue(bootstrap.prefetch_wheels(items, out, self._log()))
        self.assertEqual((out / "beta.whl").read_bytes(), self.PAYLOADS["beta.whl"])

    def test_blood_helper_failure_falls_back_to_python_gapfill(self):
        out = self._outdir()
        items = self._items("alpha.whl", "beta.whl")
        fake = out / "fake-prefetch"
        fake.write_text("#!/bin/sh\nexit 3\n")
        fake.chmod(0o755)
        with mock.patch.object(bootstrap, "_blood_prefetch_binary", return_value=fake), \
             mock.patch.object(bootstrap, "run_logged", return_value=3):
            self.assertTrue(bootstrap.prefetch_wheels(items, out, self._log()))
        for name in ("alpha.whl", "beta.whl"):
            self.assertEqual((out / name).read_bytes(), self.PAYLOADS[name])

    def test_install_runs_from_prefetched_files_when_ready(self):
        items = [("alpha.whl", "https://example.invalid/alpha.whl", "0" * 64)]
        with mock.patch.object(bootstrap, "resolve_prefetch_items", return_value=items), \
             mock.patch.object(bootstrap, "prefetch_wheels", return_value=True), \
             mock.patch.object(bootstrap, "run_logged", return_value=0) as runner:
            self.assertEqual(bootstrap.install_requirements(self._log()), [])
        flat = [arg for call in runner.call_args_list for arg in call.args[0]]
        self.assertIn("--find-links", flat)

    def test_install_falls_back_when_prefetch_incomplete(self):
        items = [("alpha.whl", "https://example.invalid/alpha.whl", "0" * 64)]
        codes = iter([0])

        def fake_run(args, log_path, echo=True):
            flat = list(args)
            if "--find-links" in flat:
                return 1  # local install failed; the plain way must follow
            return next(codes)

        with mock.patch.object(bootstrap, "resolve_prefetch_items", return_value=items), \
             mock.patch.object(bootstrap, "prefetch_wheels", return_value=True), \
             mock.patch.object(bootstrap, "run_logged", side_effect=fake_run) as runner:
            self.assertEqual(bootstrap.install_requirements(self._log()), [])
        self.assertEqual(runner.call_count, 2)


if __name__ == "__main__":
    unittest.main()
