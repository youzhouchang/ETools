"""Serial session invariants. No real port, device or user config is required."""

from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from etools.core.serial_link import PORT_BUSY, PortEntry  # noqa: E402
from etools.ui.tools import serial_page  # noqa: E402


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture
def page(qapp, monkeypatch):
    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: [PortEntry("COM3")])
    monkeypatch.setattr(serial_page, "save_tool_prefs", lambda *args: None)
    widget = serial_page.SerialPage()
    widget._hotplug.stop()
    yield widget
    widget.shutdown()
    widget.close()
    widget.deleteLater()
    qapp.sendPostedEvents(widget, serial_page.QEvent.Type.DeferredDelete)


def wait_for(app, predicate):
    deadline = time.monotonic() + 3
    while not predicate():
        assert time.monotonic() < deadline
        app.processEvents()
        time.sleep(0.005)


def test_unplug_cannot_redirect_periodic_commands(page, monkeypatch):
    page._on_port_opened("COM3")
    page.cyclic_check.setChecked(True)
    page._handle_unexpected_disconnect("lost")
    page._apply_port_list([PortEntry("COM7")])
    assert page._selected_port() == "COM3"
    assert "COM3" in page.connection_note.text()
    assert not page.cyclic_check.isChecked()
    assert not page._cyclic_timer.isActive()
    devices = [PortEntry("COM7")]
    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: devices)
    attempts = []
    monkeypatch.setattr(
        page, "_open_selected_port", lambda **kw: attempts.append(page._selected_port())
    )
    page._try_reconnect()
    assert not attempts
    devices.append(PortEntry("COM3"))
    page._apply_port_list(devices)
    page._try_reconnect()
    assert attempts == ["COM3"]
    page.port_combo.setCurrentIndex(page.port_combo.findData("COM7"))
    page._try_reconnect()
    assert not page._reconnect_timer.isActive()
    assert attempts == ["COM3"]


def test_open_port_survives_free_only_filter_and_cancel_retry(page):
    page._on_port_opened("COM3")
    page._apply_port_list([PortEntry("COM1"), PortEntry("COM3", status=PORT_BUSY)])
    assert page._selected_port() == "COM3"
    assert page.connection_note.property("tone") == "online"
    page._handle_unexpected_disconnect("lost")
    assert page._reconnect_timer.isActive()
    page.auto_reconnect.setChecked(False)
    assert not page._reconnect_timer.isActive()
    assert not page._retry_port


def test_invalid_baud_preserves_live_connection_and_close_action(page, monkeypatch):
    page._apply_port_list([])
    assert not page.open_btn.isEnabled()
    page._apply_port_list([PortEntry("COM3")])
    for value in ("", "0", "-1", "1e5", "9" * 5000):
        page.baud.setEditText(value)
        assert not page.open_btn.isEnabled()
        assert not page._open_selected_port()
    page.baud.setEditText("115200")
    page._on_port_opened("COM3")
    page.baud.setEditText("bad")
    monkeypatch.setattr(page._link, "reconfigure", lambda **kw: pytest.fail("invalid rate"))
    page._apply_live_params()
    assert page.is_open and page.open_btn.isEnabled()
    page._on_toggle()
    assert not page.is_open


def test_open_locks_snapshot_and_restores_fields_on_error(page, qapp, monkeypatch):
    release = threading.Event()

    def fail(**kwargs):
        release.wait(2)
        raise OSError("port busy")

    monkeypatch.setattr(page._link, "open", fail)
    page._on_toggle()
    fields = (page.port_combo, page.baud, page.dtr, page.rts, page.open_btn)
    assert not any(widget.isEnabled() for widget in fields)
    release.set()
    wait_for(qapp, lambda: not page._open_runner.busy)
    assert all(widget.isEnabled() for widget in fields)
    assert not page.is_open and not page._retry_port


def test_transfer_excludes_other_writers_and_restores_closed_state(page, qapp, monkeypatch):
    release = threading.Event()
    writes = []
    monkeypatch.setattr(page._link, "write", lambda data, **kw: writes.append(data))
    page._on_port_opened("COM3")

    def work():
        page._relay.progress.emit(4, 10)
        release.wait(2)
        return SimpleNamespace(ok=False, message="cancelled")

    page._run_transfer("test", work)
    try:
        wait_for(qapp, lambda: page.xfer_progress.value() == 4)
        queue = page._link._transfer_q
        results = []
        page._run_transfer("duplicate", work, lambda ok, msg: results.append(ok))
        assert results == [False] and page._link._transfer_q is queue
        assert not page.lua_write(b"other")
        page._terminal_send(b"other")
        assert not writes
        assert not page.baud.isEnabled()
        page._on_toggle()
        assert page._xfer_cancel
    finally:
        release.set()
    wait_for(qapp, lambda: not page._transferring)
    assert not page.send_btn.isEnabled()
    assert page._link._transfer_q is None
    assert page.open_btn.isEnabled()


def test_monitor_does_not_send_terminal_replies(page, qapp, monkeypatch):
    writes = []
    monkeypatch.setattr(page._link, "write", lambda data, **kw: writes.append(data))
    page._on_port_opened("COM3")
    page.show()
    qapp.processEvents()
    page._on_rx(b"\x1b[5n")
    assert not writes
    page.work_tabs.setCurrentWidget(page.terminal_box)
    qapp.processEvents()
    page._on_rx(b"\x1b[5n")
    wait_for(qapp, lambda: not page.writer.pending)
    assert writes == [b"\x1b[0n"]


def test_reader_failure_before_open_completion_and_stale_error(page, qapp, monkeypatch):
    def disappear(**kwargs):
        page._relay.failed.emit(page._link.epoch, "device disappeared")

    monkeypatch.setattr(page._link, "open", disappear)
    page._on_toggle()
    wait_for(qapp, lambda: not page._open_runner.busy)
    assert not page.is_open
    assert page.open_btn.isEnabled()
    page._on_port_opened("COM3")
    page._relay.failed.emit(page._link.epoch - 1, "old connection")
    assert page.is_open


def test_scan_completion_detects_missing_active_port(page):
    page._on_port_opened("COM3")
    page._apply_port_list([PortEntry("COM7")])
    assert not page.is_open
    assert page._retry_port == "COM3"
    assert page._selected_port() == "COM3"


def usb(device, serial="board-A", interface="VCP"):
    return PortEntry(device, usb=True, vid=0x483, pid=0x5740, serial_number=serial,
                     interface=interface)


def test_binding_tracks_device_and_blocks_port_reuse(page, qapp, monkeypatch):
    ports = [usb("COM3")]
    opened = []
    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: ports)
    monkeypatch.setattr(page._link, "open", lambda **kw: opened.append(kw["port"]))
    page._hotplug_tick()
    page.bind_usb.setChecked(True)
    assert page._bound == ports[0].identity
    assert not page.port_combo.isEnabled()
    page._on_toggle()
    wait_for(qapp, lambda: page.is_open)
    ports[:] = [usb("COM3", "board-B")]
    page._hotplug_tick()
    assert not page.is_open and not page.open_btn.isEnabled()
    page._try_reconnect()
    assert page.mcp_open("COM3")
    assert opened == ["COM3"]
    ports.extend([usb("COM5"), usb("COM6")])
    page._hotplug_tick()
    page._try_reconnect()
    assert not page._open_runner.busy
    assert not page.open_btn.isEnabled()
    ports.pop()
    page._hotplug_tick()
    page._try_reconnect()
    wait_for(qapp, lambda: page.is_open)
    assert opened == ["COM3", "COM5"]
    assert page._selected_port() == "COM5"


def test_missing_serial_requires_manual_reconnect(page, qapp, monkeypatch):
    ports = [usb("COM3", "")]
    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: ports)
    monkeypatch.setattr(page._link, "open", lambda **kw: None)
    page._hotplug_tick()
    assert not page.bind_usb.isEnabled()
    page._on_toggle()
    wait_for(qapp, lambda: page.is_open)
    page._handle_unexpected_disconnect("removed")
    assert not page._retry_port
    assert not page._reconnect_timer.isActive()


def test_binding_persists_and_unbinds(qapp, monkeypatch):
    ports = [usb("COM3")]
    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: ports)
    first = serial_page.SerialPage()
    first.bind_usb.setChecked(True)
    first.shutdown()
    ports[:] = [usb("COM3", "other"), usb("COM4")]
    second = serial_page.SerialPage()
    assert second._selected_port() == "COM4"
    assert second.bind_usb.isChecked()
    second.bind_usb.setChecked(False)
    assert second.port_combo.isEnabled()
    second.shutdown()
    assert not serial_page.load_tool_prefs("serial")["usb_identity"]


def test_queued_writes_are_ordered_bounded_and_not_captured_early(page, qapp, monkeypatch):
    writes = []
    release = threading.Event()
    entered = threading.Event()

    def slow(data, *, epoch):
        assert threading.current_thread() is not threading.main_thread()
        entered.set()
        release.wait(2)
        writes.append(data)

    page._on_port_opened("COM3")
    monkeypatch.setattr(page._link, "write", slow)
    monkeypatch.setattr(page.writer, "MAX_REQUESTS", 2)
    try:
        first = page.enqueue_write(b"one")
        assert entered.wait(1)
        second = page.enqueue_write(b"two")
        assert not page.lua_write(b"full")
        assert page.writer.size == 6
        assert page.traffic.stats()[1] == 0
        assert not first.done()
        page._run_transfer("busy", lambda: pytest.fail("overlap"))
        assert not page._transferring
    finally:
        release.set()
    wait_for(qapp, second.done)
    assert first.result() < second.result()
    assert writes == [b"one", b"two"]
    assert page.traffic.stats()[1] == 6
    assert not page.writer.size


def test_close_discards_backlog_and_stale_write_results(page, qapp, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    writes = []

    def slow(data, *, epoch):
        writes.append(data)
        entered.set()
        release.wait(2)

    page._on_port_opened("COM3")
    monkeypatch.setattr(page._link, "write", slow)
    first = page.enqueue_write(b"first")
    assert entered.wait(1)
    second = page.enqueue_write(b"stale")
    page._on_toggle()
    assert first.exception() and second.exception()
    page._on_port_opened("COM3")
    release.set()
    new = page.enqueue_write(b"new")
    wait_for(qapp, new.done)
    assert writes == [b"first", b"new"]
    assert page.traffic.stats()[1] == 3


def test_writer_failure_does_not_increment_tx(page, qapp, monkeypatch):
    page._on_port_opened("COM3")
    page.auto_reconnect.setChecked(False)

    def fail(data, **kwargs):
        raise OSError("driver timeout")

    monkeypatch.setattr(page._link, "write", fail)
    future = page.enqueue_write(b"test")
    wait_for(qapp, future.done)
    assert "driver timeout" in str(future.exception())
    assert page.link.state.value == "failed"
    assert not page.is_open and page.traffic.stats()[1] == 0


def test_wrong_usb_during_open_never_goes_online(page, qapp, monkeypatch):
    ports = [usb("COM3")]
    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: ports)
    page._hotplug_tick()
    page.bind_usb.setChecked(True)

    def replaced(**kwargs):
        ports[:] = [usb("COM3", "other")]

    monkeypatch.setattr(page._link, "open", replaced)
    page._on_toggle()
    wait_for(qapp, lambda: not page._open_runner.busy)
    assert not page.is_open and not page.send_btn.isEnabled()
    assert page.link.state.value == "failed"


def test_serial_link_write_ignores_previous_session_and_rejects_short_write():
    from etools.core.serial_link import SerialLink

    link = SerialLink()
    calls = []
    link._ser = SimpleNamespace(baudrate=115200, write=lambda data: calls.append(data) or 1)
    with pytest.raises(RuntimeError):
        link.write(b"late", epoch=link.epoch - 1)
    assert not calls
    with pytest.raises(OSError, match="short"):
        link.write(b"new", epoch=link.epoch)
    assert calls == [b"new"]


def test_script_waits_for_actual_write_and_captures_early_reply(page, qapp, monkeypatch):
    from etools.i18n import tr

    page._on_port_opened("COM3")
    page.mode_combo.setCurrentIndex(page.mode_combo.findData("hex"))
    page.ending.setCurrentIndex(page.ending.findData("none"))
    page.checksum.setCurrentIndex(page.checksum.findData("none"))
    writes = []
    release = threading.Event()

    def slow(data, **kw):
        writes.append(data)
        release.wait(2)

    monkeypatch.setattr(page._link, "write", slow)
    page.script_edit.setPlainText('send "AT#INFO"\nexpect "OK" 50\nexpect "# " 50')
    page._on_script_run()
    try:
        wait_for(qapp, lambda: bool(writes))
        assert writes == [b"AT#INFO"]
        time.sleep(0.08)
        qapp.processEvents()
        assert page._script_running and page._script_index == 1
        page._on_rx(b"OK# ")
        assert page.lua_take_rx() == b"OK# "
    finally:
        release.set()
    wait_for(qapp, lambda: not page._script_running)
    assert page.script_status.text() == tr("serial.script.done")
    assert not page.script_edit.isReadOnly()


def test_one_reply_cannot_satisfy_two_expect_steps(page, qapp):
    from etools.i18n import tr

    page._on_port_opened("COM3")
    page.script_edit.setPlainText('expect "OK" 1000\nexpect "OK" 40')
    page._on_script_run()
    page._on_rx(b"O")
    page._on_rx(b"K")
    wait_for(qapp, lambda: not page._script_running)
    assert page.script_status.text() == tr("serial.script.timeout")
    assert page.lua_take_rx() == b"OK"


def test_cancelled_backlog_reclaims_queue_and_does_not_transmit(page, qapp, monkeypatch):
    page._on_port_opened("COM3")
    writes = []
    release = threading.Event()

    def slow(data, **kwargs):
        writes.append(data)
        release.wait(2)

    monkeypatch.setattr(page._link, "write", slow)
    first = page.enqueue_write(b"active")
    try:
        wait_for(qapp, lambda: bool(writes))
        assert not first.cancel()
        future = page.enqueue_write(b"discard")
        assert future.cancel()
    finally:
        release.set()
    wait_for(qapp, lambda: not page.writer.pending)
    assert page.writer.size == 0 and writes == [b"active"]


def test_script_check_works_offline_without_sending(page):
    page.script_edit.setPlainText('send "AT"\nexpect "# "')
    page.script_check.click()
    assert not page._script_running and not page.writer.pending
    assert "2" in page.script_status.text()
    assert page.script_status.property("tone") == "ok"
    page.script_edit.setPlainText("wait 100\nBAD")
    assert page.script_status.property("tone") == "idle"
    page.script_check.click()
    assert page.script_status.property("tone") == "error"
    assert page.script_edit.textCursor().selectedText() == "BAD"


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="requires a POSIX pseudo-terminal")
def test_script_round_trip_on_pseudo_terminal(page, qapp):
    import select

    from etools.i18n import tr

    master, slave = os.openpty()
    try:
        port = os.ttyname(slave)
        page.ending.setCurrentIndex(page.ending.findData("none"))
        page.checksum.setCurrentIndex(page.checksum.findData("none"))
        page._link.open(port)
        page._on_port_opened(port)
        page.script_edit.setPlainText('send "AT#INFO"\nexpect "OK" 1500\nexpect "# " 1500')
        page._on_script_run()
        wait_for(qapp, lambda: select.select([master], [], [], 0)[0])
        assert os.read(master, 128) == b"AT#INFO"
        os.write(master, b"O")
        wait_for(qapp, lambda: page._expect_rx == b"O")
        os.write(master, b"K\r\n# ")
        wait_for(qapp, lambda: not page._script_running)
        assert page.script_status.text() == tr("serial.script.done")
        assert page.lua_take_rx() == b"OK\r\n# "
    finally:
        page._mark_closed()
        os.close(master)
        os.close(slave)
