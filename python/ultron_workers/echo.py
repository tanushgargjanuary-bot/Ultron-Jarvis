"""Minimal echo worker for the Task 007 ring-to-ring spine."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone

from ultron_workers.ring import (
    RingReader,
)
from ultron_workers.base import RingWriter

HEAD_OFFSET = 0
TAIL_OFFSET = 8
CAPACITY_OFFSET = 16
PRODUCER_PID_OFFSET = 24
EPOCH_OFFSET = 32
TOOL_CALL = 0x02
TOOL_RESULT = 0x03
SHUTDOWN = 0x07
CONTROL = 0x01
U64_MASK = (1 << 64) - 1


def _log(message: str, **fields: object) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        "lvl": "INFO",
        "target": "ultron_workers.echo",
        "msg": message,
        **fields,
    }
    print(json.dumps(record, separators=(",", ":")), file=sys.stderr, flush=True)


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    for _ in range(10):
        if offset >= len(data):
            raise ValueError("truncated protobuf varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
    raise ValueError("protobuf varint exceeds 64 bits")


def _fields(data: bytes) -> dict[int, list[bytes | int]]:
    fields: dict[int, list[bytes | int]] = {}
    offset = 0
    while offset < len(data):
        key, offset = _read_varint(data, offset)
        number, wire_type = key >> 3, key & 7
        if number == 0:
            raise ValueError("protobuf field number zero")
        if wire_type == 0:
            value, offset = _read_varint(data, offset)
        elif wire_type == 2:
            length, offset = _read_varint(data, offset)
            end = offset + length
            if end > len(data):
                raise ValueError("truncated protobuf field")
            value = data[offset:end]
            offset = end
        elif wire_type in (1, 5):
            width = 8 if wire_type == 1 else 4
            end = offset + width
            if end > len(data):
                raise ValueError("truncated protobuf fixed-width field")
            value = data[offset:end]
            offset = end
        else:
            raise ValueError(f"unsupported protobuf wire type {wire_type}")
        fields.setdefault(number, []).append(value)
    return fields


def _one(fields: dict[int, list[bytes | int]], number: int) -> bytes | int:
    values = fields.get(number)
    if not values:
        raise ValueError(f"required protobuf field {number} is absent")
    return values[-1]


def _bytes_field(number: int, value: bytes) -> bytes:
    key = (number << 3) | 2
    return _varint(key) + _varint(len(value)) + value


def _varint(value: int) -> bytes:
    encoded = bytearray()
    while value > 0x7F:
        encoded.append((value & 0x7F) | 0x80)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def _echo_result(call_bytes: bytes) -> bytes:
    call = _fields(call_bytes)
    intent_bytes = _one(call, 1)
    proof_bytes = _one(call, 2)
    nonce = _one(call, 4)
    intent = _fields(intent_bytes)
    proof = _fields(proof_bytes)
    tool_name = _one(intent, 1).decode("utf-8")
    resource_uri = _one(intent, 2).decode("utf-8")
    dag_node_id = _one(intent, 6).decode("utf-8")
    text = _one(intent, 5).decode("utf-8")
    if tool_name != "echo.say" or resource_uri != "internal://echo":
        raise ValueError("worker received a tool outside the echo-only scope")
    if len(nonce) != 16:
        raise ValueError("tool call nonce must be 16 bytes")
    if (
        len(_one(proof, 1)) != 32
        or len(_one(proof, 2)) != 64
        or len(_one(proof, 3)) != 32
    ):
        raise ValueError("tool call has malformed Ed25519 proof fields")

    started_ns = time.monotonic_ns()
    output_hash = hashlib.sha256(text.encode("utf-8")).digest()
    duration_ns = time.monotonic_ns() - started_ns
    return b"".join(
        (
            _bytes_field(1, dag_node_id.encode("utf-8")),
            _bytes_field(2, nonce),
            _varint((3 << 3) | 0),
            _varint(1),
            _bytes_field(4, output_hash),
            _varint((6 << 3) | 0),
            _varint(duration_ns),
            _bytes_field(7, output_hash),
        )
    )


def run() -> None:
    down_path = os.environ["ULTRON_RING_DOWN"]
    up_path = os.environ["ULTRON_RING_UP"]
    epoch = int(os.environ["ULTRON_RING_EPOCH"])
    with RingReader(down_path, epoch) as down:
        up = RingWriter(up_path, epoch)
        try:
            up.write_frame(CONTROL, b"\x08\x01\x20\x01")
            _log("worker ready", worker="echo", epoch=epoch)
            while True:
                frame = down.read_frame()
                if frame is None:
                    time.sleep(0.0001)
                    continue
                payload = bytes(frame.payload)
                if isinstance(frame.payload, memoryview):
                    frame.payload.release()
                if frame.type_id == SHUTDOWN:
                    return
                if frame.type_id != TOOL_CALL:
                    raise ValueError(f"unexpected frame type {frame.frame_type}")
                result = _echo_result(payload)
                up.write_frame(TOOL_RESULT, result)
                _log("tool call completed", worker="echo")
        finally:
            up.close()


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        print(f"ultron echo worker failed: {error}", file=sys.stderr, flush=True)
        raise
