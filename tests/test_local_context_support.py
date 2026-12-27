"""Context-length support: GGUF metadata reading, server hints, model-aware carryover.

These pin the Jarvis-integration behaviour added for low-context local models:
a model's real context window is recorded (never guessed), corrupt GGUF files
are flagged, and conversation carry-over shrinks to fit small models.
"""

import struct
import tempfile
import unittest
from pathlib import Path

from core.conversation_context import budget_for_context, carryover_block
from core.local_detector import _gguf_context_tokens, _openai_server_models, _scan_gguf_folder


def _gguf(context=8192, name="tiny-2b", truncate=False):
    def s(text):
        raw = text.encode()
        return struct.pack("<Q", len(raw)) + raw

    def kv(key, vtype, payload):
        return s(key) + struct.pack("<I", vtype) + payload

    blob = b"GGUF" + struct.pack("<IQQ", 3, 0, 2) + b"".join([
        kv("general.name", 8, s(name)),
        kv("llama.context_length", 10, struct.pack("<Q", context)),
    ]) + b"\x00" * 32
    return blob[:30] if truncate else blob


class GgufContextTests(unittest.TestCase):
    def test_reads_context_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.gguf"
            path.write_bytes(_gguf(context=32768))
            self.assertEqual(_gguf_context_tokens(path), (32768, True))

    def test_truncated_and_foreign_files_are_flagged_not_fatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.gguf"
            bad.write_bytes(_gguf(truncate=True))
            self.assertEqual(_gguf_context_tokens(bad), (0, False))
            other = Path(tmp) / "other.gguf"
            other.write_bytes(b"NOTGGUF" + b"\x00" * 32)
            self.assertEqual(_gguf_context_tokens(other), (0, False))

    def test_scan_records_context_and_header_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "tiny-2b.gguf").write_bytes(_gguf(context=4096))
            (folder / "broken-2b.gguf").write_bytes(b"GGUF" + b"\xff" * 40)
            seen: set[str] = set()
            found = {m.name: m for m in _scan_gguf_folder(folder, "ollama", "http://127.0.0.1:11434/v1", seen)}
            self.assertEqual(found["tiny-2b"].context_tokens, 4096)
            self.assertTrue(found["tiny-2b"].header_ok)
            self.assertFalse(found["broken-2b"].header_ok)


class ServerHintTests(unittest.TestCase):
    def test_openai_listing_keeps_context_hints_only_when_exposed(self):
        models = _openai_server_models(
            "vllm",
            {"data": [{"id": "big-8b", "max_model_len": 131072}, {"id": "mystery-2b"}]},
            "http://127.0.0.1:8000",
            "http://127.0.0.1:8000/v1",
        )
        by_name = {m.name: m for m in models}
        self.assertEqual(by_name["big-8b"].context_tokens, 131072)
        self.assertEqual(by_name["mystery-2b"].context_tokens, 0)  # unknown stays unknown


class CarryoverBudgetTests(unittest.TestCase):
    def test_unknown_context_keeps_historical_budget(self):
        self.assertEqual(budget_for_context(0), 24000)

    def test_small_model_gets_small_budget_large_gets_large(self):
        self.assertLess(budget_for_context(4096), budget_for_context(131072))

    def test_carryover_truncates_more_for_small_model(self):
        turns = [f"turn {i} " + "x" * 100 for i in range(50)]
        small = carryover_block(turns, context_tokens=1024)
        large = carryover_block(turns, context_tokens=131072)
        self.assertLess(len(small), len(large))
        self.assertIn("turn 49", small)

    def test_explicit_limit_still_wins(self):
        turns = [f"turn {i} " + "x" * 100 for i in range(50)]
        block = carryover_block(turns, limit=500, context_tokens=131072)
        self.assertIn("turn 49", block)
        self.assertNotIn("turn 0 ", block)


if __name__ == "__main__":
    unittest.main()
