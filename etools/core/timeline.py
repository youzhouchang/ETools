"""Bounded workbench event stream, ordered by host observation, independent of wall-clock jumps."""

from __future__ import annotations

import csv
import time
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Lock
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
    slot: str = ""
    group: str = ""
    session: int = 0

    @property
    def stream(self):
        return self.source, self.peer, self.slot, self.session, self.direction

    def preview(self, hex_mode: bool) -> str:
        chunk = self.data[:160]
        body = chunk.hex(" ").upper() if hex_mode else chunk.decode("utf-8", "replace")
        return body.replace("\r", "␍").replace("\n", "␊") + ("…" if len(self.data) > 160 else "")


class FrameIndex:
    """One confirmed end offset per chunk, shared by plot, inspector and MCP."""

    def __init__(self, limit):
        self._limit = limit
        self._lock = Lock()
        self._points = OrderedDict()

    def remember(self, seq, signature, end):
        with self._lock:
            self._points[seq] = (signature, end)
            if len(self._points) > self._limit:
                self._points.popitem(last=False)

    def offset(self, seq, signature):
        with self._lock:
            entry = self._points.get(seq)
            return entry[1] if entry and entry[0] == signature else 0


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
        self.frame_index = FrameIndex(self.limit)
        self.group_counts: Counter[str] = Counter()
        self.size = self.dropped = 0
        self.origin = time.monotonic_ns()

    def add(
        self,
        source: str,
        direction: str,
        peer: str,
        data: bytes,
        label: str = "",
        *,
        slot: str = "",
        group: str = "",
        session: int = 0,
    ) -> None:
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
        event = Event(
            self.seq,
            elapsed,
            stamp,
            source,
            direction,
            peer,
            bytes(data),
            label,
            slot,
            group,
            session,
        )
        self.append(event)
        if self.observer:
            self.observer(event)

    def append(self, event: Event):
        self.events.append(event)
        self.seq = event.seq
        if event.group:
            self.group_counts[event.group] += 1
        self.size += len(event.data)
        while len(self.events) > self.limit or self.size > self.byte_limit:
            expired = self.events.popleft()
            self.size -= len(expired.data)
            if expired.group:
                self.group_counts[expired.group] -= 1
                if not self.group_counts[expired.group]:
                    del self.group_counts[expired.group]
            self.dropped += 1


def export_csv(file: TextIO, events) -> None:
    writer = csv.writer(file)
    writer.writerow(
        (
            "seq",
            "elapsed_us",
            "utc",
            "source",
            "direction",
            "peer",
            "bytes",
            "hex",
            "label",
            "slot",
            "group",
            "session",
        )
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
                e.slot,
                ("'" + e.group if e.group.lstrip().startswith(("=", "+", "-", "@")) else e.group),
                e.session,
            )
        )
