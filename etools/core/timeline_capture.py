"""Stream a versioned capture independently of the live history ring."""

from __future__ import annotations

import json
import os
import time
from collections import OrderedDict
from dataclasses import asdict, replace
from queue import Empty, Full, Queue
from threading import Event as Flag
from threading import Lock, Thread

from etools.core.timeline import Event

LEGACY_MAGIC = b'{"etools_capture":1}\n'
MAGIC = b'{"etools_capture":2}\n'
MAX_LINE = 18 * 1024 * 1024


class Recorder:
    def __init__(self, path, *, exclusive=False):
        self.queue = Queue(4096)
        self.done = Flag()
        self.error = ""
        self.start = time.monotonic_ns()
        self.count = 0
        self.written = self.enqueued = 0
        file = open(path, "xb" if exclusive else "wb")
        self.thread = Thread(target=self._write, args=(file,), daemon=True)
        self.thread.start()

    def push(self, event, *, origin_ns=None):
        if self.done.is_set():
            return
        try:
            if self.enqueued - self.written + len(event.data) > 16 * 1024 * 1024:
                raise Full
            # Preserve exact inter-event deltas, even across timeline resets.
            if origin_ns is None:
                elapsed = (time.monotonic_ns() - self.start) // 1000
            else:
                elapsed = max(0, event.elapsed_us + (origin_ns - self.start) // 1000)
            self.queue.put_nowait(replace(event, elapsed_us=elapsed))
            self.enqueued += len(event.data)
        except Full:
            self.error = "Recording stopped: disk queue full"
            self.done.set()

    def _write(self, file):
        try:
            with file:
                file.write(MAGIC)
                while not self.done.is_set() or not self.queue.empty():
                    try:
                        event = self.queue.get(timeout=0.05)
                    except Empty:
                        file.flush()
                        continue
                    row = asdict(event)
                    row["data"] = event.data.hex()
                    line = json.dumps(row, ensure_ascii=False).encode() + b"\n"
                    if len(line) > MAX_LINE:
                        raise ValueError("Capture entry too large")
                    file.write(line)
                    self.written += len(event.data)
                    self.count += 1
        except (OSError, ValueError) as exc:
            self.error = str(exc)
            self.done.set()

    def request_stop(self):
        self.done.set()

    def close(self):
        """Synchronous completion for non-GUI consumers only."""
        self.request_stop()
        self.thread.join()


class CaptureIndex:
    """Keep bounded, validated seek points for incremental MCP replay."""

    def __init__(self):
        self.points = OrderedDict()
        self.lock = Lock()

    def lookup(self, key, after):
        with self.lock:
            return max(
                (
                    point
                    for (identity, seq), point in self.points.items()
                    if identity == key and seq <= after
                ),
                default=(0, 0, len(MAGIC), 2),
            )

    def remember(self, key, point):
        with self.lock:
            self.points[key, point[0]] = point
            if len(self.points) > 1024:
                self.points.popitem(last=False)


def file_key(stat):
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def read_capture(path, *, index=None, after=0):
    with open(path, "rb") as file:
        if file.readline(128) not in (LEGACY_MAGIC, MAGIC):
            raise ValueError("Invalid ETools capture")
        seq, elapsed, start = 0, 0, 2
        if index is not None:
            key = (str(path), file_key(os.fstat(file.fileno())))
            seq, elapsed, offset, start = index.lookup(key, after)
            file.seek(offset)
        for n, line in enumerate(iter(lambda: file.readline(MAX_LINE + 1), b""), start):
            try:
                if len(line) > MAX_LINE:
                    raise ValueError
                row = json.loads(line)
                row["data"] = bytes.fromhex(row["data"])
                e = Event(**row)
                if (
                    type(e.seq) is not int
                    or type(e.elapsed_us) is not int
                    or not seq < e.seq < 2**63
                    or not elapsed <= e.elapsed_us < 2**63
                    or e.source not in ("serial", "can", "rtt", "ethernet", "mark")
                    or e.direction not in ("RX", "TX", "-")
                    or not all(
                        isinstance(s, str) and len(s.encode()) <= 4096
                        for s in (e.utc, e.peer, e.label)
                    )
                    or e.slot not in ("", "serial", *(f"serial{i}" for i in range(2, 9)))
                    or not isinstance(e.group, str)
                    or len(e.group) > 32
                    or (e.group and not e.group.isprintable())
                    or type(e.session) is not int
                    or not 0 <= e.session < 2**63
                    or len(e.data) > 8 * 1024 * 1024
                ):
                    raise ValueError
            except (ValueError, TypeError, KeyError, RecursionError) as exc:
                raise ValueError(f"Invalid capture line {n}") from exc
            seq, elapsed = e.seq, e.elapsed_us
            if index is not None and (seq > after or n % 512 == 0):
                index.remember(key, (seq, elapsed, file.tell(), n + 1))
            if seq > after:
                yield e
