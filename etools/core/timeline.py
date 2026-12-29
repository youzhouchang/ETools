"""Bounded workbench event stream, ordered by host observation, independent of wall-clock jumps."""

from __future__ import annotations

import csv
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TextIO


@dataclass(frozen=True, slots=True)
class Event:
    seq: int
    elapsed_us: int
    utc: str
    source: str
    direction: str
    peer: str
    data: bytes
    label: str = ""

    def preview(self, hex_mode: bool) -> str:
        chunk = self.data[:160]
        body = chunk.hex(" ").upper() if hex_mode else chunk.decode("utf-8", "replace")
        return body.replace("\r", "␍").replace("\n", "␊") + ("…" if len(self.data) > 160 else "")


class Timeline:
    """Owned by the GUI thread. Keep complete frames and count evictions explicitly."""

    def __init__(self, limit: int = 10000, byte_limit: int = 8 * 1024 * 1024):
        self.limit = limit
        self.byte_limit = byte_limit
        self._serial_tail = {}
        self.trigger = None
        self.observer = None
        self.seq = 0
        self.events: deque[Event] = deque()
        self.clear()

    @property
    def trigger(self):
        return self._trigger

    @trigger.setter
    def trigger(self, value):
        self.reset_stream()
        self._trigger = value

    def reset_stream(self):
        self._serial_tail.clear()

    def _matches(self, source, direction, peer, data, pattern):
        if source != "serial" or len(pattern) < 2:
            return pattern in data
        key = direction, peer
        if key not in self._serial_tail and len(self._serial_tail) >= 64:
            self._serial_tail.pop(next(iter(self._serial_tail)))
        tail = self._serial_tail.get(key, b"")
        n = len(pattern) - 1
        self._serial_tail[key] = (tail + data[-n:])[-n:]
        return pattern in data or pattern in tail + data[:n]

    def clear(self) -> None:
        self.reset_stream()
        self.events.clear()
        self.size = self.dropped = 0
        self.origin = time.monotonic_ns()

    def add(self, source: str, direction: str, peer: str, data: bytes, label: str = "") -> None:
        elapsed = (time.monotonic_ns() - self.origin) // 1000
        self.seq += 1
        if len(data) > self.byte_limit:
            self.dropped += 1
            if source == "serial":
                self._serial_tail.pop((direction, peer), None)
            return
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        if self.trigger and source != "mark":
            src, way, pattern, name = self.trigger
            if (
                (not src or src == source)
                and (not way or way == direction)
                and self._matches(source, direction, peer, data, pattern)
            ):
                label = name
        event = Event(self.seq, elapsed, stamp, source, direction, peer, bytes(data), label)
        self.append(event)
        if self.observer:
            self.observer(event)

    def append(self, event: Event):
        self.events.append(event)
        self.seq = event.seq
        self.size += len(event.data)
        while len(self.events) > self.limit or self.size > self.byte_limit:
            self.size -= len(self.events.popleft().data)
            self.dropped += 1


def export_csv(file: TextIO, events) -> None:
    writer = csv.writer(file)
    writer.writerow(
        ("seq", "elapsed_us", "utc", "source", "direction", "peer", "bytes", "hex", "label")
    )
    for e in events:
        peer = e.peer
        if peer.lstrip().startswith(("=", "+", "-", "@")):
            peer = "'" + peer
        writer.writerow(
            (
                e.seq,
                e.elapsed_us,
                e.utc,
                e.source,
                e.direction,
                peer,
                len(e.data),
                e.data.hex(" ").upper(),
                ("'" if e.label.lstrip().startswith(("=", "+", "-", "@")) else "") + e.label,
            )
        )
