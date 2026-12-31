"""#172: radar findings persist across restarts; dedupe survives the restart."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core.opportunity_radar import (MAX_STORED_FINDINGS, Radar, Signal,
                                    fingerprint, load_radar, save_radar)

NOW = 1_700_000_000.0


def _signal(index, **overrides):
    fields = {"kind": "failure_pattern", "subject": f"suite-{index}",
              "detail": f"detail {index}", "impact": 1.0, "confidence": 1.0,
              "urgency": 0.0, "source": "test"}
    fields.update(overrides)
    return Signal(**fields)


def _radar_with_findings(count=3):
    radar = Radar()
    radar.ingest([_signal(i) for i in range(count)], now=NOW)
    return radar


class PersistenceRoundTrip(unittest.TestCase):

    def test_save_load_preserves_findings_and_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            radar = _radar_with_findings()
            self.assertTrue(save_radar(radar, path))
            loaded = load_radar(path)
            self.assertIsNotNone(loaded)
            before = {f.fingerprint: (f.count, f.first_seen)
                      for f in radar.known()}
            after = {f.fingerprint: (f.count, f.first_seen)
                     for f in loaded.known()}
            self.assertEqual(before, after)

    def test_dedupe_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            radar = _radar_with_findings(1)
            self.assertTrue(save_radar(radar, path))
            loaded = load_radar(path)
            # A repoll after restart must fold into the known finding, not
            # re-surface it as brand new.
            fresh = loaded.ingest([_signal(0, detail="detail 0")], now=NOW + 100)
            self.assertEqual(fresh, [])
            known = loaded.known()
            self.assertEqual(len(known), 1)
            self.assertEqual(known[0].count, 2)
            self.assertEqual(known[0].first_seen, NOW)
            self.assertEqual(known[0].last_seen, NOW + 100)

    def test_cap_keeps_highest_scored(self):
        radar = Radar(min_score=0.0)
        signals = [Signal(kind="failure_pattern", subject=f"s{i}", detail="",
                          impact=0.5, confidence=0.5, urgency=i / 100.0,
                          source="t")
                   for i in range(MAX_STORED_FINDINGS + 25)]
        radar.ingest(signals, now=NOW)
        saved = radar.to_dict()
        self.assertEqual(len(saved["findings"]), MAX_STORED_FINDINGS)
        scores = [row["score"] for row in saved["findings"]]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_load_missing_or_corrupt_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(load_radar(Path(tmp) / "absent.json"))
            broken = Path(tmp) / "broken.json"
            broken.write_text("{not json", encoding="utf-8")
            self.assertIsNone(load_radar(broken))
            wrong_shape = Path(tmp) / "list.json"
            wrong_shape.write_text("[1, 2, 3]", encoding="utf-8")
            self.assertIsNone(load_radar(wrong_shape))

    def test_malformed_rows_skipped_not_fatal(self):
        kept = fingerprint(_signal(9))
        data = {"findings": [
            {"fingerprint": "ok", "kind": "k", "subject": "s", "score": 3},
            {"kind": "k", "subject": "no-fingerprint"},
            {"fingerprint": "x", "kind": "k"},                      # no subject
            {"fingerprint": "y", "kind": "k", "subject": "s",
             "score": "nan-ish"},                                   # bad number → skipped
            "not-a-dict",
            {"fingerprint": kept, "kind": "failure_pattern",
             "subject": "suite-9", "sources": ["a", 7]},
        ]}
        radar = Radar.from_dict(data)
        fps = {f.fingerprint for f in radar.known()}
        self.assertIn("ok", fps)
        self.assertIn(kept, fps)
        self.assertNotIn("x", fps)
        self.assertEqual(len(radar.known()), 2)

    def test_knobs_restored_and_bad_knobs_tolerated(self):
        radar = Radar.from_dict({"min_score": 2.5, "window_s": 42.0,
                                 "findings": []})
        self.assertEqual(radar.min_score, 2.5)
        self.assertEqual(radar.window_s, 42.0)
        broken = Radar.from_dict({"min_score": "high", "window_s": None,
                                  "findings": [{"fingerprint": "f",
                                                "kind": "k", "subject": "s"}]})
        self.assertEqual(len(broken.known()), 1)  # finding survived bad knobs

    def test_save_failure_returns_false_and_keeps_memory(self):
        radar = _radar_with_findings(1)
        # A directory path: write must fail cleanly, memory untouched.
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(save_radar(radar, Path(tmp)))
            self.assertEqual(len(radar.known()), 1)

    def test_atomic_save_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "radar.json"
            self.assertTrue(save_radar(_radar_with_findings(1), path))
            leftovers = [p.name for p in Path(tmp).iterdir()
                         if p.name != "radar.json"]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
