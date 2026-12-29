"""Bounded binary layout grammar shared by sample inspection and stream processing."""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass

from etools.core.checksum import ALGORITHMS, checksum_width, compute_checksum
from etools.core.proto_codec import DETEX_LAYOUT, decode, flatten, protobuf
from etools.core.studio_frames import HexStructTemplate

__all__ = ["WireDecoder", "protobuf"]
MAX_BODY = 4096
_NAME = r"[A-Za-z_][A-Za-z_0-9]*"


class Incomplete(ValueError):
    pass


@dataclass(frozen=True)
class Node:
    kind: str
    name: str
    count: str = ""
    children: tuple = ()


def parse(template):
    tokens = iter(re.findall(r"[{}]|[^\s{},]+", template))
    parts = list(tokens)
    if len(parts) > 512:
        raise ValueError("Template too large")
    header = bytearray()
    while parts and re.fullmatch("[a-fA-F0-9]{2}", parts[0]):
        header.append(int(parts.pop(0), 16))
    stream = iter(parts)

    def group(depth, outer):
        if depth > 8:
            raise ValueError("Template nesting exceeds 8")
        fields = []
        names = set()
        sizes = set(outer)
        for token in stream:
            if token == "}":
                if depth == 0:
                    raise ValueError("Unexpected }")
                break
            match = re.fullmatch(rf"(bytes|pb|repeat)\[({_NAME}|[0-9]{{1,4}})\]:({_NAME})", token)
            if match:
                kind, count, name = match.groups()
                if not count.isdigit() and count not in sizes:
                    raise ValueError(f"Expected a preceding unsigned length field: {count}")
            elif re.fullmatch(rf"struct:{_NAME}", token):
                kind, count, name = "struct", "1", token.split(":")[1]
            else:
                f = HexStructTemplate.parse(token).fields[0]
                kind, count, name = f.fmt, "", f.name
                if kind[-1] in "BHI":
                    sizes.add(name)
            if name in names or name in outer:
                raise ValueError(f"Duplicate field name: {name}")
            names.add(name)
            children = ()
            if kind in ("struct", "repeat"):
                if next(stream, None) != "{":
                    raise ValueError("Expected {")
                children = group(depth + 1, sizes)
            fields.append(Node(kind, name, count, children))
        else:
            if depth:
                raise ValueError("Missing }")
        if not fields or len(fields) > 128:
            raise ValueError("Expected 1..128 fields")
        return tuple(fields)

    return bytes(header), group(0, set())


class WireDecoder:
    def __init__(self, template, algorithm="none", skip=0, reverse=False, *, proto=None):
        self.header, self.fields = parse(template)
        self.proto = proto
        self.detex = " ".join(template.split()) == DETEX_LAYOUT
        self.dynamic = any(f.count for f in self.fields)
        self.width = checksum_width(algorithm)
        if self.dynamic and not self.header and self.fields[0].count == "0":
            raise ValueError("Empty frame")
        if not self.dynamic:
            self.layout = HexStructTemplate.parse(template)
            self.size = self.layout.size + self.width
            if self.layout.size > MAX_BODY or skip >= self.layout.size:
                raise ValueError("Invalid layout size or checksum range")
        if algorithm not in ALGORITHMS or not 0 <= skip < MAX_BODY:
            raise ValueError("Invalid checksum range")
        self.algorithm, self.skip, self.reverse = algorithm, skip, reverse
        self.buffer = bytearray()
        self.errors = 0
        self.rows = []

    def _read(self, data):
        if len(data) < len(self.header):
            raise Incomplete("Incomplete header")
        if not data.startswith(self.header):
            raise ValueError(f"Expected header {self.header.hex(' ')}")
        pos = len(self.header)
        rows = []
        budget = 1024

        def read(n):
            nonlocal pos
            if pos + n > MAX_BODY:
                raise ValueError("Frame exceeds 4096 bytes")
            if pos + n > len(data):
                raise Incomplete(f"Expected at least {pos + n} bytes, received {len(data)}")
            pos += n
            return data[pos - n : pos]

        def group(fields, prefix, env):
            nonlocal budget
            for f in fields:
                budget -= 1
                if budget < 0:
                    raise ValueError("Excessive nesting or repeat count")
                key = prefix + f.name
                n = int(f.count) if f.count.isdigit() else env.get(f.count, 1)
                if f.children:
                    if n > 128:
                        raise ValueError("Repeat count exceeds 128")
                    for i in range(n):
                        child = key if f.kind == "struct" else f"{key}[{i}]"
                        group(f.children, child + ".", dict(env))
                    continue
                if len(rows) >= 512:
                    raise ValueError("Too many fields")
                offset = pos
                if f.kind in ("bytes", "pb"):
                    if self.detex and not 1 <= n <= 512:
                        raise ValueError("Invalid DeteXLight length")
                    chunk = read(n)
                    value = chunk.hex(" ")
                else:
                    chunk = read(struct.calcsize(f.kind))
                    value = struct.unpack(f.kind, chunk)[0]
                    if not math.isfinite(value):
                        raise ValueError("Non-finite sample")
                    env[f.name] = value
                rows.append((offset, key, chunk, value, f.kind))

        group(self.fields, "", {})
        return pos, rows

    def _tail(self, body):
        if self.skip >= len(body):
            raise ValueError("Invalid checksum range")
        tail = compute_checksum(body[self.skip :], self.algorithm)
        return tail[::-1] if self.reverse else tail

    def complete(self, data):
        end, _ = self._read(data)
        if len(data) not in (end, end + self.width):
            raise ValueError(f"Expected {end} bytes before checksum")
        return data[:end] + self._tail(data[:end])

    def trailer(self, body):
        end, _ = self._read(body)
        if end != len(body):
            raise ValueError("Unexpected trailing bytes")
        return self._tail(body)

    def _one(self, data):
        end, rows = self._read(data)
        size = end + self.width
        if len(data) < size:
            raise Incomplete(f"Expected {size} bytes, received {len(data)}")
        tail = self._tail(data[:end])
        if data[end:size] != tail:
            raise ValueError(
                f"{self.algorithm} expected {tail.hex(' ')}, received {data[end:size].hex(' ')}"
            )
        values = {}
        display = []
        for offset, key, chunk, value, kind in rows:
            display.append((offset, key, chunk, value))
            if kind == "pb" and self.proto:
                for sub, val in flatten(decode(self.proto, chunk)).items():
                    field = key + "." + sub
                    display.append((offset, field, b"", val))
                    if isinstance(val, (int, float)):
                        values[field] = val
            elif isinstance(value, (int, float)):
                values[key] = value
        self.rows = display
        return size, values

    def inspect(self, data):
        size, values = self._one(data)
        if size != len(data):
            raise ValueError(f"Expected {size} bytes, received {len(data)}")
        return values

    def feed(self, data):
        self.buffer.extend(data)
        pos = 0
        while pos < len(self.buffer):
            if self.header:
                start = pos
                pos = self.buffer.find(self.header, pos)
                if pos < 0:
                    pos = max(start, len(self.buffer) - len(self.header) + 1)
                    break
            try:
                size, values = self._one(bytes(self.buffer[pos : pos + MAX_BODY + self.width]))
            except Incomplete:
                break
            except ValueError:
                self.errors += 1
                pos += 1 if self.header or self.dynamic else self.size
            else:
                pos += size
                yield values
        del self.buffer[:pos]
