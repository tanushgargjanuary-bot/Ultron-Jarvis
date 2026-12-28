"""Tests for ultron_workers.ring.RingReader against the Rust-built fixture.

Converted from pytest style to stdlib unittest (2026-12-26) so the suite
runs under the same `python -m unittest` command as every other worker
suite — see the testing-discipline rule in AGENTS.md. The fixture is a
host-built artifact (a Rust producer writes /dev/shm/ultron/test-ring);
when it has not been built on this machine the tests skip with that reason
named, instead of failing or silently not existing.
"""

import os
import shutil
import struct
import tempfile
import unittest
from pathlib import Path

from ultron_workers.ring import (
    CONTROL_SEGMENT_SIZE,
    HEAD_OFFSET,
    MAGIC_OFFSET,
    TAIL_OFFSET,
    EpochMismatch,
    InvalidHeader,
    RingReader,
    TornFrame,
    decode_tool_result,
)

FIXTURE_PATH = Path("/dev/shm/ultron/test-ring")
EXPECTED_EPOCH = 7


class RingReaderFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not FIXTURE_PATH.is_file():
            raise unittest.SkipTest(
                f"Rust ring fixture not built at {FIXTURE_PATH}; "
                "build the ring fixture before running these tests")

    def _copy_fixture(self, tmpdir, name):
        dest = Path(tmpdir) / name
        shutil.copyfile(FIXTURE_PATH, dest)
        return dest

    def test_header_pid_and_tool_result_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader_path = self._copy_fixture(tmp, "reader-ring")
            with RingReader(reader_path, expected_epoch=EXPECTED_EPOCH) as ring:
                self.assertEqual(ring.capacity, 4096)
                self.assertEqual(ring.epoch, EXPECTED_EPOCH)
                self.assertEqual(ring.producer_pid, 0)
                self.assertEqual(ring.consumer_pid, os.getpid())

                frame = ring.read_frame()
                self.assertIsNotNone(frame)
                self.assertEqual(frame.frame_type, "TOOL_RESULT")
                result = decode_tool_result(frame.payload)
                self.assertEqual(result.dag_node_id, "fixture-node")
                self.assertEqual(result.nonce, bytes(range(16)))
                self.assertEqual(result.outcome, 1)
                self.assertEqual(result.actual_post_state_hash, bytes([0xAA]) * 32)
                self.assertEqual(result.duration_ns, 1234)
                self.assertEqual(result.result_payload_hash, bytes([0xBB]) * 32)
                self.assertIsNone(ring.read_frame())
                frame.payload.release()

    def test_truncated_frame_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            truncated_path = self._copy_fixture(tmp, "truncated-ring")
            with truncated_path.open("r+b") as ring_file:
                ring_file.seek(HEAD_OFFSET)
                head = struct.unpack("<Q", ring_file.read(8))[0]
                ring_file.seek(TAIL_OFFSET)
                tail = struct.unpack("<Q", ring_file.read(8))[0]
                ring_file.seek(CONTROL_SEGMENT_SIZE + (tail & (4096 - 1)))
                payload_length = struct.unpack("<I", ring_file.read(4))[0]
                self.assertEqual(head - tail, 5 + payload_length)
                ring_file.seek(HEAD_OFFSET)
                ring_file.write(struct.pack("<Q", head - 1))

            with RingReader(truncated_path, expected_epoch=EXPECTED_EPOCH) as ring:
                with self.assertRaises(TornFrame):
                    ring.read_frame()

    def test_invalid_magic_and_epoch_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            wrong_magic_path = self._copy_fixture(tmp, "wrong-magic-ring")
            with wrong_magic_path.open("r+b") as ring_file:
                ring_file.seek(MAGIC_OFFSET)
                ring_file.write(b"BADMAGIC")
            with self.assertRaises(InvalidHeader):
                RingReader(wrong_magic_path, expected_epoch=EXPECTED_EPOCH)

            with self.assertRaisesRegex(EpochMismatch, "expected epoch"):
                RingReader(FIXTURE_PATH, expected_epoch=EXPECTED_EPOCH + 1)


if __name__ == "__main__":
    unittest.main()
