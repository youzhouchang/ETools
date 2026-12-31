"""End to end bench actions, no physical ports or external servers."""

from __future__ import annotations

import json
import os
import select
import time

import pytest
from test_workbench_lab import window as window

from etools.core import script_store
from etools.core.bench_plan import GroupWindow, prepare
from etools.core.project_profiles import validate_workspace
from etools.core.timeline import Event, Timeline
from etools.core.timeline_capture import Recorder, read_capture


def wait_for(test, timeout=4):
    from PySide6.QtWidgets import QApplication

    deadline = time.monotonic() + timeout
    while not test():
        assert time.monotonic() < deadline
        QApplication.processEvents()
        time.sleep(0.003)


def test_slot_and_group_survive_capture_and_legacy_format(tmp_path):
    file = tmp_path / "bench.etlog"
    writer = Recorder(file)
    writer.push(
        Event(1, 0, "", "serial", "TX", "A", b"123", slot="serial2", group="motor", session=4)
    )
    writer.close()
    event = next(read_capture(file))
    assert event.group == "motor" and event.slot == "serial2" and event.session == 4
    old = next(read_capture("docs/examples/bench.etlog"))
    assert not old.group and not old.slot


def test_group_filter_retention_and_stream_boundaries():
    timeline = Timeline(limit=2)
    timeline.add("mark", "-", "", b"", group="A")
    timeline.add("serial", "RX", "P", b"O", slot="serial", group="A")
    marker, first = timeline.events
    timeline.add("serial", "RX", "P", b"K", slot="serial", group="A", session=1)
    assert timeline.group_counts == {"A": 2}
    obs = GroupWindow("A", ["serial"], marker, b"OK")
    obs.feed(first)
    obs.feed(timeline.events[-1])
    assert not obs.matches
    for _ in range(2):
        timeline.add("mark", "-", "", b"", group="B")
    assert timeline.group_counts == {"B": 2}
    timeline.clear()
    assert not timeline.group_counts


def test_reconnect_does_not_stitch_frames(window):
    from etools.core.protocol_lab import WireDecoder, frame_for_event

    center = window.activity
    lab = window._activity_dialog.lab
    frame = bytes.fromhex("AA 55 11 00 20 00")
    center.serial_packet("serial", "RX", "A", frame[:4])
    center.serial_closed.emit("serial")
    center.serial_packet("serial", "RX", "A", frame[4:])
    events = center.timeline.events
    assert not lab.trace.series
    assert frame_for_event(events, events[0], WireDecoder(*lab.settings))[1] is None
    center.serial_packet("serial", "RX", "A", frame * 64)
    wait_for(lambda: not lab.pending)
    ref = lab.trace.refs["A.rpm"][-1]
    assert ref == (3, 384, 6)
    lab.pick_point("A.rpm", ref)
    assert lab.origin_seq == 3
    lab.skip.setValue(1)
    lab.pick_point("A.rpm", ref)
    assert not lab.origin_seq


def test_nested_protobuf_byte_offsets_follow_wire_order(tmp_path):
    from etools.core.proto_codec import message_class
    from etools.core.protocol_lab import WireDecoder

    schema = tmp_path / "offsets.proto"
    schema.write_text("""syntax="proto3";
        message Reading { uint32 rpm=1; repeated fixed32 samples=2; }
        message Data { repeated Reading nodes=1; repeated uint32 flags=2;
          map<string,Reading> devices=3; string label=4; }
    """)
    cls = message_class(schema, "Data")
    # Mixed packed/unpacked flags, reordered fields, an unknown tag and two nested readings.
    wire = bytes.fromhex(
        "10 02 12 03 03 AC 02 22 02 68 69 48 01 "
        "0A 09 08 AC 02 12 04 11 22 33 44 0A 02 08 01 "
        "1A 07 0A 01 41 12 02 08 03"
    )
    decoder = WireDecoder("AA u8:n pb[n]:data", proto=cls)
    decoder.inspect(bytes([0xAA, len(wire)]) + wire)
    rows = {name: (offset, raw.hex()) for offset, name, raw, value in decoder.rows}
    assert rows["data.flags[0]"] == (3, "02")
    assert rows["data.flags[2]"] == (7, "ac02")
    assert rows["data.label"] == (11, "6869")
    assert rows["data.nodes[0].rpm"] == (18, "ac02")
    assert rows["data.nodes[0].samples[0]"] == (22, "11223344")
    assert rows["data.nodes[1].rpm"] == (29, "01")
    assert rows["data.devices[A].rpm"] == (38, "03")


def test_group_first_rx_split_and_expiry():
    marker = Event(10, 100, "", "mark", "-", "", b"")
    obs = GroupWindow("pair", ["serial", "serial2", "serial3"], marker, b"OK", 2)
    for index, (slot, packet) in enumerate(
        [("serial", "O"), ("serial2", "K"), ("serial", "K"), ("serial", "OK"), ("serial2", "OK")]
    ):
        obs.feed(
            Event(
                11 + index,
                200 + index * 200,
                "",
                "serial",
                "RX",
                "dev",
                packet.encode(),
                slot=slot,
                group="pair",
            )
        )
    obs.feed(Event(21, 1100, "", "serial", "RX", "dev", b"OK", slot="serial3", group="other"))
    obs.feed(Event(22, 2101, "", "serial", "RX", "dev", b"OK", slot="serial3", group="pair"))
    assert obs.matches["serial"]["seq"] == 13
    assert obs.result()["skew_ms"] == 0.4
    assert obs.result()["missing"] == ["serial3"]


def test_workspace_validation_rejects_embedded_code():
    validate_workspace(
        {"groups": {"serial": "A"}, "suites": {"QA": {"cases": [{"name": "saved"}]}}}
    )
    for config in (
        {"groups": {"bad": "A"}},
        {"groups": {"serial": 123}},
        {"suites": {"test": {"cases": [{"source": "print(1)"}]}}},
        {"suites": {"test": {"cases": [{"name": "ok"}], "repeat": False}}},
    ):
        with pytest.raises(ValueError):
            validate_workspace(config)
    with pytest.raises(ValueError):
        prepare({"cases": [{"source": "print(1)"}, {"source": "local ="}]})


def test_frame_linkage_fragmented_coalesced_evicted_and_paused(window):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    dlg = window._activity_dialog
    lab = dlg.lab
    t = window.activity.timeline
    first = bytes.fromhex("AA 55 11 00 20 00")
    second = bytes.fromhex("AA 55 22 00 30 00")
    t.add("serial", "RX", "A", first[:4], slot="serial", group="pair")
    t.add("serial", "RX", "B", second, slot="serial2", group="other")
    t.add("serial", "RX", "A", first[4:] + second, slot="serial", group="pair")
    dlg.filter_group("pair")
    assert [e.seq for e in dlg.model.rows] == [1, 3]
    dlg.pause.setChecked(True)
    dlg.inspect(dlg.model.index(0, 0))
    assert bytes.fromhex(lab.sample.text()) == first
    assert lab.trace.refs["A.rpm"][0] == (3, 2, 6)
    assert lab.trace.refs["A.rpm"][1] == (3, 8, 6)
    lab.focus_field(0, 1)
    assert lab.trace.cursor == ("A.rpm", (3, 2, 6))
    QTest.keyClick(lab.trace, Qt.Key_Right)
    assert bytes.fromhex(lab.sample.text()) == second
    assert lab.table.item(0, 3).text() == "34"
    assert bytes.fromhex(dlg.proto.hex.toPlainText()) == second
    t.limit = 1
    t.add("serial", "RX", "A", first)
    assert len(lab.trace.series["A.rpm"]) == 2
    lab.origin.click()
    assert dlg.tabs.currentIndex() == 0 and dlg.model.rows[dlg.table.currentIndex().row()].seq == 3
    dlg.pause.setChecked(False)
    assert not dlg.locate(3)


def test_can_dbc_field_to_point_and_back(window):
    from etools.core.dbc import parse_dbc

    d = window._activity_dialog
    window.can_page._dbc = parse_dbc(
        'BO_ 291 Power: 4 ECU\n SG_ V : 8|16@1+ (0.1,0) [0|100] "V" N\n'
        ' SG_ T : 11|12@0+ (1,0) [0|100] "C" N'
    )
    window.activity.timeline.add("can", "RX", "123", b"\xff\x64\x00\xff")
    d.lab.pick_point("123.Power.V V", d.lab.trace.refs["123.Power.V V"][0])
    assert d.lab.table.item(0, 3).text() == "10.0"
    assert d.lab.trace.cursor == ("123.Power.V V", (1, 4, 4))
    assert d.lab.sample.selectedText() == "64 00"
    assert d.lab.table.item(1, 2).text() == "64 00"
    d.lab.origin.click()
    assert d.table.currentIndex().row() == 0


def test_suite_run_project_and_export(window, monkeypatch, tmp_path):
    pytest.importorskip("lupa")
    from PySide6.QtWidgets import QFileDialog

    from etools.config import get_config

    for name, src in [
        ("check1", 'etools.test.case("value",function() return true end); print("ACK")'),
        ("check2", 'etools.test.case("pressure",function() return false end)'),
    ]:
        script_store.save_script(name, src)
    dlg = window._activity_dialog
    dlg.tabs.setCurrentIndex(6)
    tab = dlg.suites
    tab.name.setEditText("QA")
    tab.add_case(case={"name": "check1", "expect": "ACK"})
    tab.add_case(case={"name": "check2"})
    tab.fast.setChecked(True)
    tab.repeat.setValue(2)
    tab.save_suite()
    window.activity.groups["serial"] = "motor"
    window._save_workspace()
    ws = get_config().extra["workspace"]
    validate_workspace(ws)
    assert ws["suites"]["QA"]["cases"][0]["name"] == "check1"
    tab.start()
    wait_for(lambda: not tab.runner.service.running)
    report = tab.runner.report
    assert report["passed"] == report["failed"] == 1 and report["skipped"] == 2
    assert report["checks"] == {"total": 2, "failed": 1}
    assert tab.log.topLevelItemCount() == 2
    file = tmp_path / "report.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(file), ""))
    tab.export_json()
    assert json.loads(file.read_text())["rows"][1]["checks"]["failed"] == 1
    file = tmp_path / "report.csv"
    tab.export_csv()
    assert file.read_text(encoding="utf-8-sig").splitlines()[0].endswith("after_seq,through_seq")
    assert not window.mcp_service.settings.allow_control
    window._apply_workspace(ws)
    assert tab.cases.rowCount() == 2 and window.activity.groups == {"serial": "motor"}


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="requires POSIX pseudo terminals")
def test_synchronised_ports_and_raw_transmit(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    dlg = window._activity_dialog
    extra = window.fleet.add_port()
    pages = [window.serial_page, extra]
    fds = []
    try:
        for page in pages:
            master, slave = os.openpty()
            fds.append((master, slave))
            name = os.ttyname(slave)
            page._hotplug.stop()
            page.port_combo.addItem(name, name)
            page.port_combo.setCurrentIndex(page.port_combo.findData(name))
            page._link.open(name)
            page._on_port_opened(name)
        dlg.tabs.setCurrentIndex(7)
        group = dlg.groups
        for edit in group.inputs.values():
            edit.setText("pair")
        group.expect.setText("4f 4b")
        group.payload.setText("41 54")
        assert group.watch.isEnabled() and group.send.isEnabled()
        monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Cancel)
        group.start(transmit=True)
        assert not group.active and not window.activity.timeline.events

        def reopen_during_confirmation(box):
            port = extra._selected_port()
            extra._mark_closed()
            extra._link.open(port)
            extra._on_port_opened(port)
            return QMessageBox.Yes

        monkeypatch.setattr(QMessageBox, "exec", reopen_during_confirmation)
        group.start(transmit=True)
        assert not group.active and not window.activity.timeline.events
        assert not any(page.writer.pending for page in pages)
        monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Yes)
        group.send.click()
        assert group.active
        for master, _ in fds:
            wait_for(lambda m=master: select.select([m], [], [], 0)[0])
            assert os.read(master, 32) == b"AT"
            os.write(master, b"OK")
        wait_for(lambda: not group.active)
        result = group.observation.result()
        assert result["missing"] == [] and result["skew_ms"] >= 0
        assert not window.mcp_service.sessions.busy
        assert all(e.group == "pair" for e in window.activity.timeline.events)
        previous = group.status.text()
        group.payload.setText("0")
        group.start(transmit=True)
        group.tick()
        assert group.status.text() != previous
        group.jump(group.items["serial2"], 4)
        assert dlg.model.rows[dlg.table.currentIndex().row()].slot == "serial2"
    finally:
        for page in pages:
            page._mark_closed()
        for master, slave in fds:
            os.close(master)
            os.close(slave)


@pytest.fixture
def serial_bench(window):
    if not hasattr(os, "openpty"):
        pytest.skip("requires POSIX pseudo terminals")
    pytest.importorskip("lupa")
    ports = [os.openpty(), os.openpty()]
    page = window.serial_page
    page._hotplug.stop()
    runner = window.mcp_service.plans

    def connect(index):
        name = os.ttyname(ports[index][1])
        if page.is_open:
            page._mark_closed()
        if page.port_combo.findData(name) < 0:
            page.port_combo.addItem(name, name)
        page.port_combo.setCurrentIndex(page.port_combo.findData(name))
        page._link.open(name)
        page._on_port_opened(name)
        assert page.connection_key()

    def launch(*sources, timeout=3):
        plan = {"cases": [{"source": s} for s in sources], "timeout_s": timeout}
        runner.start(plan, prepare(plan))
        wait_for(lambda: runner.service.host.running or runner.job.state != "running")

    def finish():
        wait_for(lambda: runner.job.state != "running")
        assert not window.mcp_service.sessions.busy
        assert not runner.service.host.running
        return runner.report

    try:
        connect(0)
        yield page, runner, [m for m, _ in ports], connect, launch, finish
    finally:
        if runner.service.running:
            runner.service.stop()
            wait_for(lambda: not runner.service.running)
        page._mark_closed()
        for master, slave in ports:
            os.close(master)
            os.close(slave)


@pytest.mark.parametrize("replacement", [0, 1])
def test_lua_plan_never_retargets_after_reconnect(serial_bench, replacement):
    page, runner, masters, connect, launch, finish = serial_bench
    launch(
        'assert(etools.serial.opened()); etools.app.sleep(800); etools.serial.write("wrong")',
        'etools.serial.send("next")',
    )
    assert page.open_btn.isEnabled()
    connect(replacement)
    report = finish()
    assert not report["ok"] and report["skipped"] == 1
    assert not select.select(masters, [], [], 0.05)[0]
    # A fresh run deliberately uses the new handle.
    launch('assert(etools.serial.write("right"))')
    assert finish()["ok"]
    assert os.read(masters[replacement], 16) == b"right"


def test_lua_expect_uses_case_and_send_cursors(serial_bench):
    page, runner, masters, connect, launch, finish = serial_bench
    os.write(masters[0], b"OLD_OK")
    wait_for(lambda: page.lua_rx_cursor == 6)
    launch('assert(etools.serial.expect("OLD_OK", 120))')
    assert not finish()["ok"]
    launch(
        'etools.app.sleep(300); assert(etools.serial.write("PING")); '
        'assert(etools.serial.expect("OLD_OK", 150))'
    )
    os.write(masters[0], b"OLD_OK")
    wait_for(lambda: page.lua_rx_cursor == 12)
    assert not finish()["ok"]
    assert os.read(masters[0], 16) == b"PING"
    page.ending.setCurrentIndex(page.ending.findData("none"))
    launch('assert(etools.serial.send_hex("01 02")); assert(etools.serial.expect("ACK", 1500))')
    wait_for(lambda: select.select(masters, [], [], 0)[0])
    assert os.read(masters[0], 16) == b"\x01\x02"
    os.write(masters[0], b"A")
    wait_for(lambda: page.lua_rx_cursor == 13)
    os.write(masters[0], b"CK")
    assert finish()["ok"]


@pytest.mark.parametrize("bridge", ["serial", "net", "can"])
def test_plan_timeout_joins_blocking_expect(serial_bench, bridge):
    page, runner, masters, connect, launch, finish = serial_bench
    call = "expect_id(123,8000)" if bridge == "can" else 'expect("FINISHED",8000)'
    launch(f"etools.{bridge}.{call}", timeout=1)
    report = finish()
    assert not report["ok"] and report["rows"][0]["timed_out"]
    assert runner.service.host.wait(0)
    os.write(masters[0], b"FINISHED")
    wait_for(lambda: page.lua_rx_cursor == 8)
    assert page.lua_take_rx() == b"FINISHED"


def test_plan_waits_for_write_failure(serial_bench, monkeypatch):
    import threading

    page, runner, masters, connect, launch, finish = serial_bench
    gate, started = threading.Event(), threading.Event()

    def fail(data, *, epoch):
        started.set()
        gate.wait(3)
        raise OSError("driver disconnected")

    monkeypatch.setattr(page._link, "write", fail)
    try:
        launch('assert(etools.serial.send("AT"))', 'print("must not run")')
        wait_for(started.is_set)
        until = time.monotonic() + 0.12
        wait_for(lambda: time.monotonic() >= until)
        assert runner.job.state == "running" and runner.ctx.sessions.busy == {"*"}
        assert not runner.report["rows"]
    finally:
        gate.set()
    report = finish()
    assert report["failed"] == 1 and report["skipped"] == 1
    assert "driver disconnected" in report["rows"][0]["message"]
    assert not page.writer.pending


def test_plan_cancellation_cancels_queued_writes_and_holds_running_tx(serial_bench, monkeypatch):
    import threading

    page, runner, masters, connect, launch, finish = serial_bench
    gate = threading.Event()
    writes = []

    def slow(data, *, epoch):
        writes.append(data)
        gate.wait(3)

    monkeypatch.setattr(page._link, "write", slow)
    try:
        launch('assert(etools.serial.write("A")); assert(etools.serial.write("B"))')
        wait_for(lambda: writes and len(page.writer.pending) == 2)
        runner.service.stop()
        wait_for(lambda: any(r.result.cancelled() for r in page.writer.pending))
        assert runner.ctx.sessions.busy == {"*"}
    finally:
        gate.set()
    assert finish()["state"] == "cancelled"
    assert writes == [b"A"]


def test_long_headerless_stream_inspector_and_waveform(window):
    from etools.core.protocol_lab import WireDecoder, frame_for_event

    timeline = window.activity.timeline
    dlg = window._activity_dialog
    dlg.tabs.setCurrentIndex(0)
    dlg.lab.template.setText("u8:n bytes[n]:payload")
    dlg.lab.rebuild()
    timeline.add("serial", "RX", "P", b"\x01x" * 2050 + b"\x03")
    timeline.add("serial", "RX", "P", b"AB")
    timeline.add("serial", "RX", "P", b"wrong", session=1)
    timeline.add("serial", "RX", "P", b"C\x01z")
    selected = timeline.events[1]
    decoder = WireDecoder(*dlg.lab.settings)
    expected = b"\x03ABC", (4, 1, 4)
    assert frame_for_event(timeline.events, selected, decoder) == expected
    dlg.refresh()
    dlg.inspect(dlg.model.index(1, 0))
    wait_for(lambda: dlg.lab.origin_seq == selected.seq and not dlg.lab.pending)
    assert dlg.lab.focus_ref == expected[1]
    assert bytes.fromhex(dlg.lab.sample.text()) == expected[0]
    index = timeline.frame_index
    assert index.offset(1, decoder.signature) == 4100
    assert not index.offset(1, WireDecoder("u8:n bytes[n]:other").signature)
    assert (
        frame_for_event(timeline.events, selected, WireDecoder(*dlg.lab.settings), index)
        == expected
    )
    timeline.clear()
    assert timeline.frame_index is not index


def test_capture_versions_and_indexed_resume(tmp_path):
    from etools.core.timeline_capture import CaptureIndex

    path = tmp_path / "session.etlog"
    writer = Recorder(path)
    for i in range(1, 4):
        writer.push(Event(i, i, "", "serial", "RX", "A", b"123", slot="serial", session=3))
    writer.close()
    assert json.loads(path.read_bytes().splitlines()[0]) == {"etools_capture": 2}
    for file in (path, "docs/examples/bench.etlog"):
        index = CaptureIndex()
        events = list(read_capture(file, index=index))
        assert list(read_capture(file, index=index, after=1)) == events[1:]
    path.write_bytes(b'{"etools_capture":3}\n')
    with pytest.raises(ValueError, match="Invalid ETools capture"):
        list(read_capture(path))


def test_close_keeps_gui_pump_alive_until_script_exits(window):
    pytest.importorskip("lupa")
    service = window.script_page.svc
    service.run_source('etools.serial.expect("never", 8000)')
    assert not window.close()
    wait_for(lambda: service.host.wait(0))
    assert service.host.stop_requested()
