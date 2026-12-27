"""Safety/contract tests for model discovery: bounded scans, GGUF context parsing,
loopback-only probing, selection honesty about unknown context, switch governance."""

from __future__ import annotations

import json
import os
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from ultron_workers.model_discovery import (
    LocalModel,
    ModelSwitcher,
    Requirements,
    best_model,
    parse_gguf_bytes,
    parse_ollama_tags,
    parse_openai_models,
    probe_local_servers,
    scan_disk_models,
    select_models,
    verify_model_load,
)


def _gguf_string(text: str) -> bytes:
    raw = text.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _gguf_kv(key: str, vtype: int, payload: bytes) -> bytes:
    return _gguf_string(key) + struct.pack("<I", vtype) + payload


def build_gguf(context: int = 32768, name: str = "test-model", extra: bytes = b"") -> bytes:
    kvs = b"".join([
        _gguf_kv("general.architecture", 8, _gguf_string("llama")),
        _gguf_kv("general.name", 8, _gguf_string(name)),
        _gguf_kv("llama.context_length", 10, struct.pack("<Q", context)),  # uint64
        _gguf_kv("llama.embedding_length", 4, struct.pack("<I", 4096)),  # uint32
        _gguf_kv("general.file_type", 4, struct.pack("<I", 5)),
        extra,
    ])
    header = b"GGUF" + struct.pack("<IQQ", 3, 12, 5 + (1 if extra else 0))
    return header + kvs + b"\x00" * 64


class GgufParsingTests(unittest.TestCase):
    def test_context_length_and_name_extracted(self):
        info = parse_gguf_bytes(build_gguf())
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.context_tokens, 32768)
        self.assertEqual(info.name, "test-model")
        self.assertEqual(info.architecture, "llama")
        self.assertTrue(info.metadata_ok)

    def test_non_gguf_returns_none(self):
        self.assertIsNone(parse_gguf_bytes(b"NOTGGUF" + b"\x00" * 32))
        self.assertIsNone(parse_gguf_bytes(b"GG"))

    def test_truncated_metadata_is_flagged_not_fatal(self):
        blob = build_gguf()[:40]  # cuts inside the first KV pairs
        info = parse_gguf_bytes(blob)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertFalse(info.metadata_ok)

    def test_absurd_string_length_rejected(self):
        header = b"GGUF" + struct.pack("<IQQ", 3, 0, 1)
        evil = header + struct.pack("<Q", 10 ** 9) + b"short"
        info = parse_gguf_bytes(evil)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertFalse(info.metadata_ok)


    def test_context_beyond_512_pairs_is_found(self):
        entries = [_gguf_kv(f"filler.{i}", 8, _gguf_string("x")) for i in range(600)]
        entries.append(_gguf_kv("llama.context_length", 10, struct.pack("<Q", 4096)))
        blob = b"GGUF" + struct.pack("<IQQ", 3, 0, len(entries)) + b"".join(entries)
        info = parse_gguf_bytes(blob)
        self.assertIsNotNone(info)
        self.assertEqual(info.context_tokens, 4096)
        self.assertTrue(info.metadata_ok)


class DiskScanTests(unittest.TestCase):
    def test_scans_known_homes_and_gguf_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            folder = home / ".lmstudio" / "models" / "qwen"
            folder.mkdir(parents=True)
            model_file = folder / "qwen2.5-7b-instruct-q4_k_m.gguf"
            model_file.write_bytes(build_gguf(context=131072, name="qwen2.5-7b"))
            (home / "models").mkdir()
            (home / "models" / "vision-3b.safetensors").write_bytes(b"\x00" * 128)
            result = scan_disk_models(home=home)
            by_name = {m.name: m for m in result.models}
            self.assertIn("qwen2.5-7b", by_name)
            self.assertEqual(by_name["qwen2.5-7b"].context_tokens, 131072)
            self.assertTrue(by_name["qwen2.5-7b"].header_ok)
            self.assertFalse(by_name["qwen2.5-7b"].running)
            self.assertIn("vision-3b", by_name)
            self.assertTrue(by_name["vision-3b"].has_vision)

    def test_corrupt_gguf_flagged_header_not_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "models").mkdir()
            (home / "models" / "broken-4b.gguf").write_bytes(b"GGUF" + b"\xff" * 40)
            result = scan_disk_models(home=home)
            broken = [m for m in result.models if m.name == "broken-4b"]
            self.assertEqual(len(broken), 1)
            self.assertFalse(broken[0].header_ok)

    def test_scan_caps_are_reported_truncated(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "models").mkdir()
            for i in range(30):
                (home / "models" / f"m{i}-1b.gguf").write_bytes(build_gguf())
            result = scan_disk_models(home=home, max_files=10)
            self.assertTrue(result.truncated)
            self.assertLessEqual(result.scanned_files, 11)

    def test_extra_root_whole_disk_style_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            drive = Path(tmp) / "drive"
            nested = drive / "some" / "deep" / "models"
            nested.mkdir(parents=True)
            (nested / "deep-2b.gguf").write_bytes(build_gguf(context=8192, name="deep-2b"))
            result = scan_disk_models(extra_roots=[drive], home=Path(tmp) / "empty-home")
            self.assertIn("deep-2b", {m.name for m in result.models})

    def test_ollama_manifest_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            manifest = home / ".ollama" / "models" / "manifests" / "registry.ollama.ai" / "library" / "llama3" / "8b"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"layers": [
                {"mediaType": "application/vnd.ollama.image.model", "size": 4661224676},
                {"mediaType": "application/vnd.ollama.image.template", "size": 1234},
            ]}), encoding="utf-8")
            result = scan_disk_models(home=home)
            found = [m for m in result.models if m.name == "llama3:8b"]
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].size_bytes, 4661224676)
            self.assertEqual(found[0].source, "manifest")


    def test_malformed_ollama_manifests_do_not_crash_scan(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            library = home / ".ollama" / "models" / "manifests" / "registry.ollama.ai" / "library"
            library.mkdir(parents=True)
            (library / "modelonly").write_text(json.dumps({"layers": [
                123,
                {"mediaType": "application/vnd.ollama.image.model", "size": "oops"},
                {"mediaType": "application/vnd.ollama.image.model", "size": 42},
            ]}), encoding="utf-8")
            result = scan_disk_models(home=home)
            self.assertEqual([m.size_bytes for m in result.models], [42])

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX FIFOs unavailable")
    def test_scan_skips_fifo_without_hanging(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "models"
            root.mkdir()
            os.mkfifo(root / "fake.gguf")
            result = scan_disk_models(extra_roots=[root], home=Path(td) / "home")
            self.assertEqual(result.models, [])


class ServerParsingTests(unittest.TestCase):
    def test_ollama_tags_parse_context_unknown(self):
        models = parse_ollama_tags({"models": [{"name": "qwen2.5:7b", "size": 4683074048}]},
                                   "http://127.0.0.1:11434/v1")
        self.assertEqual(len(models), 1)
        self.assertEqual(models[0].context_tokens, 0)  # honest unknown, not a guess
        self.assertTrue(models[0].running)

    def test_openai_models_context_hint(self):
        models = parse_openai_models("vllm", {"data": [
            {"id": "meta-llama/Llama-3.1-8B", "max_model_len": 131072},
            {"id": "plain-2b"},
        ]}, "http://127.0.0.1:8000/v1")
        self.assertEqual(models[0].context_tokens, 131072)
        self.assertEqual(models[1].context_tokens, 0)

    def test_probe_uses_only_loopback_and_injected_fetcher(self):
        seen: list[str] = []

        def fetcher(url: str):
            seen.append(url)
            if "11434" in url:
                return {"models": [{"name": "phi3:mini", "size": 1}]}
            return None

        models = probe_local_servers(fetcher=fetcher)
        self.assertEqual([m.name for m in models], ["phi3:mini"])
        self.assertTrue(all(u.startswith("http://127.0.0.1:") for u in seen))

    def test_probe_swallows_fetcher_exceptions(self):
        def boom(url: str):
            raise RuntimeError("down")

        self.assertEqual(probe_local_servers(fetcher=boom), [])


    def test_default_fetcher_probes_run_concurrently(self):
        barrier = threading.Barrier(4)
        arrived: list[str] = []

        def fake_default_fetcher(url):
            barrier.wait(timeout=10)
            arrived.append(url)
            return {"data": []}

        servers = (
            ("lmstudio", "http://127.0.0.1:1234", "/v1/models"),
            ("jan", "http://127.0.0.1:1337", "/v1/models"),
            ("llamacpp", "http://127.0.0.1:8080", "/v1/models"),
            ("vllm", "http://127.0.0.1:8000", "/v1/models"),
        )
        with mock.patch("ultron_workers.model_discovery._default_fetcher", fake_default_fetcher):
            found = probe_local_servers(servers=servers)
        self.assertEqual(found, [])
        self.assertEqual(len(arrived), 4)


class SelectionTests(unittest.TestCase):
    def _models(self) -> list[LocalModel]:
        return [
            LocalModel(name="small-3b", provider_id="ollama", source="server", running=True,
                       size_bytes=2_000_000_000, context_tokens=4096),
            LocalModel(name="big-32b", provider_id="lmstudio", source="gguf",
                       size_bytes=19_000_000_000, context_tokens=131072),
            LocalModel(name="mystery-7b", provider_id="ollama", source="manifest",
                       size_bytes=4_000_000_000, context_tokens=0),
        ]

    def test_unknown_context_ranked_below_known_sufficient(self):
        ranked = select_models(self._models(), Requirements(min_context_tokens=8192))
        names = [s.model.name for s in ranked]
        self.assertEqual(names[0], "big-32b")
        self.assertLess(names.index("big-32b"), names.index("mystery-7b"))
        mystery = ranked[names.index("mystery-7b")]
        self.assertTrue(any("unknown" in r for r in mystery.reasons))

    def test_hard_filters_exclude(self):
        ranked = select_models(self._models(), Requirements(need_vision=True))
        self.assertEqual(ranked, [])
        self.assertIsNone(best_model(self._models(), Requirements(need_vision=True)))
        small = select_models(self._models(), Requirements(max_size_gb=5.0))
        self.assertNotIn("big-32b", [s.model.name for s in small])

    def test_corrupt_header_excluded(self):
        bad = LocalModel(name="bad", provider_id="x", source="gguf", header_ok=False,
                         context_tokens=999999)
        self.assertEqual(select_models([bad]), [])


class VerifyAndSwitchTests(unittest.TestCase):
    def test_verify_ok_and_failures(self):
        model = LocalModel(name="m", provider_id="ollama", source="server")
        self.assertTrue(verify_model_load(model, lambda m, p: "OK").ok)
        self.assertFalse(verify_model_load(model, lambda m, p: "  ").ok)

        def boom(m, p):
            raise RuntimeError("load failed")

        self.assertFalse(verify_model_load(model, boom).ok)
        corrupt = LocalModel(name="c", provider_id="x", source="gguf", header_ok=False)
        self.assertFalse(verify_model_load(corrupt, lambda m, p: "OK").ok)

    def test_switch_deferred_until_task_end(self):
        switcher = ModelSwitcher("ollama:small-3b")
        switcher.begin_task()
        decision = switcher.request_switch("lmstudio:big-32b", reason="needs more context")
        self.assertFalse(decision.applied_now)
        self.assertEqual(switcher.current_id, "ollama:small-3b")
        applied = switcher.end_task()
        self.assertEqual(applied, "lmstudio:big-32b")
        self.assertEqual(switcher.current_id, "lmstudio:big-32b")

    def test_emergency_switch_mid_task_recorded(self):
        switcher = ModelSwitcher("ollama:small-3b")
        switcher.begin_task()
        decision = switcher.request_switch("ollama:other", emergency=True, reason="model died")
        self.assertTrue(decision.applied_now)
        self.assertEqual(switcher.history[-1]["event"], "switch_emergency_override")

    def test_begin_task_twice_raises(self):
        switcher = ModelSwitcher("a")
        switcher.begin_task()
        with self.assertRaises(RuntimeError):
            switcher.begin_task()


if __name__ == "__main__":
    unittest.main()
