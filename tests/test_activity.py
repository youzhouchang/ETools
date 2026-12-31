"""Cross-tool observations, bounded history and central task control."""

from __future__ import annotations

import csv
import io
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from etools.core.timeline import Timeline, export_csv  # noqa: E402


def test_timeline_retention_and_csv():
    t = Timeline(limit=2, byte_limit=5)
    t.add("can", "RX", "123", b"12")
    t.add("rtt", "TX", "0", b"34")
    t.add("ethernet", "RX", "=bad", b"\xff\0\n")
    assert t.dropped == 1 and t.size == 5
    t.add("serial", "TX", "port", b"123456")
    assert len(t.events) == 2 and t.dropped == 2
    out = io.StringIO()
    export_csv(out, t.events)
    rows = list(csv.DictReader(io.StringIO(out.getvalue())))
    assert rows[-1]["peer"] == "'=bad"
    assert rows[-1]["hex"] == "FF 00 0A"
    assert int(rows[0]["elapsed_us"]) <= int(rows[1]["elapsed_us"])
    t.clear()
    assert not t.events and not t.size and not t.dropped


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_cross_link_capture_filter_pause_and_task_control(qapp, monkeypatch):
    from PySide6.QtCore import QEvent

    from etools.core.serial_link import PortEntry
    from etools.ui.main_window import MainWindow
    from etools.ui.tools import serial_page

    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: [PortEntry("COM9")])
    w = MainWindow()
    try:
        page = w.serial_page
        page._on_port_opened("COM9")
        page._on_rx(b"boot")
        w.can_page._on_rx(SimpleNamespace(arbitration_id=0x321, is_remote_frame=True))
        w.rtt_panel.data_received.emit(3, b"trace")
        w.ethernet_page.traffic.append_tx(b"ack", "localhost:8800")
        timeline = w.activity.timeline
        assert [e.source for e in timeline.events] == ["serial", "can", "rtt", "ethernet"]
        assert [e.peer for e in timeline.events] == ["COM9", "321 RTR", "3", "localhost:8800"]
        w._show_activity()
        dialog = w._activity_dialog
        assert dialog.model.rowCount() == 4
        dialog.pause.setChecked(True)
        page._on_rx(b"second")
        dialog.refresh()
        assert dialog.model.rowCount() == 4
        dialog.pause.setChecked(False)
        assert dialog.model.rowCount() == 5
        dialog.source.setCurrentIndex(dialog.source.findData("serial"))
        dialog.hex_mode.setChecked(True)
        dialog.query.setText("62 6F")
        assert [e.data for e in dialog.model.rows] == [b"boot"]
        dialog._clear()
        assert dialog.model.rowCount() == 0
        page.cyclic_check.setChecked(True)
        w._show_activity(1)
        assert "cyclic" in {task.key for task in w.activity.tasks()}
        dialog._stop("tasks", "cyclic")
        assert not page._cyclic_timer.isActive()
        dialog._stop("connections", "serial")
        assert w.activity.state("serial").value == "closed"
        dialog._stop("connections", "serial")
        assert not page._open_runner.busy
    finally:
        w.close()
        w.deleteLater()
        qapp.sendPostedEvents(w, QEvent.Type.DeferredDelete)


def test_rtt_only_reports_written_bytes(qapp):
    from etools.ui.widgets.rtt_panel import _RttReader

    reader = _RttReader()
    result = []
    reader.written.connect(lambda channel, data: result.append((channel, data)))
    reader._cb = SimpleNamespace(down_channels=[SimpleNamespace(write=lambda data: 2)])
    assert reader.write_down(0, b"abcd") == 2
    assert reader.write_down(1, b"bad") == 0
    assert result == [(0, b"ab")]


def test_probe_binding_blocks_fallback_and_survives_restart(qapp):
    from etools.core.models import ProbeInfo, ProbeType
    from etools.ui.widgets.probe_panel import ProbePanel

    a, b = (ProbeInfo(ProbeType.STLINK, uid) for uid in ["ID1", "ID2"])
    first = ProbePanel()
    first.set_probes([a, b])
    first.pin_probe.setChecked(True)
    assert first.bound_uid == "ID1"
    panel = ProbePanel()
    panel.set_probes([b])
    assert panel.probe_combo.currentData() is None
    assert not panel.connect_btn.isEnabled()
    panel.select_probe("ID2")
    assert panel.probe_combo.currentData() is None
    panel.set_probes([a, a])
    assert not panel.connect_btn.isEnabled()
    panel.set_probes([b, a])
    assert panel.probe_combo.currentData().unique_id == "ID1"
    assert panel.connect_btn.isEnabled()
    panel.pin_probe.setChecked(False)
    panel.select_probe("ID2")
    assert panel.probe_combo.currentData().unique_id == "ID2"
    panel.set_probes([a, a, b])
    panel.select_probe("ID1")
    assert not panel.connect_btn.isEnabled()
    panel.select_probe("ID2")
    assert panel.connect_btn.isEnabled()


def test_timeline_incremental_eviction_and_mcp_jobs(qapp, monkeypatch):
    from PySide6.QtCore import QEvent

    from etools.ui.main_window import MainWindow
    from etools.ui.tools import serial_page

    monkeypatch.setattr(serial_page, "list_serial_ports", lambda **kw: [])
    w = MainWindow()
    try:
        w._show_activity()
        dlg = w._activity_dialog
        w.activity.timeline.limit = 2
        for count in range(4):
            w.can_page.traffic.append_tx(bytes([count]), "010")
            dlg.refresh()
        assert [row.data for row in dlg.model.rows] == [b"\x02", b"\x03"]
        job = w.mcp_service.jobs.start("mock", "test", lambda j: j.cancel_event.wait(3))
        dlg._stop("tasks", "mcp:" + job.id)
        assert job.cancelled and w.mcp_service.jobs.wait(job, 1)
        monkeypatch.setattr("etools.i18n.current_language", lambda: "en")
        probe = next(r for r in w.activity.connections() if r.key == "probe")
        assert probe.detail == "Offline"
    finally:
        w.close()
        w.deleteLater()
        qapp.sendPostedEvents(w, QEvent.Type.DeferredDelete)
