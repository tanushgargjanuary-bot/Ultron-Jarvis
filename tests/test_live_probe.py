"""tests/test_live_probe.py — the Live key diagnostic, against a local server.

The probe exists to turn "1007 — API key not valid" from a guess into three
measured answers: does REST accept this key, does a raw Live handshake accept
it, and does the API version matter. These tests stand up a local WebSocket
server that plays Google both ways (accept on one version, close 1007 on the
other) and a mocked REST transport, so every branch of the report — including
"the key itself must never appear in a log line" — is checked offline.
"""

import os
import pathlib
import unittest

import httpx
import websockets

from core import live_probe

FAKE_KEY = "AQ.A" + "b" * 45 + "wxyz"          # 53 chars, AQ.-shaped, not real
MODEL = "models/gemini-3.1-flash-live-preview"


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


class FakeLiveServer:
    """Plays Google: v1beta closes 1007 (reason may echo the key), v1alpha accepts."""

    def __init__(self, echo_key_in_close: bool = False):
        self.seen = []          # (path, x-goog-api-key header) per connection
        self.echo_key_in_close = echo_key_in_close
        self._server = None
        self.base_uri = ""

    async def __aenter__(self):
        async def handler(ws):
            path = ws.request.path
            self.seen.append((path, ws.request.headers.get("x-goog-api-key", "")))
            await ws.recv()                       # the setup message
            if ".v1beta." in path:
                reason = "API key not valid. Please pass a valid API key."
                if self.echo_key_in_close:
                    reason += f" (got {ws.request.headers.get('x-goog-api-key', '')})"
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


def _rest_transport(status: int, message: str = "") -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-goog-api-key") == FAKE_KEY
        if status == 200:
            return httpx.Response(200, json={"models": []})
        return httpx.Response(status, json={"error": {"message": message}})
    return httpx.MockTransport(handler)


class ProbeLiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_handshake_accepted_reports_setup_complete(self):
        async with FakeLiveServer() as server:
            ok, line = await live_probe.probe_live(
                FAKE_KEY, "v1alpha", MODEL, base_uri=server.base_uri, recv_timeout=5)
        self.assertTrue(ok)
        self.assertIn("setupComplete", line)
        path, header = server.seen[0]
        self.assertEqual(header, FAKE_KEY)               # header, not query...
        self.assertNotIn("key=", path)                   # ...never in the URL

    async def test_handshake_refused_reports_code_and_reason(self):
        async with FakeLiveServer() as server:
            ok, line = await live_probe.probe_live(
                FAKE_KEY, "v1beta", MODEL, base_uri=server.base_uri, recv_timeout=5)
        self.assertFalse(ok)
        self.assertIn("1007", line)
        self.assertIn("API key not valid", line)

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
        ok, line = await live_probe.probe_rest(FAKE_KEY, transport=_rest_transport(200))
        self.assertTrue(ok)
        self.assertIn("HTTP 200", line)

    async def test_rest_refuses_key_and_reports_message(self):
        ok, line = await live_probe.probe_rest(
            FAKE_KEY, transport=_rest_transport(400, "API key not valid."))
        self.assertFalse(ok)
        self.assertIn("HTTP 400", line)
        self.assertIn("API key not valid", line)


class RunProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_report_reads_version_specific(self):
        async with FakeLiveServer() as server:
            lines = await live_probe.run_probe(
                FAKE_KEY, MODEL, session_version="v1beta",
                transport=_rest_transport(200), live_base_uri=server.base_uri)
        joined = "\n".join(lines)
        self.assertIn(live_probe.preview(FAKE_KEY), lines[0])
        self.assertIn("REST /v1beta/models → HTTP 200", joined)
        self.assertIn("Live v1beta handshake → closed 1007", joined)
        self.assertIn("Live v1alpha handshake → setupComplete", joined)
        self.assertIn("version-specific", joined)
        self.assertNotIn(FAKE_KEY, joined)               # key-safe end to end
        self.assertEqual(len(server.seen), 2)            # both versions probed

    async def test_no_key_saved_reports_so(self):
        lines = await live_probe.run_probe("", MODEL)
        self.assertEqual(len(lines), 2)
        self.assertIn("nothing to check", lines[1])


class MainWiringTests(unittest.TestCase):
    """main.py imports Qt, so its wiring is verified as source, like the
    header scan in test_gemini_api_version.py."""

    def test_probe_helper_defined_and_called_once_at_key_branch(self):
        src = pathlib.Path(__file__).resolve().parent.parent.joinpath("main.py") \
            .read_text(encoding="utf-8")
        self.assertEqual(src.count("def _maybe_probe_live_key("), 1)
        self.assertEqual(src.count("_maybe_probe_live_key(\n"), 1)
        branch = src.index('close_codes.kind(err_str) == "key"')
        self.assertLess(branch, src.index("_maybe_probe_live_key(", branch))


if __name__ == "__main__":
    unittest.main()
