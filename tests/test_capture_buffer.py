"""Capture buffer, log rendering and log tail."""

from __future__ import annotations

from etools.core.capture_buffer import (
    KIND_RX,
    KIND_STATUS,
    KIND_TX,
    CaptureBuffer,
    render_log,
)
from etools.core.log_tail import tail_log


def test_sequence_numbers_grow_and_after_seq_skips_seen_records():
    buf = CaptureBuffer()
    a = buf.add(KIND_RX, b"one")
    b = buf.add(KIND_TX, b"two")
    c = buf.add(KIND_RX, b"three")
    assert (a, b, c) == (1, 2, 3)
    records, lost = buf.read(after_seq=1)
    assert [r.seq for r in records] == [2, 3]
    assert lost is False


def test_oldest_records_are_evicted_and_reported_as_lost():
    buf = CaptureBuffer(max_records=3)
    for i in range(5):
        buf.add(KIND_RX, bytes([i]))
    records, lost = buf.read(after_seq=0)
    assert [r.seq for r in records] == [3, 4, 5]
    assert lost is True
    assert buf.first_seq == 3


def test_byte_limit_evicts_old_payloads():
    buf = CaptureBuffer(max_records=100, max_bytes=10)
    buf.add(KIND_RX, b"x" * 6)
    buf.add(KIND_RX, b"y" * 6)
    assert [r.data for r in buf.read()[0]] == [b"y" * 6]
    assert buf.totals()["rx_bytes_total"] == 12


def test_limit_returns_oldest_or_newest():
    buf = CaptureBuffer()
    for i in range(10):
        buf.add(KIND_RX, bytes([65 + i]))
    assert [r.seq for r in buf.read(0, 3)[0]] == [1, 2, 3]
    assert [r.seq for r in buf.read(0, 3, tail=True)[0]] == [8, 9, 10]


def test_kind_filter():
    buf = CaptureBuffer()
    buf.add(KIND_RX, b"a")
    buf.add(KIND_TX, b"b")
    buf.add(KIND_STATUS, note="opened")
    assert [r.kind for r in buf.read(kinds=["tx", "status"])[0]] == ["tx", "status"]


def test_find_matches_a_pattern_split_across_chunks():
    buf = CaptureBuffer()
    buf.add(KIND_RX, b"boot ok\nre")
    hit_before = buf.find("ready")
    assert hit_before is None
    last = buf.add(KIND_RX, b"ady>")
    hit = buf.find("ready")
    assert hit is not None and hit.seq == last


def test_find_only_looks_after_the_cursor_and_ignores_tx_by_default():
    buf = CaptureBuffer()
    buf.add(KIND_RX, b"OK")
    mark = buf.last_seq
    buf.add(KIND_TX, b"OK")
    assert buf.find("OK", mark) is None
    assert buf.find("OK", mark, kinds=[KIND_TX]) is not None


def test_find_regex():
    buf = CaptureBuffer()
    buf.add(KIND_RX, b"temp=23.5C")
    assert buf.find(r"temp=\d+\.\d", regex=True) is not None
    assert buf.find(r"hum=\d+", regex=True) is None


def test_clear_keeps_counting_sequence():
    buf = CaptureBuffer()
    buf.add(KIND_RX, b"a")
    buf.clear()
    assert buf.add(KIND_RX, b"b") == 2
    assert buf.read()[0][0].seq == 2


def test_render_log_escapes_control_bytes_and_shows_hex():
    buf = CaptureBuffer()
    buf.add(KIND_RX, b"hi\r\nthere\x00", peer="ch0")
    buf.add(KIND_STATUS, note="port opened")
    records, _ = buf.read()
    text = render_log(records, "text")
    assert "RX [ch0]: hi\nthere\\x00" in text
    assert "STATUS: port opened" in text
    assert "68 69 0D 0A" in render_log(records[:1], "hex")


def test_tail_log_keeps_tracebacks_with_their_entry_and_filters_levels(tmp_path):
    log = tmp_path / "etools.log"
    log.write_text(
        "2026-11-30 08:00:00,100 [INFO] etools.probe: scan\n"
        "2026-11-30 08:00:01,200 [ERROR] etools.pyocd: connect failed\n"
        "Traceback (most recent call last):\n"
        '  File "x.py", line 1\n'
        "RuntimeError: boom\n"
        "2026-11-30 08:00:02,300 [WARNING] etools.serial: slow\n",
        encoding="utf-8",
    )
    errors = tail_log(log, level="ERROR")
    assert len(errors) == 1
    assert "RuntimeError: boom" in errors[0]
    assert len(tail_log(log, level="WARNING")) == 2
    assert tail_log(log, lines=1) == ["2026-11-30 08:00:02,300 [WARNING] etools.serial: slow"]
    assert len(tail_log(log, contains="CONNECT")) == 1
    assert tail_log(tmp_path / "missing.log") == []
