"""Canonical-byte parity tests for the Python protobuf encoding.

These were originally pytest-style functions, which `unittest discover`
silently collects as zero tests -- so CI never actually ran the
cross-language byte-parity check. They are unittest.TestCase methods now
(2026-12-27 overlooked-depths pass) so the existing CI runner executes
them; pytest still collects TestCase classes too.
"""

import json
import unittest
from pathlib import Path

from ultron_workers.proto import (
    CapabilityProof,
    EffectCommitment,
    HeartbeatPayload,
    Intent,
    LogPayload,
    UltronToolCall,
)

VECTORS = Path(__file__).resolve().parents[3] / "tests" / "phase1" / "canonical_vectors"


def build_vector(name):
    if name == "empty":
        return UltronToolCall()
    if name == "optional_empty":
        return UltronToolCall(intent=Intent(rationale=""))
    if name == "standard":
        return UltronToolCall(
            intent=Intent(
                tool_name="echo.say",
                resource_uri="internal://echo",
                arguments_hash=bytes([0x11]) * 32,
                provenance=1,
                rationale="hello",
                dag_node_id="node-a",
                parent_intent_id="parent",
            ),
            proof=CapabilityProof(
                issuer_public_key=bytes([0x22]) * 32,
                signature=bytes([0x33]) * 64,
                policy_hash=bytes([0x44]) * 32,
                attenuation=[bytes([0x55]), bytes([0x66])],
            ),
            effect=EffectCommitment(
                pre_state_hash=bytes([0x77]) * 32,
                post_state_hash=bytes([0x88]) * 32,
                syscall_class=1,
                effectuation_tier="T0",
                estimated_duration_ns=500,
            ),
            nonce=bytes(range(16)),
            timestamp_ns=1,
            schema_version="ultron.v1",
        )
    if name == "negative":
        return UltronToolCall(
            intent=Intent(tool_name="n"),
            proof=CapabilityProof(),
            effect=EffectCommitment(estimated_duration_ns=-1),
            nonce=b"\x00",
            timestamp_ns=-1,
        )
    raise AssertionError(f"unknown vector: {name}")


class ProtoRoundtripTests(unittest.TestCase):
    def test_python_serialization_matches_all_fixed_vectors(self):
        metadata = json.loads((VECTORS / "canonical_vectors.json").read_text())
        self.assertEqual(len(metadata["vectors"]), 4)
        for item in metadata["vectors"]:
            encoded = build_vector(item["name"]).SerializeToString(deterministic=True)
            checked_in = (VECTORS / item["file"]).read_bytes()
            self.assertEqual(encoded, checked_in,
                             f"Python serialization differs for {item['name']}")
            self.assertEqual(encoded.hex(), item["hex"], "hex reference differs")

    def test_heartbeat_and_log_payloads_roundtrip(self):
        # §2.2 HEARTBEAT (0x04) / LOG (0x05) payloads, blueprint-specified.
        heartbeat = HeartbeatPayload(timestamp_ns=123, rss_bytes=45_000_000,
                                     uptime_ns=678)
        self.assertEqual(
            HeartbeatPayload.FromString(heartbeat.SerializeToString()), heartbeat)
        log = LogPayload(level=3, target="ultron-core::dag",
                         message="node dispatched", fields_json='{"duration_us":1}')
        self.assertEqual(LogPayload.FromString(log.SerializeToString()), log)

    def test_optional_empty_rationale_has_explicit_presence(self):
        call = build_vector("optional_empty")
        self.assertTrue(call.intent.HasField("rationale"))
        self.assertEqual(call.SerializeToString(deterministic=True),
                         (VECTORS / "optional_empty.bin").read_bytes())


if __name__ == "__main__":
    unittest.main()
