"""Bounded, thread-safe capture of link traffic for AI agents and tools.

Every monitor (serial, network, CAN, MQTT, RTT, SWO) appends the bytes it shows
to a :class:`CaptureBuffer`. Readers ask for records after a sequence number, so
an agent can poll without losing data or seeing the same bytes twice.
"""

from __future__ import annotations

import codecs
import re
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

KIND_RX = "rx"
KIND_TX = "tx"
KIND_STATUS = "status"
KINDS = (KIND_RX, KIND_TX, KIND_STATUS)


@dataclass(frozen=True)
class CaptureRecord:
    """One chunk of traffic or one status note."""

    seq: int
    ts: float
    kind: str
    peer: str
    data: bytes
    note: str = ""

    def text(self, encoding: str = "utf-8") -> str:
        """Payload decoded for reading; undecodable bytes become U+FFFD."""
        if self.kind == KIND_STATUS:
            return self.note
        return self.data.decode(encoding, errors="replace")

    def as_dict(self, *, encoding: str = "utf-8", fmt: str = "text") -> dict:
        """JSON-ready view. ``fmt`` is ``text``, ``hex`` or ``both``."""
        out: dict = {
            "seq": self.seq,
            "time": time.strftime("%H:%M:%S", time.localtime(self.ts))
            + f".{int(self.ts * 1000) % 1000:03d}",
            "kind": self.kind,
        }
        if self.peer:
            out["peer"] = self.peer
        if self.kind == KIND_STATUS:
            out["text"] = self.note
            return out
        out["bytes"] = len(self.data)
        if fmt in ("text", "both"):
            out["text"] = self.text(encoding)
        if fmt in ("hex", "both"):
            out["hex"] = self.data.hex(" ").upper()
        return out


class CaptureBuffer:
    """Ring buffer bounded by record count and total payload bytes."""

    def __init__(self, max_records: int = 5000, max_bytes: int = 2 * 1024 * 1024) -> None:
        self._max_records = max(1, int(max_records))
        self._max_bytes = max(1, int(max_bytes))
        self._records: deque[CaptureRecord] = deque()
        self._bytes = 0
        self._seq = 0
        self._lock = threading.Lock()
        self._rx_bytes = 0
        self._tx_bytes = 0

    # -- writing --------------------------------------------------------

    def add(self, kind: str, data: bytes = b"", peer: str = "", note: str = "") -> int:
        """Append a record and return its sequence number."""
        payload = bytes(data or b"")
        with self._lock:
            self._seq += 1
            record = CaptureRecord(self._seq, time.time(), kind, str(peer or ""), payload, note)
            self._records.append(record)
            self._bytes += len(payload)
            if kind == KIND_RX:
                self._rx_bytes += len(payload)
            elif kind == KIND_TX:
                self._tx_bytes += len(payload)
            while self._records and (
                len(self._records) > self._max_records or self._bytes > self._max_bytes
            ):
                dropped = self._records.popleft()
                self._bytes -= len(dropped.data)
            return record.seq

    def clear(self) -> None:
        """Forget stored records. Sequence numbers keep counting up."""
        with self._lock:
            self._records.clear()
            self._bytes = 0

    # -- reading --------------------------------------------------------

    @property
    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def first_seq(self) -> int:
        """Oldest sequence still stored (``last_seq + 1`` when empty)."""
        with self._lock:
            return self._records[0].seq if self._records else self._seq + 1

    def totals(self) -> dict[str, int]:
        with self._lock:
            return {
                "records": len(self._records),
                "stored_bytes": self._bytes,
                "rx_bytes_total": self._rx_bytes,
                "tx_bytes_total": self._tx_bytes,
                "last_seq": self._seq,
            }

    def read(
        self,
        after_seq: int = 0,
        limit: int = 200,
        kinds: Iterable[str] | None = None,
        *,
        tail: bool = False,
    ) -> tuple[list[CaptureRecord], bool]:
        """Records with ``seq > after_seq``.

        Returns ``(records, lost)``; ``lost`` is true when records between
        ``after_seq`` and the oldest stored one were already evicted.
        With ``tail`` the newest ``limit`` records are returned instead of
        the oldest ones.
        """
        want = set(kinds) if kinds else None
        limit = max(1, int(limit))
        with self._lock:
            lost = bool(self._records) and after_seq + 1 < self._records[0].seq
            picked = [
                r for r in self._records if r.seq > after_seq and (want is None or r.kind in want)
            ]
        if len(picked) > limit:
            picked = picked[-limit:] if tail else picked[:limit]
        return picked, lost

    def find(
        self,
        pattern: str,
        after_seq: int = 0,
        *,
        regex: bool = False,
        kinds: Iterable[str] | None = (KIND_RX,),
        encoding: str = "utf-8",
    ) -> CaptureRecord | None:
        """First record after ``after_seq`` whose stream contains ``pattern``.

        Matching runs over the concatenated payload of the selected kinds, so a
        pattern split across two reads is still found. The record that
        completed the match is returned.
        """
        want = set(kinds) if kinds else None
        with self._lock:
            records = [
                r for r in self._records if r.seq > after_seq and (want is None or r.kind in want)
            ]
        if not records:
            return None
        compiled = re.compile(pattern) if regex else None
        decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        stream = ""
        for record in records:
            stream += decoder.decode(record.data)
            if compiled is not None:
                if compiled.search(stream):
                    return record
            elif pattern in stream:
                return record
        return None


def _readable(text: str) -> str:
    """Make payload text safe to show: CR/LF folded, other controls escaped."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(
        ch if ch in "\n\t" or (ch >= " " and ch != "\x7f") else f"\\x{ord(ch):02x}" for ch in text
    )


def render_log(records: Iterable[CaptureRecord], fmt: str = "text", encoding: str = "utf-8") -> str:
    """One line (or block) per record, for reading by a person or an agent.

    ``fmt`` is ``text``, ``hex`` or ``both``.
    """
    lines: list[str] = []
    for record in records:
        stamp = time.strftime("%H:%M:%S", time.localtime(record.ts))
        stamp += f".{int(record.ts * 1000) % 1000:03d}"
        head = f"{stamp} {record.kind.upper()}"
        if record.peer:
            head += f" [{record.peer}]"
        if record.kind == KIND_STATUS:
            lines.append(f"{head}: {record.note}")
            continue
        parts: list[str] = []
        if fmt in ("text", "both"):
            parts.append(_readable(record.text(encoding)).rstrip("\n"))
        if fmt in ("hex", "both"):
            parts.append(record.data.hex(" ").upper())
        lines.append(f"{head}: " + "  |  ".join(parts))
    return "\n".join(lines)
