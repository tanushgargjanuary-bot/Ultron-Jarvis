"""Shared worker lifecycle for ring-based ULTRON child processes."""

from __future__ import annotations

import mmap
import os
import struct
import time
from pathlib import Path

from ultron_workers.ring import (
    CONTROL_SEGMENT_SIZE,
    FRAME_PREFIX_SIZE,
    MAGIC,
    MAGIC_OFFSET,
    RingReader,
)

HEAD_OFFSET = 0
TAIL_OFFSET = 8
CAPACITY_OFFSET = 16
PRODUCER_PID_OFFSET = 24
EPOCH_OFFSET = 32
CONTROL = 0x01
TOOL_CALL = 0x02
SHUTDOWN = 0x07
HEARTBEAT = 0x04
U64_MASK = (1 << 64) - 1
READY_PAYLOAD = b"\x08\x01\x20\x01"
# §2.3: the HEARTBEAT payload is {timestamp_ns, rss_bytes, uptime_ns}. Written as three
# little-endian u64s rather than a protobuf so a worker with no prost dependency can emit it;
# the supervisor reads the fixed 24-byte layout. A protobuf encoding would need a schema and
# a codegen step in the Python worker for one three-field message.
HEARTBEAT_INTERVAL_S = 2.0


class RingWriter:
    def __init__(self, path: str, expected_epoch: int) -> None:
        self.path = Path(path)
        self._file = self.path.open("r+b")
        try:
            self._mapping = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_WRITE)
            if len(self._mapping) < CONTROL_SEGMENT_SIZE:
                raise ValueError("ring is shorter than its control segment")
            if self._mapping[MAGIC_OFFSET : MAGIC_OFFSET + len(MAGIC)] != MAGIC:
                raise ValueError("ring magic does not match")
            self.capacity = struct.unpack_from("<Q", self._mapping, CAPACITY_OFFSET)[0]
            if self.capacity == 0 or self.capacity & (self.capacity - 1):
                raise ValueError("ring capacity must be a non-zero power of two")
            if len(self._mapping) != CONTROL_SEGMENT_SIZE + self.capacity:
                raise ValueError("ring file size does not match its capacity")
            epoch = struct.unpack_from("<Q", self._mapping, EPOCH_OFFSET)[0]
            if epoch != expected_epoch:
                raise ValueError(f"expected ring epoch {expected_epoch}, found {epoch}")
            struct.pack_into(
                "<I", self._mapping, PRODUCER_PID_OFFSET, os.getpid()
            )
            self._mapping.flush()
        except Exception:
            if hasattr(self, "_mapping"):
                self._mapping.close()
            self._file.close()
            raise

    def write_frame(self, frame_type: int, payload: bytes) -> None:
        head = struct.unpack_from("<Q", self._mapping, HEAD_OFFSET)[0]
        tail = struct.unpack_from("<Q", self._mapping, TAIL_OFFSET)[0]
        used = (head - tail) & U64_MASK
        frame_size = FRAME_PREFIX_SIZE + len(payload)
        if used > self.capacity or used + frame_size > self.capacity:
            raise BufferError("ring is full")

        encoded = struct.pack("<I", len(payload)) + bytes([frame_type]) + payload
        offset = head & (self.capacity - 1)
        first_length = min(len(encoded), self.capacity - offset)
        data_start = CONTROL_SEGMENT_SIZE + offset
        self._mapping[data_start : data_start + first_length] = encoded[:first_length]
        if first_length < len(encoded):
            remaining = encoded[first_length:]
            self._mapping[
                CONTROL_SEGMENT_SIZE : CONTROL_SEGMENT_SIZE + len(remaining)
            ] = remaining
        # No flush here: the flush after publishing HEAD syncs the whole
        # mapping (data + head) before write_frame returns.
        struct.pack_into("<Q", self._mapping, HEAD_OFFSET, (head + frame_size) & U64_MASK)
        self._mapping.flush()

    def close(self) -> None:
        self._mapping.close()
        self._file.close()


class Worker:
    """Open the orchestrator's rings, announce readiness, and await shutdown."""

    def __init__(self) -> None:
        self.ring_down = os.environ["ULTRON_RING_DOWN"]
        self.ring_up = os.environ["ULTRON_RING_UP"]
        self.epoch = int(os.environ["ULTRON_RING_EPOCH"])

    def handle(self, payload: bytes) -> bytes:
        raise NotImplementedError("worker subclasses must implement handle()")

    def _heartbeat_payload(self) -> bytes:
        """§2.3 HEARTBEAT = {timestamp_ns, rss_bytes, uptime_ns}, three little-endian u64s.

        rss_bytes is read from /proc/self/status rather than via the supervisor's OOM
        polling, so the worker reports its own footprint and the two checks are independent:
        a worker that is scheduled but misbehaving still reports, and one whose /proc read
        fails falls back to 0 rather than dying.
        """
        try:
            with open("/proc/self/status", "r", encoding="ascii") as handle:
                rss_kb = 0
                for line in handle:
                    if line.startswith("VmRSS:"):
                        rss_kb = int(line.split()[1])
                        break
        except (OSError, ValueError, IndexError):
            rss_kb = 0
        return struct.pack(
            "<QQQ",
            time.monotonic_ns(),
            rss_kb * 1024,
            int((time.monotonic() - self._started_at) * 1e9),
        )

    def run(self) -> None:
        with RingReader(self.ring_down, self.epoch) as down:
            up = RingWriter(self.ring_up, self.epoch)
            self._started_at = time.monotonic()
            next_heartbeat = self._started_at + HEARTBEAT_INTERVAL_S
            try:
                up.write_frame(CONTROL, READY_PAYLOAD)
                while True:
                    frame = down.read_frame()
                    # Send a heartbeat on a wall-clock cadence, not on frame arrival: a worker
                    # that is idle must still prove it is alive, and that is precisely the
                    # case a SIGSTOP test creates. Doing it here means one loop, no thread,
                    # and no lock against the ring writer (which is single-producer).
                    now = time.monotonic()
                    if now >= next_heartbeat:
                        try:
                            up.write_frame(HEARTBEAT, self._heartbeat_payload())
                        except BufferError:
                            # A full ring must not kill the worker: the supervisor's OOM and
                            # timeout guards are the failure detectors, and a heartbeat that
                            # cannot be queued is a symptom of backpressure, not a fault.
                            pass
                        # Advance by the interval rather than to `now`, so a late wakeup does
                        # not silently halve the beat rate; if it fell far behind, resync so
                        # the loop does not try to catch up with a burst of frames.
                        next_heartbeat += HEARTBEAT_INTERVAL_S
                        if next_heartbeat < now:
                            next_heartbeat = now + HEARTBEAT_INTERVAL_S
                    if frame is None:
                        time.sleep(0.0001)
                        continue
                    payload = bytes(frame.payload)
                    if isinstance(frame.payload, memoryview):
                        frame.payload.release()
                    if frame.type_id == SHUTDOWN:
                        return
                    if frame.type_id == TOOL_CALL:
                        self.handle(payload)
                        continue
                    raise ValueError(f"unexpected frame type {frame.frame_type}")
            finally:
                up.close()


if __name__ == "__main__":
    Worker().run()
