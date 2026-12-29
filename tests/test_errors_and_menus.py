"""Readable error lines, parameter locking while open, flow-control row, per-tool menus."""

from __future__ import annotations

import errno
import logging
import os
import socket

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from etools.errors import describe_error, is_expected_error, open_tcp  # noqa: E402
from etools.logger import ExpectedErrorFilter  # noqa: E402


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_usb_error_with_byte_message():
    assert describe_error(OSError(None, b"USB\nfailed")) == "USB failed"
    assert describe_error(OSError(errno.EIO, b"USB \xff")) == "USB � (EIO)"


def test_refused_connection_names_the_endpoint_and_reason():
    port = _free_port()
    with pytest.raises(OSError) as info:
        open_tcp("127.0.0.1", port, 1.0)
    text = describe_error(info.value)
    assert f"127.0.0.1:{port}" in text and "ECONNREFUSED" in text
    assert "\n" not in text and "Traceback" not in text
    assert isinstance(info.value, ConnectionRefusedError)


def test_expected_and_unexpected_errors_are_told_apart():
    assert is_expected_error(ConnectionRefusedError(errno.ECONNREFUSED, "refused"))
    assert is_expected_error(TimeoutError("slow"))
    assert is_expected_error(EOFError())
    assert not is_expected_error(KeyError("bug"))
    assert describe_error(KeyError("bug")).startswith("KeyError")
    assert describe_error(TimeoutError()) == "TimeoutError"
    assert len(describe_error(OSError("x" * 1000))) <= 300


def _record(exc: BaseException) -> logging.LogRecord:
    try:
        raise exc
    except BaseException:  # noqa: BLE001
        import sys

        return logging.LogRecord(
            "etools.x", logging.ERROR, __file__, 1, "connect failed", (), sys.exc_info()
        )


def test_log_filter_drops_the_traceback_of_an_expected_failure_only():
    refused = _record(ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"))
    ExpectedErrorFilter().filter(refused)
    assert refused.exc_info is None
    assert "connect failed" in refused.getMessage() and "ECONNREFUSED" in refused.getMessage()
    bug = _record(KeyError("bug"))
    ExpectedErrorFilter().filter(bug)
    assert bug.exc_info is not None


def test_worker_reports_a_refused_connection_without_a_traceback(caplog):
    from etools.ui.runtime import Worker

    port = _free_port()
    worker = Worker(lambda: open_tcp("127.0.0.1", port, 1.0))
    seen: list[str] = []
    worker.failed.connect(seen.append)
    with caplog.at_level(logging.WARNING, logger="etools.ui.runtime"):
        worker.run()
    assert seen and f"127.0.0.1:{port}" in seen[0]
    assert all(rec.exc_info is None for rec in caplog.records)
    assert any("operation failed" in rec.getMessage() for rec in caplog.records)


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_serial_open_locks_everything_but_the_baud_rate(qapp, monkeypatch):
    import etools.ui.tools.serial_page as mod

    monkeypatch.setattr(mod, "save_tool_prefs", lambda *_a, **_k: None)
    page = mod.SerialPage()
    page._set_params_enabled(False)
    for name in ("port_combo", "data", "parity", "stop", "flow"):
        assert not getattr(page, name).isEnabled(), name
    assert page.baud.isEnabled()
    page._set_params_enabled(True)
    assert all(
        getattr(page, n).isEnabled() for n in ("port_combo", "data", "parity", "stop", "flow")
    )
    page.close()


def test_flow_mode_sits_on_the_dtr_rts_row(qapp, monkeypatch):
    import etools.ui.tools.serial_page as mod

    monkeypatch.setattr(mod, "save_tool_prefs", lambda *_a, **_k: None)
    page = mod.SerialPage()
    assert not hasattr(page, "lbl_flow")
    row = page.flow.parentWidget()
    assert page._flow_tail.parentWidget() is row
    assert page.dtr.parentWidget() is page._flow_tail
    assert page.rts.parentWidget() is page._flow_tail
    order = row.layout()
    assert order.indexOf(page.flow) < order.indexOf(page._flow_tail)
    assert [page.flow.itemData(i) for i in range(3)] == ["none", "software", "hardware"]
    enc = page.encoding.parentWidget()
    assert page._enc_tail.parentWidget() is enc
    assert page.auto_reconnect.parentWidget() is page._enc_tail
    assert enc.layout().indexOf(page.encoding) < enc.layout().indexOf(page._enc_tail)
    assert not hasattr(page, "lbl_reconnect")
    page.resize(980, 720)
    page.show()
    qapp.processEvents()
    page.splitter.setSizes([260, 720])
    qapp.processEvents()
    assert page.flow.width() == page.encoding.width()
    assert page.flow.width() > 60
    page.close()


def test_mqtt_login_is_locked_while_connected(qapp, monkeypatch):
    import etools.ui.tools.mqtt_page as mod

    monkeypatch.setattr(mod, "save_tool_prefs", lambda *_a, **_k: None)
    page = mod.MqttPage()
    fields = (page.host, page.port, page.client_id, page.user, page.password)
    page._set_open(True)
    assert not any(f.isEnabled() for f in fields)
    page._set_open(False)
    assert all(f.isEnabled() for f in fields)
    page.close()


def test_ethernet_fields_unlock_after_disconnect_and_after_link_error(qapp, monkeypatch):
    """Regression: a locked connection field must come back on every way a link ends."""
    import etools.ui.tools.ethernet_page as mod

    page = mod.EthernetPage()
    monkeypatch.setattr(page._link, "close", lambda: None)
    fields = (page.proto, page.host, page.port, page.local_port)

    def lock():
        page._opened = True
        page._connect_finished()
        assert not any(f.isEnabled() for f in fields)

    lock()
    page._on_toggle()  # the user presses Disconnect
    assert not page._opened
    assert all(f.isEnabled() for f in fields)

    lock()
    page._on_error("connection reset")  # the peer drops the link
    assert not page._opened
    assert all(f.isEnabled() for f in fields)
    page.close()


def test_ssh_login_stays_locked_while_a_command_runs(qapp, monkeypatch):
    """Regression: pausing the command row must not unlock the login of a live session."""
    import threading

    import etools.ui.tools.terminal_page as mod

    page = mod.TerminalPage()
    login = (page.host, page.user, page.port, page.password, page.session_combo)
    page._opened = True
    page._set_ready(True)
    assert not any(f.isEnabled() for f in login) and page.cmd.isEnabled()

    release = threading.Event()

    def slow_exec(_text):
        release.wait(2)
        return 0, "done", ""

    monkeypatch.setattr(page._ssh, "exec_command", slow_exec)
    page.cmd.setText("uname -a")
    page._on_exec()
    assert page._runner.busy
    assert not page.cmd.isEnabled()  # no second command while one runs
    assert not any(f.isEnabled() for f in login)  # the session is still up

    release.set()
    for _ in range(200):
        qapp.processEvents()
        if page.cmd.isEnabled():
            break
        threading.Event().wait(0.01)
    assert page.cmd.isEnabled()
    assert not any(f.isEnabled() for f in login)

    page._set_ready(False)  # session closed: login editable again
    assert all(f.isEnabled() for f in login)
    page._opened = False
    page.close()


def test_menus_follow_the_active_tool(tmp_path, monkeypatch):
    from etools import config
    from etools.config import AppConfig
    from etools.core.pyocd_driver import PyOCDDriver
    from etools.ui.main_window import MainWindow

    monkeypatch.setattr(config, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "get_log_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(config, "_config", AppConfig(auto_probe_scan=False).load())
    monkeypatch.setattr(PyOCDDriver, "discover", lambda self: [])
    monkeypatch.setattr(MainWindow, "_start_scan", lambda self, silent=False: None)
    monkeypatch.setattr(MainWindow, "_schedule_startup_update_check", lambda self: None)
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    try:
        win.shell.set_current_tool("program")
        assert win._firmware_menu.menuAction().isVisible()
        assert not win._tool_menu.menuAction().isVisible()
        assert all(a.isVisible() for a in win._firmware_only_actions)

        win.shell.set_current_tool("serial")
        assert not win._firmware_menu.menuAction().isVisible()
        assert win._tool_menu.menuAction().isVisible()
        assert win._tool_menu.title() == win.tool_badge.text()
        assert not any(a.isVisible() or a.isEnabled() for a in win._firmware_only_actions)
        win._fill_tool_menu()
        titles = [a.text() for a in win._tool_menu.actions() if not a.isSeparator()]
        bar = [a.text() for a in win.shell.toolbars["serial"].actions() if not a.isSeparator()]
        assert titles == bar and titles

        win.shell.set_current_tool("program")
        assert win._firmware_menu.menuAction().isVisible()
    finally:
        win.mcp_service.shutdown()
        win.close()
        app.processEvents()


@pytest.mark.parametrize(
    "module",
    ["etools.logger", "etools.core.option_bytes", "etools.core", "etools.app", "etools.errors"],
)
def test_import_has_no_cycle(module):
    """Each entry module imports cleanly in a fresh interpreter (no partial-init cycle)."""
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[-800:]
