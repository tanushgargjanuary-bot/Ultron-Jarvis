"""Read frames from the ULTRON shared-memory ring."""

from __future__ import annotations

import mmap
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

CONTROL_SEGMENT_SIZE = 4096
HEAD_OFFSET = 0
TAIL_OFFSET = 8
CAPACITY_OFFSET = 16
PRODUCER_PID_OFFSET = 24
CONSUMER_PID_OFFSET = 28
EPOCH_OFFSET = 32

# The blueprint leaves the remainder of the control page reserved. Task 002
# uses its first eight bytes for a format marker without moving §2.2 fields.
MAGIC_OFFSET = 40
MAGIC = b"ULTRON01"

FRAME_PREFIX_SIZE = 5
MAX_FRAME_SIZE = 16 * 1024 * 1024 - 64

FRAME_TYPES = {
    0x01: "CONTROL",
    0x02: "TOOL_CALL",
    0x03: "TOOL_RESULT",
    0x04: "HEARTBEAT",
    0x05: "LOG",
    0x06: "TENSOR",
    0x07: "SHUTDOWN",
    0x08: "TELEMETRY",
}

Buffer = Union[bytes, memoryview]


class RingError(Exception):
    """Base error for ring validation and frame decoding."""


class InvalidHeader(RingError):
    """The control segment is malformed or incompatible."""


class EpochMismatch(InvalidHeader):
    """The ring belongs to a different worker generation."""


class TornFrame(RingError):
    """The published ring contents do not contain a complete frame."""


class InvalidFrameType(RingError):
    """The frame uses an unknown type identifier."""


class InvalidProtobuf(RingError):
    """The TOOL_RESULT payload is malformed."""


@dataclass(frozen=True)
class Frame:
    frame_type: str
    type_id: int
    payload: Buffer


@dataclass(frozen=True)
class ToolResult:
    dag_node_id: str = ""
    nonce: bytes = b""
    outcome: int = 0
    actual_post_state_hash: bytes = b""
    denial_reason: int = 0
    duration_ns: int = 0
    result_payload_hash: bytes = b""


def _read_varint(data: Buffer, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    for _ in range(10):
        if offset >= len(data):
            raise InvalidProtobuf("truncated varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
    raise InvalidProtobuf("varint exceeds 64 bits")


def decode_tool_result(payload: Buffer) -> ToolResult:
    """Decode the §4.2 UltronToolResult protobuf fields without a protobuf dependency."""
    values: dict[int, object] = {}
    offset = 0
    while offset < len(payload):
        key, offset = _read_varint(payload, offset)
        field_number, wire_type = key >> 3, key & 7
        if field_number == 0:
            raise InvalidProtobuf("field number zero")

        if wire_type == 0:
            value, offset = _read_varint(payload, offset)
            values[field_number] = value
        elif wire_type == 1:
            end = offset + 8
            if end > len(payload):
                raise InvalidProtobuf("truncated fixed64")
            offset = end
        elif wire_type == 2:
            length, offset = _read_varint(payload, offset)
            end = offset + length
            if end > len(payload):
                raise InvalidProtobuf("truncated length-delimited field")
            if field_number in (1, 2, 4, 7):
                field_value = payload[offset:end]
                if field_number == 1:
                    try:
                        values[field_number] = bytes(field_value).decode("utf-8")
                    except UnicodeDecodeError as error:
                        raise InvalidProtobuf("invalid UTF-8 dag_node_id") from error
                else:
                    values[field_number] = bytes(field_value)
            offset = end
        elif wire_type == 5:
            end = offset + 4
            if end > len(payload):
                raise InvalidProtobuf("truncated fixed32")
            offset = end
        else:
            raise InvalidProtobuf(f"unsupported protobuf wire type {wire_type}")

    return ToolResult(
        dag_node_id=values.get(1, ""),
        nonce=values.get(2, b""),
        outcome=values.get(3, 0),
        actual_post_state_hash=values.get(4, b""),
        denial_reason=values.get(5, 0),
        duration_ns=values.get(6, 0),
        result_payload_hash=values.get(7, b""),
    )


class RingReader:
    """Validated read/write mapping of one SPSC ring file."""

    def __init__(self, path: Union[str, os.PathLike[str]], expected_epoch: int):
        self.path = Path(path)
        self._file = self.path.open("r+b")
        try:
            self._mapping = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_WRITE)
            self._view = memoryview(self._mapping)
            self._validate_header(expected_epoch)
            self._capacity = struct.unpack_from("<Q", self._view, CAPACITY_OFFSET)[0]
            self._view[CONSUMER_PID_OFFSET : CONSUMER_PID_OFFSET + 4] = struct.pack(
                "<I", os.getpid()
            )
            self._mapping.flush()
        except Exception:
            if hasattr(self, "_view"):
                self._view.release()
            if hasattr(self, "_mapping"):
                self._mapping.close()
            self._file.close()
            raise

    def _validate_header(self, expected_epoch: int) -> None:
        if len(self._view) < CONTROL_SEGMENT_SIZE:
            raise InvalidHeader("file is shorter than the 4 KiB control segment")
        if bytes(
            self._view[MAGIC_OFFSET : MAGIC_OFFSET + len(MAGIC)]
        ) != MAGIC:
            raise InvalidHeader("ring magic does not match")

        capacity = struct.unpack_from("<Q", self._view, CAPACITY_OFFSET)[0]
        if capacity == 0 or capacity & (capacity - 1):
            raise InvalidHeader("capacity must be a non-zero power of two")
        if len(self._view) != CONTROL_SEGMENT_SIZE + capacity:
            raise InvalidHeader("file size does not match control segment plus capacity")

        epoch = struct.unpack_from("<Q", self._view, EPOCH_OFFSET)[0]
        if epoch != expected_epoch:
            raise EpochMismatch(f"expected epoch {expected_epoch}, found {epoch}")

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def epoch(self) -> int:
        return struct.unpack_from("<Q", self._view, EPOCH_OFFSET)[0]

    @property
    def producer_pid(self) -> int:
        return struct.unpack_from("<I", self._view, PRODUCER_PID_OFFSET)[0]

    @property
    def consumer_pid(self) -> int:
        return struct.unpack_from("<I", self._view, CONSUMER_PID_OFFSET)[0]

    def _copy_from_ring(self, logical_offset: int, length: int) -> bytes:
        start = logical_offset & (self._capacity - 1)
        first_length = min(length, self._capacity - start)
        data_start = CONTROL_SEGMENT_SIZE + start
        first = self._view[data_start : data_start + first_length]
        if first_length == length:
            return bytes(first)
        second_start = CONTROL_SEGMENT_SIZE
        return bytes(first) + bytes(
            self._view[second_start : second_start + length - first_length]
        )

    def _view_from_ring(self, logical_offset: int, length: int) -> Buffer:
        start = logical_offset & (self._capacity - 1)
        first_length = min(length, self._capacity - start)
        data_start = CONTROL_SEGMENT_SIZE + start
        if first_length == length:
            return self._view[data_start : data_start + length]
        return self._copy_from_ring(logical_offset, length)

    def read_frame(self) -> Optional[Frame]:
        head = struct.unpack_from("<Q", self._view, HEAD_OFFSET)[0]
        tail = struct.unpack_from("<Q", self._view, TAIL_OFFSET)[0]
        available = (head - tail) & 0xFFFFFFFFFFFFFFFF
        if available == 0:
            return None
        if available > self._capacity or available < FRAME_PREFIX_SIZE:
            raise TornFrame("head/tail distance is outside valid ring bounds")

        prefix = self._copy_from_ring(tail, FRAME_PREFIX_SIZE)
        payload_length = struct.unpack_from("<I", prefix, 0)[0]
        frame_size = FRAME_PREFIX_SIZE + payload_length
        if frame_size > MAX_FRAME_SIZE or frame_size > self._capacity:
            raise TornFrame("frame length exceeds the ring limit")
        if frame_size > available:
            raise TornFrame("published data ends before the complete frame")

        type_id = prefix[4]
        frame_type = FRAME_TYPES.get(type_id)
        if frame_type is None:
            raise InvalidFrameType(f"unknown frame type 0x{type_id:02x}")
        payload = self._view_from_ring(tail + FRAME_PREFIX_SIZE, payload_length)
        struct.pack_into("<Q", self._view, TAIL_OFFSET, tail + frame_size)
        self._mapping.flush()
        return Frame(frame_type, type_id, payload)

    def close(self) -> None:
        self._view.release()
        self._mapping.close()
        self._file.close()

    def __enter__(self) -> "RingReader":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
