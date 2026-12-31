"""Bounded binary layout grammar shared by sample inspection and stream processing."""

from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass

from etools.core.checksum import ALGORITHMS, checksum_width, compute_checksum
from etools.core.proto_codec import DETEX_LAYOUT, decode, field_ranges, flatten, protobuf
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
        self.signature = (template, algorithm, skip, reverse, proto)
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

    def _one(self, data, *, inspect=False):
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
                msg = decode(self.proto, chunk)
                fields = flatten(msg)
                ranges = field_ranges(msg, chunk) if inspect else {}
                for sub, val in fields.items():
                    field = key + "." + sub
                    if sub in ranges:
                        start, stop = ranges[sub]
                        display.append((offset + start, field, chunk[start:stop], val))
                    else:
                        display.append((None, field, b"", val))
                    if isinstance(val, (int, float)):
                        values[field] = val
            elif isinstance(value, (int, float)):
                values[key] = value
        self.rows = display
        return size, values

    def inspect(self, data):
        size, values = self._one(data, inspect=True)
        if size != len(data):
            raise ValueError(f"Expected {size} bytes, received {len(data)}")
        return values

    def feed(self, data):
        for values, _, _ in self.frames(data):
            yield values

    def frames(self, data):
        """Yield fields, end offset in this chunk and wire size, including split frames."""
        carry = len(self.buffer)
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
                yield values, pos - carry, size
        del self.buffer[:pos]


def frame_bytes(events, ref):
    """Recover a sample's exact frame from the retained timeline without copying the ring."""
    seq, end, size = ref
    parts = []
    target = None
    for event in reversed(events):
        if target is None:
            if event.seq != seq:
                continue
            target = event
        elif event.stream != target.stream:
            continue
        else:
            end = len(event.data)
        chunk = event.data[max(0, end - size) : end]
        parts.append(chunk)
        size -= len(chunk)
        if not size:
            return target, b"".join(reversed(parts))
    return None, b""


def scan_frames(events, selected, decoder, index=None):
    """Yield between small batches for GUI callers, then yield (data, ref)."""
    if decoder.header or not decoder.dynamic:
        yield _bounded_frame(events, selected, decoder)
        return
    # An arbitrary suffix of a headerless length-prefixed stream is ambiguous.
    # Restart at a known boundary in this stream, or its first retained byte.
    stream = [e for e in events if e.stream == selected.stream]
    start = offset = 0
    if index is not None:
        for i in range(len(stream) - 1, -1, -1):
            event = stream[i]
            if event.seq < selected.seq:
                offset = index.offset(event.seq, decoder.signature)
                if offset:
                    start = i
                    break
    after = 0
    for event in stream[start:]:
        if event.seq > selected.seq:
            after += len(event.data)
        for pos in range(offset, len(event.data), 256):
            last = 0
            for _, end, size in decoder.frames(event.data[pos : pos + 256]):
                last = pos + end
                if event.seq < selected.seq:
                    continue
                if event.seq > selected.seq and after - len(event.data) + last >= size:
                    yield selected.data, None
                    return
                ref = (event.seq, last, size)
                yield frame_bytes(stream, ref)[1], ref
                return
            if index is not None and last:
                index.remember(event.seq, decoder.signature, last)
            if (
                event.seq > selected.seq
                and after - len(event.data) + pos >= MAX_BODY + decoder.width
            ):
                yield selected.data, None
                return
            yield None
        offset = 0
    yield selected.data, None


def frame_for_event(events, selected, decoder, index=None):
    return next(r for r in scan_frames(events, selected, decoder, index) if r is not None)


def _bounded_frame(events, selected, decoder):
    """Locate the first valid frame overlapping a selected serial chunk."""
    width = MAX_BODY + decoder.width
    before, after = bytearray(), bytearray()
    preceding = 0
    following = []
    for e in events:
        if e.stream != selected.stream:
            continue
        if e.seq < selected.seq:
            preceding += len(e.data)
            before.extend(e.data[-width:])
            del before[:-width]
        elif e.seq > selected.seq:
            following.append(e)
            after.extend(e.data[: width - len(after)])
            if len(after) >= width:
                break
    if not decoder.header:
        del before[: len(before) - (preceding % decoder.size)]
    # Limit synchronous inspection on the GUI thread, even for a very large packet.
    sample = selected.data[:65536]
    data = bytes(before) + sample + (bytes(after) if len(sample) == len(selected.data) else b"")
    for _, end, size in decoder.frames(data):
        if end > len(before) and end - size < len(before) + len(sample):
            offset = end - len(before)
            for chunk in (selected, *following):
                if offset <= len(chunk.data):
                    return data[end - size : end], (chunk.seq, offset, size)
                offset -= len(chunk.data)
    return selected.data, None
