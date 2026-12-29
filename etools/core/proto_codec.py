"""Compile local schemas to isolated descriptors without importing generated code."""

from __future__ import annotations

import struct
import tempfile
import threading
import zlib
from functools import lru_cache
from pathlib import Path

try:
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory, text_format
    from google.protobuf.message import DecodeError, EncodeError
    from grpc_tools import protoc
except (ImportError, OSError) as exc:
    _dependency_error = str(exc)
else:
    _dependency_error = ""

_lock = threading.Lock()
LIMIT = 1024 * 1024


def require_protobuf():
    """Keep the workbench and raw frame tools usable in older environments."""
    if _dependency_error:
        raise ValueError(
            f"Protobuf unavailable ({_dependency_error}). "
            'Run python -m pip install "protobuf>=6.31,<8" "grpcio-tools>=1.71,<2" '
            "in the active environment and restart ETools."
        )


def _stamp(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=8)
def _compile(schema):
    includes = Path(protoc.__file__).parent / "_proto"
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "schema.bin"
        args = [
            "protoc",
            f"-I{schema.parent}",
            f"-I{includes}",
            "--include_imports",
            f"--descriptor_set_out={out}",
            str(schema),
        ]
        if protoc.main(args):
            raise ValueError(f"Cannot compile {schema.name}. Check syntax and imports.")
        files = descriptor_pb2.FileDescriptorSet.FromString(out.read_bytes())
    pool = descriptor_pool.DescriptorPool()
    deps = {}
    for file in files.file:
        pool.Add(file)
        path = schema.parent / file.name
        if path.is_file():
            deps[path] = _stamp(path)
    return pool, deps


def _pool(path):
    require_protobuf()
    schema = Path(path).resolve()
    if schema.suffix != ".proto" or not schema.is_file():
        raise ValueError("Select a .proto file")
    with _lock:
        try:
            pool, deps = _compile(schema)
            if any(not p.is_file() or _stamp(p) != s for p, s in deps.items()):
                _compile.cache_clear()
                pool, _ = _compile(schema)
            return pool
        except (OSError, TypeError, DecodeError) as exc:
            raise ValueError(str(exc)) from exc


def message_class(path, name):
    pool = _pool(path)
    try:
        return message_factory.GetMessageClass(pool.FindMessageTypeByName(name))
    except KeyError as exc:
        raise ValueError(f"Unknown message: {name}") from exc


def message_names(path):
    file = _pool(path).FindFileByName(Path(path).resolve().name)

    def names(items):
        for msg in items:
            if not msg.GetOptions().map_entry:
                yield msg.full_name
                yield from names(msg.nested_types)

    return list(names(file.message_types_by_name.values()))


def decode(cls, data):
    require_protobuf()
    if len(data) > LIMIT:
        raise ValueError("Input exceeds 1 MiB")
    try:
        msg = cls.FromString(data)
        if not msg.IsInitialized():
            raise ValueError("Missing required fields")
        return msg
    except DecodeError as exc:
        raise ValueError(str(exc)) from exc


def protobuf(path, message, payload, *, encode):
    if len(payload) > LIMIT:
        raise ValueError("Input exceeds 1 MiB")
    cls = message_class(path, message)
    if not encode:
        return text_format.MessageToString(decode(cls, payload), as_utf8=True).encode()
    try:
        msg = text_format.Parse(payload.decode(), cls())
        return msg.SerializeToString(deterministic=True)
    except (text_format.ParseError, EncodeError) as exc:
        raise ValueError(str(exc)) from exc


def flatten(message):
    """Keep original protobuf field names and exact numeric values."""
    values = {}

    def walk(obj, prefix, depth):
        if depth > 16:
            raise ValueError("Protobuf nesting exceeds 16")
        for field, value in obj.ListFields():
            key = prefix + field.name
            if field.message_type and field.message_type.GetOptions().map_entry:
                items = value.items()
            elif field.is_repeated:
                items = enumerate(value)
            else:
                items = ((None, value),)
            for idx, v in items:
                if len(values) >= 512:
                    raise ValueError("Too many protobuf fields")
                label = key if idx is None else f"{key}[{idx}]"
                if hasattr(v, "ListFields"):
                    walk(v, label + ".", depth + 1)
                else:
                    values[label] = v.hex(" ") if isinstance(v, bytes) else v

    walk(message, "", 0)
    return values


DETEX_LAYOUT = "A5 5A 01 u16le:len pb[len]:payload"
DETEX_PACKAGE = "detex.light.v1."


def wrap_detex(payload):
    if not 0 < len(payload) <= 512:
        raise ValueError("DeteXLight payload must have 1..512 bytes")
    body = struct.pack("<BH", 1, len(payload)) + payload
    return b"\xa5\x5a" + body + struct.pack("<I", zlib.crc32(body))


def unwrap_detex(frame):
    if len(frame) < 10 or not frame.startswith(b"\xa5\x5a\x01"):
        raise ValueError("Invalid DeteXLight header or revision")
    n = int.from_bytes(frame[3:5], "little")
    if not 1 <= n <= 512 or len(frame) != n + 9:
        raise ValueError("Invalid DeteXLight length")
    if zlib.crc32(frame[2:-4]) != int.from_bytes(frame[-4:], "little"):
        raise ValueError("Invalid DeteXLight CRC32")
    return frame[5:-4]


def detex_event_frame(events, selected):
    """Find the first complete, CRC-valid envelope overlapping the selected serial chunk."""
    if selected.source != "serial" or not selected.data:
        return selected.data
    # Gather at most one maximum frame on either side, ignoring unrelated traffic.
    before = bytearray()
    after = bytearray()
    found = False
    for event in events:
        if event.seq == selected.seq:
            found = True
            continue
        if (event.source, event.peer, event.direction) != (
            "serial",
            selected.peer,
            selected.direction,
        ):
            continue
        if not found:
            before.extend(event.data[-521:])
            del before[:-521]
        else:
            after.extend(event.data[: 521 - len(after)])
            if len(after) >= 521:
                break
    if not found:
        return selected.data
    data = before + selected.data + after
    end = len(before) + len(selected.data)
    pos = 0
    while pos < end:
        start = data.find(b"\xa5\x5a\x01", pos)
        if start < 0 or start >= end:
            break
        pos = start + 1
        length = int.from_bytes(data[start + 3 : start + 5], "little")
        if not 1 <= length <= 512 or start + 9 + length <= len(before):
            continue
        frame = bytes(data[start : start + 9 + length])
        try:
            unwrap_detex(frame)
        except ValueError:
            continue
        return frame
    return selected.data
