"""Session-scoped request accounting for DeteXLight UART envelopes."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field, fields, replace

from etools.core.proto_codec import DETEX_PACKAGE, decode, flatten, message_class, unwrap_detex


@dataclass
class Exchange:
    port: str
    seq: int
    start: int
    tx: int
    state: str = "pending"
    latency: float | None = None
    rx: int | None = None
    error: int = 0


@dataclass
class Totals:
    sent: int = 0
    received: int = 0
    matched: int = 0
    timeout: int = 0
    crc: int = 0
    malformed: int = 0
    unmatched: int = 0
    failed: int = 0
    reordered: int = 0
    times: deque = field(default_factory=lambda: deque(maxlen=4096))

    @property
    def loss(self):
        return 100 * self.timeout / max(1, self.timeout + self.matched)

    @property
    def p95(self):
        return sorted(self.times)[math.ceil(len(self.times) * 0.95) - 1] if self.times else 0


class Transactions:
    def __init__(self, timeout_ms=500):
        self.timeout_ms = timeout_ms
        self.schema = ""
        self.types = {}
        self.reset()

    def reset(self):
        self.pending = {}
        self.early = {}
        self.streams = {}
        self.sessions = {}
        self._baselines = {}
        self.stats = {}
        self.rows = deque(maxlen=2000)
        self.version = 0

    def configure(self, path):
        classes = {
            k: message_class(path, DETEX_PACKAGE + name)
            for k, name in (("TX", "Request"), ("RX", "DeviceMessage"))
        }
        if classes != self.types:
            self.reset()
        self.schema = path
        self.types = classes

    def disconnect(self, port):
        self.sessions.pop(port, None)
        for key in list(self.streams):
            if key[0] == port:
                del self.streams[key]
        for key in list(self.pending):
            if key[0] == port:
                self.expire(key)
        for key in list(self.early):
            if key[0] == port:
                self.stats[port].unmatched += 1
                del self.early[key]
        if port in self.stats:
            self._baselines[port] = replace(self.stats[port], times=deque())

    def session_totals(self, port):
        """Keep the UI's cumulative counters while isolating live bench verdicts."""
        current = self.stats[port]
        previous = self._baselines.get(port)
        if previous is None:
            return current
        delta = Totals(
            **{
                f.name: getattr(current, f.name) - getattr(previous, f.name)
                for f in fields(Totals)
                if f.name != "times"
            }
        )
        samples = delta.matched - delta.reordered
        if samples:
            delta.times.extend(list(current.times)[-samples:])
        return delta

    def expire(self, key):
        row = self.pending.pop(key)
        self.stats[row.port].timeout += 1
        row.state = "timeout"
        self.version += 1

    def advance(self, now, *, finish=False):
        for key, row in list(self.pending.items()):
            if finish or now - row.start > self.timeout_ms * 1000:
                self.expire(key)
        for key, (stamp, _, _) in list(self.early.items()):
            if finish or now - stamp > 50000:
                del self.early[key]
                self.stats[key[0]].unmatched += 1
                self.version += 1

    def pair(self, event, seq, error=0):
        if not seq:
            # Firmware reserves zero for frame-level rejections, never match it.
            stats = self.stats[event.peer]
            if event.direction == "RX":
                stats.unmatched += 1
                stats.failed += int(bool(error))
            else:
                stats.malformed += 1
            return
        port = event.peer
        key = port, seq
        stats = self.stats[port]
        stamp = event.elapsed_us
        self.version += 1
        if event.direction == "TX":
            if key in self.pending:
                self.expire(key)
            if len(self.pending) >= 4096:
                self.expire(next(iter(self.pending)))
            row = Exchange(port, seq, stamp, event.seq)
            self.rows.append(row)
            stats.sent += 1
            if key in self.early:
                _, row.rx, error = self.early.pop(key)
                stats.reordered += 1
                row.state = "reordered"
            else:
                self.pending[key] = row
                return
        else:
            row = self.pending.pop(key, None)
            if row is None:
                if key in self.early or len(self.early) >= 256:
                    stats.unmatched += 1
                else:
                    self.early[key] = (stamp, event.seq, error)
                return
            row.rx = event.seq
            row.latency = (stamp - row.start) / 1000
            row.state = "matched"
            stats.times.append(row.latency)
        stats.matched += 1
        row.error = error
        if error:
            row.state = "failed"
            stats.failed += 1

    def feed(self, event):
        if not self.types or event.source != "serial" or event.direction not in self.types:
            return []
        self.advance(event.elapsed_us)
        session = event.slot, event.session
        if event.peer in self.sessions and self.sessions[event.peer] != session:
            self.disconnect(event.peer)
        key = event.peer, event.direction
        if key not in self.streams and len(self.streams) >= 64:
            return []
        self.sessions[event.peer] = session
        buf = self.streams.setdefault(key, bytearray())
        buf.extend(event.data)
        frames = []
        pos = 0
        while True:
            start = buf.find(b"\xa5\x5a\x01", pos)
            if start < 0:
                pos = max(pos, len(buf) - 2)
                break
            pos = start
            if len(buf) < start + 5:
                break
            n = int.from_bytes(buf[start + 3 : start + 5], "little")
            stats = self.stats.setdefault(event.peer, Totals())
            self.version += 1
            if not 0 < n <= 512:
                stats.malformed += 1
                pos += 1
                continue
            end = start + 9 + n
            if len(buf) < end:
                break
            try:
                if event.direction == "RX":
                    stats.received += 1
                data = unwrap_detex(bytes(buf[start:end]))
            except ValueError:
                if event.direction == "RX":
                    stats.crc += 1
                else:
                    stats.malformed += 1
                pos += 1
                continue
            pos = end
            try:
                msg = decode(self.types[event.direction], data)
                if event.direction == "TX":
                    self.pair(event, msg.seq)
                else:
                    if msg.HasField("response"):
                        self.pair(event, msg.response.seq, msg.response.error)
                    values = flatten(msg)
                    frames.append(
                        {
                            f"{event.peer}.payload.{k}": float(v)
                            for k, v in values.items()
                            if isinstance(v, (int, float)) and math.isfinite(v)
                        }
                    )
            except (ValueError, AttributeError):
                stats.malformed += 1
        del buf[:pos]
        return frames
