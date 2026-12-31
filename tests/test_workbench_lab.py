import os
from types import SimpleNamespace

import pytest

from etools.core.protocol_lab import WireDecoder, protobuf
from etools.core.timeline import Timeline
from etools.core.timeline_capture import Recorder, read_capture

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_layout_stream_crc_and_resync():
    decoder = WireDecoder("AA 55 u16le:rpm i16be:t", "sum8", 2)
    body = bytes.fromhex("AA 55 E8 03 FF FF")
    assert decoder.trailer(body) == b"\xe9"
    frame = body + b"\xe9"
    assert list(decoder.feed(b"junk" + body + b"\x00" + frame[:1])) == []
    assert list(decoder.feed(frame[1:] + frame)) == [{"rpm": 1000, "t": -1}] * 2
    assert decoder.errors == 1
    with pytest.raises(ValueError):
        decoder.inspect(body + b"\x00")
    with pytest.raises(ValueError):
        WireDecoder("u8:x u8:x")
    with pytest.raises(ValueError):
        WireDecoder("u8:x", "sum8", 1)


def test_modbus():
    body = bytes.fromhex("01 03 00 00 00 01")
    layout = "u8:id u8:fn u16be:addr u16be:count"
    assert WireDecoder(layout, "crc16_modbus").trailer(body).hex() == "840a"
    assert WireDecoder(layout, "crc16_modbus", 0, True).trailer(body).hex() == "0a84"


def test_proto_roundtrip(tmp_path):
    schema = tmp_path / "demo.proto"
    schema.write_text('syntax="proto3"; package lab; message Reading {int32 rpm=1; string id=2;}')
    data = protobuf(schema, "lab.Reading", b'rpm:150 id:"A"', encode=True)
    assert data.hex() == "089601120141"
    assert protobuf(schema, "lab.Reading", data, encode=False) == b'rpm: 150\nid: "A"\n'
    with pytest.raises(ValueError):
        protobuf(schema, "lab.Bad", data, encode=False)
    with pytest.raises(ValueError):
        protobuf(schema, "lab.Reading", b"\x80", encode=False)


def test_record_marks_order_and_eviction(tmp_path):
    t = Timeline(limit=1)
    path = tmp_path / "demo.etlog"
    writer = Recorder(path)
    t.observer = writer.push
    t.trigger = ("serial", "RX", b"\xff", "fault")
    t.add("serial", "TX", "port", b"\xff")
    t.add("serial", "RX", "port", b"\xff")
    t.clear()
    t.add("mark", "-", "", b"", "ready")
    writer.close()
    assert not writer.error
    rows = list(read_capture(path))
    assert [e.label for e in rows] == ["", "fault", "ready"]
    assert rows[1].data == b"\xff"
    assert len(t.events) == 1
    with path.open("ab") as f:
        f.write(b"{}\n")
    with pytest.raises(ValueError, match="line 5"):
        list(read_capture(path))


@pytest.fixture
def window(monkeypatch, tmp_path):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    from etools import config
    from etools.ui.main_window import MainWindow
    from etools.ui.tools import serial_page

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(config, "_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(config.get_config(), "extra", {})
    monkeypatch.setattr(MainWindow, "_schedule_startup_update_check", lambda *_: None)
    monkeypatch.setattr(MainWindow, "_start_scan", lambda *_, **kw: None)
    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: [])
    w = MainWindow()
    w._show_activity(2)
    yield w
    w.close()
    w.deleteLater()
    app.sendPostedEvents(w, QEvent.Type.DeferredDelete)
    app.processEvents()


def test_combined_replay_and_lab(window, tmp_path):
    from etools.core.dbc import parse_dbc

    w = window
    d = w._activity_dialog
    w.can_page._dbc = parse_dbc('BO_ 291 Power: 2 ECU\n SG_ V : 0|16@1+ (0.1,0) [0|100] "V" N')
    path = tmp_path / "test.etlog"
    w.activity.start_recording(path)
    t = w.activity.timeline
    t.add("serial", "RX", "COM2", bytes.fromhex("AA 55 E8"))
    w.can_page._on_rx(SimpleNamespace(arbitration_id=291, data=b"\x64\x00"))
    t.add("serial", "RX", "COM2", bytes.fromhex("03 19 00"))
    t.add("ethernet", "TX", "host", b"reply")
    t.add("rtt", "RX", "0", b"debug")
    writer = w.activity.stop_recording()
    writer.thread.join(2)
    w.activity._check_disk()
    assert not writer.thread.is_alive()
    assert d.lab.trace.series["COM2.rpm"][-1][1] == 1000
    assert d.lab.trace.series["123.Power.V V"][-1][1] == 10
    t.clear()
    d.capture.open_file(path)
    d.capture.position = 1e9
    if d.capture.stream:
        d.capture.tick()
    assert len(d.history().events) == 5
    assert not t.events
    assert d.lab.trace.series["COM2.temp"][-1][1] == 25
    d.capture.leave()
    assert d.history() is t
    d.lab.example(2)
    assert d.lab.table.rowCount() == 4
    d.lab.sample.setText("01 03 00 00 00 01")
    d.lab.append()
    assert d.lab.sample.text().endswith("84 0A")


def test_project_round_trip(window, monkeypatch, tmp_path):
    from etools.config import get_config
    from etools.core import project_profiles as store
    from etools.ui.widgets.project_dialog import ProjectDialog

    w = window
    d = w._activity_dialog

    def exercise(dialog):
        w.shell.set_current_tool("serial")
        w.serial_page.work_tabs.setCurrentIndex(1)
        w.serial_page._bound = "usb-id"
        w.activity.timeline.trigger = ("serial", "RX", b"hello", "boot")
        get_config().extra["bound_probe_uid"] = "probe-id"
        d.lab.example(2)
        d.lab.rebuild()
        d.proto.message.setText("lab.Reading")
        path = tmp_path / "profile.json"
        store.export_profile(path, dialog._capture())
        w.shell.set_current_tool("can")
        w.serial_page._bound = ""
        w.serial_page.work_tabs.setCurrentIndex(0)
        d.lab.example(1)
        d.lab.rebuild()
        w.activity.timeline.trigger = None
        d.proto.message.clear()
        dialog._apply(store.import_profile(path))
        assert w.shell.current_tool == "serial"
        assert w.serial_page.work_tabs.currentIndex() == 1
        assert w.probe_panel.bound_uid == "probe-id"
        assert w.serial_page._bound == "usb-id"
        assert w.activity.timeline.trigger[2] == b"hello"
        assert d.proto.message.text() == "lab.Reading"
        assert d.lab.algo.currentText() == "crc16_modbus"

    monkeypatch.setattr(ProjectDialog, "exec", exercise)
    w._show_projects()


def test_examples_and_chunk_budget(window):
    from pathlib import Path

    from etools.core.dbc import load_dbc

    root = Path(__file__).parents[1] / "docs" / "examples"
    db = load_dbc(root / "bench.dbc")
    events = list(read_capture(root / "bench.etlog"))
    assert db.decode(0x123, events[2].data)[0].value == 24
    lab = window._activity_dialog.lab
    window.activity.timeline.add("serial", "RX", "A", events[1].data * 3000)
    assert lab.pending
    while lab.pending:
        lab.drain()
    assert len(lab.trace.series["A.rpm"]) == 2048
    assert lab.trace.series["A.rpm"][-1][1] == 1400


def test_protobuf_page(window):
    from pathlib import Path

    from PySide6.QtTest import QTest

    page = window._activity_dialog.proto
    page.path.setText(str(Path(__file__).parents[1] / "docs" / "examples" / "bench.proto"))
    page.message.setText("bench.Reading")
    page.text.setPlainText('rpm: 150 id: "A"')
    for encode in (True, False):
        page.run(encode)
        for _ in range(200):
            QTest.qWait(10)
            if not window.task_manager.any_running():
                break
        assert page.status.text().startswith("✓")
        assert page.hex.toPlainText() == "08 96 01 12 01 41"
    assert page.text.toPlainText().startswith("rpm: 150\n")


def test_nested_dynamic_arrays():
    decoder = WireDecoder(
        "AA u8:n repeat[n]:nodes{u8:id struct:sample{i16le:x u8:len bytes[len]:extra}}", "sum8", 1
    )
    body = bytes.fromhex("AA 02 01 FF FF 02 11 22 02 34 12 00")
    frame = decoder.complete(body)
    assert decoder.inspect(frame)["nodes[1].sample.x"] == 0x1234
    assert decoder.rows[4][1:] == ("nodes[0].sample.extra", b"\x11\x22", "11 22")
    for split in range(len(frame)):
        d = WireDecoder(
            "AA u8:n repeat[n]:nodes{u8:id struct:sample{i16le:x u8:len bytes[len]:extra}}",
            "sum8",
            1,
        )
        assert not list(d.feed(frame[:split]))
        assert [v["nodes[0].sample.x"] for v in d.feed(frame[split:] + frame)] == [-1, -1]


@pytest.mark.parametrize(
    "layout",
    [
        "u8:n bytes[bad]:data",
        "AA u8:n repeat[n]:sample{u8:id",
        "AA u8:n struct:x{}",
        "AA u8:x u8:x",
        "AA i8:n pb[n]:x",
    ],
)
def test_bad_nested_layout(layout):
    with pytest.raises(ValueError):
        WireDecoder(layout)


def test_builtin_offline_imports_and_lua(monkeypatch, tmp_path):
    from etools.core.lua_host import LuaHost

    monkeypatch.setenv("PATH", "")
    child = tmp_path / "child.proto"
    child.write_text('syntax="proto3"; message Inner {int32 val=1;}')
    schema = tmp_path / "frame.proto"
    schema.write_text(
        'syntax="proto3"; import "child.proto"; import "google/protobuf/timestamp.proto"; '
        "message Outer {repeated Inner sample=1; google.protobuf.Timestamp when=2;}"
    )
    host = LuaHost()
    host.protobuf_schema = str(schema)
    host._execute("""
        local pb=etools.protobuf
        local hex=pb.encode("Outer","sample {val: 7} sample {val: 12}")
        assert(pb.fields("Outer",hex)["sample[1].val"]==12)
        assert(pb.decode("Outer",hex):find("val: 7"))
        assert(pb.detex_unwrap(pb.detex_wrap(hex))==hex)
        assert(not pcall(pb.detex_unwrap, "AA 00"))
    """)
    child.write_text('syntax="proto3"; message Inner {int32 changed=1;}')
    assert protobuf(schema, "Outer", b"sample {changed:1}", encode=True) == bytes.fromhex(
        "0A020801"
    )


def test_detex_fragmentation_crc_resync_and_ui(window, tmp_path):
    from etools.core.proto_codec import (
        DETEX_LAYOUT,
        DETEX_PACKAGE,
        message_class,
        unwrap_detex,
        wrap_detex,
    )

    schema = tmp_path / "device.proto"
    schema.write_text(
        'syntax="proto3";package detex.light.v1;message DeviceMessage {uint32 num=1;}'
    )
    frame = wrap_detex(b"\x08\x22")
    assert unwrap_detex(frame) == b"\x08\x22"
    cls = message_class(schema, DETEX_PACKAGE + "DeviceMessage")
    decoder = WireDecoder(DETEX_LAYOUT, "crc32", 2, proto=cls)
    corrupt = frame[:-1] + bytes([frame[-1] ^ 1])
    with pytest.raises(ValueError, match="CRC32"):
        unwrap_detex(corrupt)
    assert not list(decoder.feed(b"xx\xa5"))
    assert list(decoder.feed(corrupt[1:] + bytes.fromhex("A55A01FFFF") + frame)) == [
        {"len": 2, "payload.num": 34}
    ]
    assert decoder.errors == 2
    dlg = window._activity_dialog
    dlg.proto.path.setText(str(schema))
    dlg.lab.example(4)
    dlg.lab.sample.setText(frame.hex())
    dlg.lab.inspect()
    assert dlg.lab.table.item(2, 1).text() == "payload.num"
    for chunk in (frame[:3], frame[3:] + corrupt):
        window.activity.timeline.add("serial", "RX", "UART", chunk)
    assert dlg.lab.invalid == 1
    assert dlg.lab.trace.series["UART.payload.num"][-1][1] == 34


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="Unix PTY")
def test_shell_terminal_pty(window):
    import select

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    master, slave = os.openpty()
    page = window.serial_page
    page._hotplug.stop()
    try:
        assert not page.mcp_open(os.ttyname(slave))
        for _ in range(100):
            QTest.qWait(10)
            if page.is_open:
                break
        assert page.is_open
        page.work_tabs.setCurrentIndex(1)
        page.local_echo.setChecked(False)
        view = page.terminal_view
        QTest.keyClicks(view, "tick")
        QTest.keyClick(view, Qt.Key_Return)
        sent = b""
        for _ in range(100):
            QTest.qWait(10)
            if select.select([master], [], [], 0)[0]:
                sent += os.read(master, 128)
            if sent.endswith(b"\r"):
                break
        assert sent == b"tick\r"
        os.write(master, b"tick\r\ntick_ms=1234\r\ndxl> ")
        for _ in range(100):
            QTest.qWait(10)
            view.flush()
            if "dxl>" in view.toPlainText():
                break
        assert "tick_ms=1234" in view.toPlainText() and "dxl>" in view.toPlainText()
    finally:
        page.mcp_close()
        os.close(master)
        os.close(slave)


def test_serial_prompt_split_and_stream_isolation():
    t = Timeline()
    t.trigger = ("", "", b"dxl>", "Shell")
    t.add("serial", "RX", "A", b"dx")
    for source, way, peer in (("serial", "TX", "A"), ("serial", "RX", "B"), ("can", "RX", "A")):
        t.add(source, way, peer, b"l>")
    assert not any(e.label for e in t.events)
    t.add("serial", "RX", "A", b"l")
    t.add("serial", "RX", "A", b"> ")
    assert t.events[-1].label == "Shell"
    t.add("serial", "RX", "A", b"dxl")
    t.reset_stream()
    t.add("serial", "RX", "A", b">")
    assert not t.events[-1].label
    t.add("serial", "RX", "A", b"dxl")
    t.trigger = ("serial", "RX", b"dxl>", "new")
    t.add("serial", "RX", "A", b">")
    assert not t.events[-1].label


def test_detex_inspect_split_event(window, tmp_path):
    from etools.core.proto_codec import wrap_detex

    schema = tmp_path / "device.proto"
    schema.write_text(
        'syntax="proto3";package detex.light.v1;message DeviceMessage {uint32 num=1;}'
    )
    frame = wrap_detex(b"\x08\x22")
    dlg = window._activity_dialog
    dlg.proto.path.setText(str(schema))
    dlg.lab.example(4)
    dlg.tabs.setCurrentIndex(0)
    t = window.activity.timeline
    t.add("serial", "RX", "A", frame[:5])
    t.add("serial", "RX", "B", b"junk")
    t.add("serial", "RX", "A", frame[5:])
    dlg.refresh()
    for row in (0, 2):
        dlg.inspect(dlg.model.index(row, 0))
        assert bytes.fromhex(dlg.proto.hex.toPlainText()) == frame
        assert dlg.lab.table.item(2, 3).text() == "34"
