"""tests/test_live_probe.py — the Live key diagnostic, against a local server.

The probe exists to turn "1007 — API key not valid" from a guess into measured
answers: does REST accept this key (on each API version), does the listing
offer any Live model, does a plain text call work, does a raw Live handshake
succeed (header vs the diagnostic query presentation), and does the model or
version matter. These tests stand up a local WebSocket server that plays
Google both ways and mocked REST transports, so every branch of the report —
including "the key itself must never appear in a log line" — is checked offline.
"""

import importlib.util
import json
import os
import pathlib
import unittest
from unittest import mock

import httpx
import websockets

from core import live_probe

FAKE_KEY = "AQ.A" + "b" * 45 + "wxyz"          # 53 chars, AQ.-shaped, not real
MODEL = "models/gemini-3.1-flash-live-preview"
OTHER_LIVE = "models/gemini-other-live-preview"


class PreviewAndScrubTests(unittest.TestCase):
    def test_preview_shows_ends_and_length_only(self):
        shown = live_probe.preview(FAKE_KEY)
        self.assertEqual(shown, "AQ.A…wxyz · 53 chars")
        self.assertNotIn(FAKE_KEY[4:-4], shown)

    def test_preview_short_key_shows_length_only(self):
        self.assertEqual(live_probe.preview("short"), "•••• · 5 chars")

    def test_preview_empty_key(self):
        self.assertEqual(live_probe.preview(""), "(no key)")

    def test_fingerprint_stable_and_key_specific(self):
        self.assertEqual(live_probe.fingerprint(FAKE_KEY),
                         live_probe.fingerprint(FAKE_KEY))
        self.assertNotEqual(live_probe.fingerprint(FAKE_KEY),
                            live_probe.fingerprint(FAKE_KEY[:-1] + "q"))
        self.assertNotIn(FAKE_KEY, live_probe.fingerprint(FAKE_KEY))

    def test_scrub_removes_key_and_credential_shapes(self):
        text = f"refused key {FAKE_KEY} and AIzaSyD{'x' * 30} sorry"
        out = live_probe.scrub(text, FAKE_KEY)
        self.assertNotIn(FAKE_KEY, out)
        self.assertNotIn("AIzaSyD", out)
        self.assertIn("«key»", out)

    def test_summarise_branches(self):
        both_refused = live_probe.summarise(True, {"v1beta": False, "v1alpha": False})
        self.assertIn("REST accepts this key but Live refuses it", both_refused)
        rest_refused = live_probe.summarise(False, {"v1beta": False, "v1alpha": False})
        self.assertIn("REST refused this key too", rest_refused)
        version_specific = live_probe.summarise(
            True, {"v1beta": False, "v1alpha": True})
        self.assertIn("version-specific", version_specific)
        raw_ok = live_probe.summarise(True, {"v1beta": True, "v1alpha": True})
        self.assertIn("raw Live handshake works", raw_ok)
        unknown = live_probe.summarise(None, {"v1beta": None, "v1alpha": None})
        self.assertIn("could not settle it", unknown)

    def test_enabled_env_opt_out(self):
        old = os.environ.pop("ULTRON_LIVE_PROBE", None)
        try:
            self.assertTrue(live_probe.enabled())
            os.environ["ULTRON_LIVE_PROBE"] = "0"
            self.assertFalse(live_probe.enabled())
        finally:
            os.environ.pop("ULTRON_LIVE_PROBE", None)
            if old is not None:
                os.environ["ULTRON_LIVE_PROBE"] = old


class SummariseResultsTests(unittest.TestCase):
    """The Stage-3 decision tree, as pure branch tests."""

    def test_rest_refused_everywhere(self):
        summary = {"rest": {"v1beta": {"ok": False, "live": []},
                            "v1alpha": {"ok": False, "live": []}},
                   "generate": False,
                   "live": {("v1beta", MODEL, "header"): False}}
        reading = live_probe.summarise_results(summary)
        self.assertIn("REST refused this key too", reading)

    def test_rest_ok_but_no_live_models_listed(self):
        summary = {"rest": {"v1beta": {"ok": True, "live": []},
                            "v1alpha": {"ok": True, "live": []}},
                   "generate": True, "live": {}}
        reading = live_probe.summarise_results(summary)
        self.assertIn("no Live model is listed", reading)

    def test_rest_ok_live_listed_but_all_handshakes_refused(self):
        summary = {"rest": {"v1beta": {"ok": True, "live": [OTHER_LIVE]},
                            "v1alpha": {"ok": True, "live": [OTHER_LIVE]}},
                   "generate": True,
                   "live": {("v1beta", MODEL, "header"): False,
                            ("v1beta", OTHER_LIVE, "header"): False}}
        reading = live_probe.summarise_results(summary)
        self.assertIn("Live-specific refusal", reading)
        self.assertIn("plain text call with this key works", reading)

    def test_minimal_handshake_works(self):
        summary = {"rest": {"v1beta": {"ok": True, "live": [OTHER_LIVE]}},
                   "generate": True,
                   "live": {("v1beta", MODEL, "header"): True}}
        reading = live_probe.summarise_results(summary)
        self.assertIn("minimal Live handshake worked", reading)

    def test_only_query_presentation_works(self):
        summary = {"rest": {"v1beta": {"ok": True, "live": [OTHER_LIVE]}},
                   "generate": True,
                   "live": {("v1beta", MODEL, "header"): False,
                            ("v1beta", MODEL, "query"): True}}
        reading = live_probe.summarise_results(summary)
        self.assertIn("only with the key in the URL", reading)

    def test_env_report_never_shows_values(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": FAKE_KEY,
                                          "HTTPS_PROXY": "http://proxy.invalid:8080"}):
            report = live_probe.env_report()
        self.assertIn("env-key=present", report)
        self.assertIn("proxy=present", report)
        self.assertNotIn(FAKE_KEY, report)
        self.assertNotIn("proxy.invalid", report)
        self.assertIn("google-genai=", report)


class FakeLiveServer:
    """Plays Google: v1beta closes 1007 (reason may echo the key), v1alpha
    accepts, and a setup naming the OTHER_LIVE model always accepts."""

    def __init__(self, echo_key_in_close: bool = False):
        self.seen = []          # (path, x-goog-api-key header, setup model)
        self.echo_key_in_close = echo_key_in_close
        self._server = None
        self.base_uri = ""

    async def __aenter__(self):
        async def handler(ws):
            path = ws.request.path
            header = ws.request.headers.get("x-goog-api-key", "")
            raw = await ws.recv()                       # the setup message
            try:
                model = json.loads(raw)["setup"]["model"]
            except Exception:                           # noqa: BLE001
                model = ""
            self.seen.append((path, header, model))
            if "other-live" in model:
                await ws.send('{"setupComplete": {}}')
                await ws.close(code=1000)
            elif ".v1beta." in path:
                reason = "API key not valid. Please pass a valid API key."
                if self.echo_key_in_close:
                    reason += f" (got {header})"
                await ws.close(code=1007, reason=reason)
            else:
                await ws.send('{"setupComplete": {}}')
                await ws.close(code=1000)

        self._server = await websockets.serve(handler, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.base_uri = f"ws://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *exc):
        self._server.close()
        await self._server.wait_closed()


def _rest_transport(status: int = 200, message: str = "",
                    models: list | None = None) -> httpx.MockTransport:
    """REST fake: accepts the key by header or by the diagnostic query leg."""
    def handler(request: httpx.Request) -> httpx.Response:
        by_header = request.headers.get("x-goog-api-key") == FAKE_KEY
        by_query = request.url.params.get("key") == FAKE_KEY
        assert by_header or by_query, "probe must present the fake key somehow"
        if status != 200:
            return httpx.Response(status, json={"error": {"message": message}})
        if request.url.path.endswith(":generateContent"):
            return httpx.Response(200, json={"candidates": []})
        return httpx.Response(200, json={"models": models or []})
    return httpx.MockTransport(handler)


def _models_with_other_live() -> list:
    return [
        {"name": "models/gemini-text-plain",
         "supportedGenerationMethods": ["generateContent"]},
        {"name": OTHER_LIVE,
         "supportedGenerationMethods": ["bidiGenerateContent", "generateContent"]},
    ]


class ProbeLiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_handshake_accepted_reports_setup_complete(self):
        async with FakeLiveServer() as server:
            ok, line = await live_probe.probe_live(
                FAKE_KEY, "v1alpha", MODEL, base_uri=server.base_uri, recv_timeout=5)
        self.assertTrue(ok)
        self.assertIn("setupComplete", line)
        path, header, _model = server.seen[0]
        self.assertEqual(header, FAKE_KEY)               # header, not query...
        self.assertNotIn("key=", path)                   # ...never in the URL

    async def test_handshake_refused_reports_code_and_reason(self):
        async with FakeLiveServer() as server:
            ok, line = await live_probe.probe_live(
                FAKE_KEY, "v1beta", MODEL, base_uri=server.base_uri, recv_timeout=5)
        self.assertFalse(ok)
        self.assertIn("1007", line)
        self.assertIn("API key not valid", line)

    async def test_query_presentation_reaches_server_without_header(self):
        async with FakeLiveServer() as server:
            ok, line = await live_probe.probe_live(
                FAKE_KEY, "v1alpha", MODEL, base_uri=server.base_uri, recv_timeout=5,
                presentation="query")
        self.assertTrue(ok)
        path, header, _model = server.seen[0]
        self.assertEqual(header, "")
        self.assertIn(f"key={FAKE_KEY}", path)           # diagnostic leg only
        self.assertNotIn(FAKE_KEY, line)                 # but never in the report
        self.assertIn("?key= diagnostic", line)

    async def test_server_echoed_key_is_scrubbed_from_report(self):
        async with FakeLiveServer(echo_key_in_close=True) as server:
            ok, line = await live_probe.probe_live(
                FAKE_KEY, "v1beta", MODEL, base_uri=server.base_uri, recv_timeout=5)
        self.assertFalse(ok)
        self.assertNotIn(FAKE_KEY, line)
        self.assertNotIn(FAKE_KEY[4:-4], line)

    async def test_unreachable_live_is_could_not_ask_not_refused(self):
        ok, line = await live_probe.probe_live(
            FAKE_KEY, "v1beta", MODEL, base_uri="ws://127.0.0.1:1", recv_timeout=2)
        self.assertIsNone(ok)
        self.assertIn("could not ask", line)


class ProbeRestTests(unittest.IsolatedAsyncioTestCase):
    async def test_rest_accepts_key(self):
        ok, line = await live_probe.probe_rest(FAKE_KEY, transport=_rest_transport())
        self.assertTrue(ok)
        self.assertIn("HTTP 200", line)

    async def test_rest_refuses_key_and_reports_message(self):
        ok, line = await live_probe.probe_rest(
            FAKE_KEY, transport=_rest_transport(400, "API key not valid."))
        self.assertFalse(ok)
        self.assertIn("HTTP 400", line)
        self.assertIn("API key not valid", line)


class ProbeModelsTests(unittest.IsolatedAsyncioTestCase):
    async def test_pagination_and_live_detection(self):
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.headers.get("x-goog-api-key") == FAKE_KEY
            if request.url.params.get("pageToken") == "page2":
                return httpx.Response(200, json={
                    "models": [{"name": OTHER_LIVE,
                                "supportedGenerationMethods": ["bidiGenerateContent"]}]})
            return httpx.Response(200, json={
                "models": [{"name": "models/gemini-text-plain",
                            "supportedGenerationMethods": ["generateContent"]}],
                "nextPageToken": "page2"})

        ok, line, live, total, first_text = await live_probe.probe_models(
            FAKE_KEY, "v1beta", transport=httpx.MockTransport(handler))
        self.assertTrue(ok)
        self.assertEqual(total, 2)
        self.assertEqual(live, [OTHER_LIVE])
        self.assertEqual(first_text, "models/gemini-text-plain")
        self.assertIn("2 models, 1 Live-capable", line)

    async def test_error_reason_is_reported_sanitized(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"error": {
                "message": "Permission denied",
                "details": [{"reason": "API_KEY_EXPIRED"}]}})

        ok, line, live, _total, _text = await live_probe.probe_models(
            FAKE_KEY, "v1alpha", transport=httpx.MockTransport(handler))
        self.assertFalse(ok)
        self.assertIn("HTTP 403", line)
        self.assertIn("API_KEY_EXPIRED", line)
        self.assertEqual(live, [])

    async def test_query_presentation_sends_no_header(self):
        seen_headers = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(request.headers.get("x-goog-api-key", ""))
            assert request.url.params.get("key") == FAKE_KEY
            return httpx.Response(200, json={"models": []})

        ok, line, _live, _total, _text = await live_probe.probe_models(
            FAKE_KEY, "v1beta", transport=httpx.MockTransport(handler),
            presentation="query")
        self.assertTrue(ok)
        self.assertEqual(seen_headers, [""])
        self.assertIn("[?key= diagnostic]", line)
        self.assertNotIn(FAKE_KEY, line)


class ProbeGenerateTests(unittest.IsolatedAsyncioTestCase):
    async def test_generate_control_works(self):
        ok, line = await live_probe.probe_generate(
            FAKE_KEY, "v1beta", "models/gemini-text-plain",
            transport=_rest_transport())
        self.assertTrue(ok)
        self.assertIn("plain text call works", line)

    async def test_generate_control_refused(self):
        ok, line = await live_probe.probe_generate(
            FAKE_KEY, "v1beta", "models/gemini-text-plain",
            transport=_rest_transport(400, "API key not valid."))
        self.assertFalse(ok)
        self.assertIn("HTTP 400", line)


class RunProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_report_minimal_handshake_works_on_v1alpha(self):
        async with FakeLiveServer() as server:
            lines, summary = await live_probe.run_probe_detailed(
                FAKE_KEY, MODEL, session_version="v1beta",
                transport=_rest_transport(), live_base_uri=server.base_uri,
                log_path=None)
        joined = "\n".join(lines)
        self.assertIn(live_probe.preview(FAKE_KEY), lines[0])
        self.assertIn("REST /v1beta/models → HTTP 200", joined)
        self.assertIn("REST /v1alpha/models → HTTP 200", joined)
        self.assertIn("Live v1beta handshake", joined)
        self.assertIn("setupComplete", joined)
        self.assertIn("minimal Live handshake worked", joined)
        self.assertNotIn(FAKE_KEY, joined)               # key-safe end to end
        self.assertTrue(live_probe._live_ok(summary))
        header_legs = [s for s in server.seen if s[1] == FAKE_KEY]
        query_legs = [s for s in server.seen if s[1] == ""]
        self.assertEqual(len(header_legs), 2)            # both versions, header
        self.assertEqual(len(query_legs), 1)             # session version, query

    async def test_second_listed_model_is_tried_and_can_succeed(self):
        async with FakeLiveServer() as server:
            lines, summary = await live_probe.run_probe_detailed(
                FAKE_KEY, MODEL, session_version="v1beta",
                transport=_rest_transport(models=_models_with_other_live()),
                live_base_uri=server.base_uri, log_path=None)
        joined = "\n".join(lines)
        self.assertIn("generateContent control", joined)
        self.assertTrue(live_probe._live_ok(summary))
        tried = [model for _path, _header, model in server.seen]
        self.assertIn(OTHER_LIVE, tried)

    async def test_report_persists_to_the_diag_log(self):
        log_path = pathlib.Path(__file__).resolve().parent / "_diag_test.log"
        try:
            async with FakeLiveServer() as server:
                lines, _summary = await live_probe.run_probe_detailed(
                    FAKE_KEY, MODEL, session_version="v1beta",
                    transport=_rest_transport(),
                    live_base_uri=server.base_uri, log_path=log_path)
            text = log_path.read_text(encoding="utf-8")
            self.assertIn("DIAG:", text)
            self.assertNotIn(FAKE_KEY, text)
            self.assertEqual(text.count("DIAG:"), len(lines))
        finally:
            log_path.unlink(missing_ok=True)

    async def test_no_key_saved_reports_so(self):
        lines, summary = await live_probe.run_probe_detailed("", MODEL, log_path=None)
        self.assertEqual(len(lines), 3)
        self.assertIn("nothing to check", lines[2])
        self.assertFalse(live_probe._live_ok(summary))


class DiagnoseScriptTests(unittest.TestCase):
    """scripts/diagnose_live_key.py: importable without side effects, exit-code
    logic pure. Key input itself is getpass in main() — never argv."""

    def _load_script(self):
        path = (pathlib.Path(__file__).resolve().parent.parent
                / "scripts" / "diagnose_live_key.py")
        spec = importlib.util.spec_from_file_location("diagnose_live_key", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_exit_code_only_zero_on_live_success(self):
        module = self._load_script()
        good = {"live": {("v1beta", MODEL, "header"): True}}
        bad = {"live": {("v1beta", MODEL, "header"): False}}
        self.assertEqual(module.exit_code_for(good), 0)
        self.assertEqual(module.exit_code_for(bad), 1)
        self.assertEqual(module.exit_code_for({"live": {}}), 1)


class MainWiringTests(unittest.TestCase):
    """main.py/ui.py import Qt or run the app, so their wiring is verified as
    source, like the header scan in test_gemini_api_version.py."""

    def _src(self, name):
        return (pathlib.Path(__file__).resolve().parent.parent / name) \
            .read_text(encoding="utf-8")

    def test_probe_helper_defined_and_called_once_at_key_branch(self):
        src = self._src("main.py")
        self.assertEqual(src.count("def _maybe_probe_live_key("), 1)
        self.assertEqual(src.count("_maybe_probe_live_key(\n"), 1)
        branch = src.index('close_codes.kind(err_str) == "key"')
        self.assertLess(branch, src.index("_maybe_probe_live_key(", branch))

    def test_connect_sites_log_length_never_key(self):
        self.assertIn("keylen=", self._src("main.py"))
        self.assertIn("keylen=", self._src("core/gemini.py"))

    def test_setup_has_a_diagnostics_button(self):
        src = self._src("ui.py")
        self.assertIn("RUN LIVE DIAGNOSTICS", src)
        self.assertIn("def _run_diagnostics", src)
        self.assertIn("run_probe_detailed", src)


if __name__ == "__main__":
    unittest.main()
