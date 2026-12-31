"""Smoke tests for multi-tool shell, prefs, icons, and public action API."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_tool_icons_exist():
    from etools.ui.icons import ICON_DIR

    for name in (
        "tool-program",
        "tool-serial",
        "tool-ethernet",
        "tool-mqtt",
        "tool-map",
        "tool-dash",
        "tool-terminal",
    ):
        path = ICON_DIR / f"{name}.svg"
        assert path.exists(), name
        text = path.read_text(encoding="utf-8")
        assert "currentColor" in text


def test_tool_prefs_roundtrip(tmp_path, monkeypatch):
    from etools import config as config_mod
    from etools.ui.tool_prefs import load_tool_prefs, save_tool_prefs

    monkeypatch.setattr(config_mod, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(config_mod, "_config", config_mod.AppConfig())

    save_tool_prefs("serial", {"baud": "921600", "password": "secret"})
    prefs = load_tool_prefs("serial")
    assert prefs["baud"] == "921600"
    assert "password" not in prefs


def test_tool_prefs_readonly_save_is_best_effort(monkeypatch):
    from etools import config as config_mod
    from etools.ui.tool_prefs import save_tool_prefs

    monkeypatch.setattr(config_mod, "_config", config_mod.AppConfig())
    def fail_save(_self):
        raise PermissionError("readonly")

    monkeypatch.setattr(config_mod.AppConfig, "save", fail_save)
    save_tool_prefs("serial", {"baud": "115200"})


def test_tool_pages_public_api(qapp):
    from etools.ui.tools import (
        EthernetPage,
        ProgramPage,
        ScriptPage,
        SerialPage,
        TerminalPage,
    )

    for page_cls in (ProgramPage, SerialPage, EthernetPage, TerminalPage, ScriptPage):
        page = page_cls()
        actions = page.toolbar_actions()
        assert actions, page_cls.__name__
        for spec in actions:
            assert spec.key
            assert spec.text_key
            assert spec.icon_name
            assert callable(spec.slot)
        page.retranslate()
        page.shutdown()
        page.close()


def test_serial_toolbar_not_private(qapp):
    from etools.ui.tools import SerialPage

    page = SerialPage()
    keys = [s.key for s in page.toolbar_actions()]
    assert "toggle" in keys
    assert "send" in keys
    assert "clear" in keys
    page.shutdown()
    page.close()


def test_serial_presets_and_cyclic(qapp, tmp_path, monkeypatch):
    from etools import config as config_mod
    from etools.ui.tools import SerialPage

    monkeypatch.setattr(config_mod, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(config_mod, "_config", config_mod.AppConfig())

    page = SerialPage()
    assert len(page._preset_edits) == 8
    assert len(page._preset_btns) == 8
    assert len(page._preset_checks) == 8
    assert page.cyclic_check is not None
    assert page.cyclic_interval.minimum() == 1
    assert page.cyclic_interval.value() >= 1
    assert page.checksum.count() >= 5
    assert page.work_tabs.count() == 3
    assert page.script_edit is not None

    page._preset_edits[0].setText("AT+RST")
    page._preset_checks[0].setChecked(True)
    page._preset_edits[2].setText("STATUS?")
    page.cyclic_interval.setValue(250)
    page.persist_prefs()
    prefs = page._preset_edits[0].text(), page.cyclic_interval.value()
    assert prefs == ("AT+RST", 250)

    # cyclic start without an open port is rejected
    page.cyclic_check.setChecked(True)
    assert page.cyclic_check.isChecked() is False
    assert not page._cyclic_timer.isActive()

    # reload restores presets / interval / cycle flags
    page2 = SerialPage()
    assert page2._preset_edits[0].text() == "AT+RST"
    assert page2._preset_edits[2].text() == "STATUS?"
    assert page2._preset_checks[0].isChecked() is True
    assert page2.cyclic_interval.value() == 250
    page.shutdown()
    page.close()
    page2.shutdown()
    page2.close()


def test_serial_cyclic_tick_uses_checked_presets(qapp):
    from etools.ui.tools import SerialPage

    page = SerialPage()
    page._opened = True
    sent: list[str] = []
    page._send_payload = lambda text, **kw: sent.append(text) or True  # type: ignore[method-assign]
    page._preset_edits[0].setText("A")
    page._preset_edits[1].setText("B")
    page._preset_checks[0].setChecked(True)
    page._preset_checks[1].setChecked(True)
    page._on_cyclic_tick()
    page._on_cyclic_tick()
    page._on_cyclic_tick()
    assert sent == ["A", "B", "A"]

    # no checked presets → falls back to the main send box
    sent.clear()
    for check in page._preset_checks:
        check.setChecked(False)
    page.send_edit.setText("MAIN")
    page._on_cyclic_tick()
    assert sent == ["MAIN"]

    page._opened = False
    page._on_cyclic_tick()
    assert sent == ["MAIN"]  # no further sends after link drop
    page.shutdown()
    page.close()


def test_terminal_owns_sftp_panel(qapp):
    from etools.ui.tools import TerminalPage

    page = TerminalPage()
    assert page.sftp_panel is not None
    assert page.sftp_panel.parent() is not None
    keys = [s.key for s in page.toolbar_actions()]
    assert "list" in keys and "upload" in keys and "download" in keys
    page.shutdown()
    page.close()


def test_traffic_view_hex_and_parse():
    from etools.ui.widgets.traffic_view import format_hex, parse_hex_input

    assert parse_hex_input("DE AD BE EF") == bytes.fromhex("DEADBEEF")
    assert parse_hex_input("0xde,0xad") == b"\xde\xad"
    dump = format_hex(b"\x00\x41", base_offset=0)
    assert "00000000" in dump and "41" in dump


def test_rail_is_two_state_only(qapp):
    from etools.ui.shell import _RAIL_W_COLLAPSED, _RAIL_W_EXPANDED, ToolShell
    from etools.ui.tools import (
        EthernetPage,
        ProgramPage,
        SerialPage,
        TerminalPage,
    )

    pages = {
        "program": ProgramPage(),
        "serial": SerialPage(),
        "ethernet": EthernetPage(),
        "terminal": TerminalPage(),
    }
    providers = {k: p.toolbar_actions for k, p in pages.items()}
    shell = ToolShell(pages, providers)

    shell.set_rail_collapsed(False)
    assert shell._rail.width() == _RAIL_W_EXPANDED or shell._rail.maximumWidth() == _RAIL_W_EXPANDED
    # toggle sits in the icon column (not a detached header chip)
    lay = shell._rail.layout()
    widgets = [lay.itemAt(i).widget() for i in range(lay.count())]
    assert shell._collapse_btn in widgets
    # drag left → hide
    shell._on_splitter_moved(4, 0)
    assert shell._rail_collapsed is True
    assert shell._rail.maximumWidth() == _RAIL_W_COLLAPSED
    assert shell._collapse_btn.width() <= _RAIL_W_COLLAPSED
    # drag right → expand
    shell._on_splitter_moved(50, 0)
    assert shell._rail_collapsed is False
    assert shell._rail.maximumWidth() == _RAIL_W_EXPANDED
    # intermediate drag still snaps (never free width)
    shell._on_splitter_moved(40, 0)
    assert shell._rail.maximumWidth() == _RAIL_W_EXPANDED

    shell.shutdown()
    for p in pages.values():
        p.close()
    shell.close()


def test_left_context_default_fixed_but_draggable(qapp):
    from etools.ui.tools.base import _LEFT_MAX, _LEFT_MIN, ToolPage

    class _Page(ToolPage):
        tool_id = "t"

        def _build(self) -> None:
            self.ctx_group("ctx")
            self.main_group("main")
            self.set_left_width(260)

    page = _Page()
    left = page.splitter.widget(0)
    assert page._left_width == 260
    # soft bounds allow manual drag (not min==max pin)
    assert left.minimumWidth() <= _LEFT_MIN
    assert left.maximumWidth() >= _LEFT_MAX > _LEFT_MIN
    # user drag is accepted and remembered
    page._on_left_split_moved(360, 0)
    assert page._left_width == 360
    page._on_left_split_moved(50, 0)
    assert page._left_width == _LEFT_MIN
    page.close()


def test_ssh_host_key_errors():
    from etools.core.ssh_link import HostKeyMismatchError, MissingHostKeyError

    e = MissingHostKeyError("h", 22, "SHA256:x")
    assert e.fingerprint.startswith("SHA256:")
    m = HostKeyMismatchError("h", 2222, "SHA256:y")
    assert m.port == 2222


def test_program_left_column_can_be_dragged(qapp):
    from etools.ui.tools.base import _LEFT_MAX, _LEFT_MIN
    from etools.ui.tools.program_page import ProgramPage

    page = ProgramPage()
    page.resize(1080, 720)
    page.show()
    qapp.processEvents()
    # Wide tables used to pin the right pane, so the handle could not move.
    assert page.splitter.widget(1).minimumSizeHint().width() <= 360
    page.splitter.setSizes([400, 676])
    qapp.processEvents()
    assert page.splitter.sizes()[0] == 400
    page._on_left_split_moved(400, 0)
    assert page._left_width == 400
    page._on_left_split_moved(_LEFT_MIN - 20, 0)
    assert page._left_width == _LEFT_MIN
    page._on_left_split_moved(_LEFT_MAX + 40, 0)
    assert page._left_width == _LEFT_MAX
    page.close()


def test_program_tabs_match_their_panels(qapp):
    from etools.i18n import tr
    from etools.ui.tools.program_page import _TAB_SPEC, ProgramPage

    page = ProgramPage()
    panels = {
        "tabHex": page.hex_preview,
        "tabFlash": page.flash_panel,
        "tabTools": page.flash_tools,
        "tabDevices": page.device_manager,
        "tabRtt": page.rtt_panel,
        "tabSwo": page.swo_panel,
        "tabMonitor": page.variable_monitor,
        "tabDiag": page.diag_panel,
    }
    assert page.main_tabs.count() == len(_TAB_SPEC)
    for index, (obj_name, _icon, key) in enumerate(_TAB_SPEC):
        tab = page.main_tabs.widget(index)
        assert tab.objectName() == obj_name
        assert page.main_tabs.tabText(index) == tr(key)
        assert tab.layout().itemAt(0).widget() is panels[obj_name]
    page.close()


def test_shell_builds_and_switches(qapp):
    from etools.ui.shell import TOOL_ORDER, ToolShell
    from etools.ui.tools import (
        CanPage,
        EthernetPage,
        ProgramPage,
        ScriptPage,
        SerialPage,
        SftpPanel,
        TerminalPage,
    )

    program = ProgramPage()
    serial = SerialPage()
    ethernet = EthernetPage()
    can = CanPage()
    terminal = TerminalPage()
    script = ScriptPage()
    sftp = SftpPanel()
    terminal.ssh_link_changed.connect(sftp.set_ssh)

    pages = {
        "program": program,
        "serial": serial,
        "ethernet": ethernet,
        "can": can,
        "terminal": terminal,
        "script": script,
    }
    providers = {
        "program": program.toolbar_actions,
        "serial": serial.toolbar_actions,
        "ethernet": ethernet.toolbar_actions,
        "can": can.toolbar_actions,
        "terminal": lambda: list(terminal.toolbar_actions()) + list(sftp.toolbar_actions()),
        "script": script.toolbar_actions,
    }
    shell = ToolShell(pages, providers)
    assert shell.tool_keys == [k for k, _ in TOOL_ORDER if k in pages]
    assert set(shell.tool_buttons) == set(shell.tool_keys)
    for key in shell.tool_keys:
        assert key in shell.toolbars
        shell.set_current_tool(key)
        assert shell.current_tool == key
    # rail height scales with tool count (not hardcoded 4)
    n = len(shell.tool_buttons)
    assert shell._rail.maximumHeight() >= n * 48

    shell.shutdown()
    can.shutdown()
    for p in (program, serial, ethernet, can, terminal, script, sftp):
        p.close()
    shell.close()


def test_main_window_builds_with_shell(qapp):
    from etools.ui.main_window import MainWindow
    from etools.ui.shell import ToolShell

    w = MainWindow()
    assert isinstance(w.shell, ToolShell)
    assert w.probe_panel is not None
    assert w.flash_panel is not None
    assert w.log_panel is not None
    assert w.serial_page is not None
    assert w.terminal_page is not None
    assert w.program_page is not None
    w.close()


def test_task_manager_runs_parallel_tasks(qapp):
    import time

    from etools.ui.runtime import TaskManager

    manager = TaskManager()
    done = []
    manager.task_finished.connect(lambda task_id, result: done.append((task_id, result)))
    assert manager.start("a", lambda: (time.sleep(0.05), "a")[1])
    assert manager.start("b", lambda: (time.sleep(0.05), "b")[1])
    deadline = time.time() + 2
    while len(done) < 2 and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert sorted(done) == [("a", "a"), ("b", "b")]
    manager.shutdown()


def test_worker_invoke_matches_signature():
    """cancel_event is injected only for cancel-like params; never by TypeError-probing."""
    import threading

    from etools.ui.runtime import Worker

    seen = {}

    def no_args():
        return "plain"

    def with_cancel(cancel_event):
        seen["got"] = cancel_event
        return "cancel"

    def business_args(address, size):
        return address, size

    def raises_typeerror():
        raise TypeError("inner business error")

    w = Worker(no_args)
    assert w._invoke() == "plain"
    assert w._invoke() == "plain"  # no double-call retry

    w = Worker(with_cancel)
    assert w._invoke() == "cancel"
    assert isinstance(seen["got"], threading.Event)

    w = Worker(business_args)
    try:
        w._invoke()
    except TypeError as exc:
        assert "address" in str(exc)
    else:
        raise AssertionError("expected missing-arg TypeError, not silent injection")

    w = Worker(raises_typeerror)
    try:
        w._invoke()
    except TypeError as exc:
        assert "inner business error" in str(exc)
    else:
        raise AssertionError("TypeError must propagate")


def test_rtt_reader_ignores_a_stale_poll_thread(qapp):
    from etools.ui.widgets.rtt_panel import _RttReader

    reader = _RttReader()
    got: list[tuple[int, bytes]] = []
    stops: list[str] = []
    reader.raw_received.connect(lambda ch, data: got.append((ch, data)))
    reader.status.connect(stops.append)
    old = reader._generation
    reader._generation += 1  # a new session started after the old thread was abandoned
    reader._running = True
    reader._deliver(old, 0, b"stale")
    reader._on_poll_failed(old, "stale error")
    assert got == [] and stops == [] and reader.running
    reader._deliver(reader._generation, 0, b"fresh")
    assert got == [(0, b"fresh")]


def test_startup_update_finishes_on_gui_thread_and_can_repeat(qapp, monkeypatch):
    import threading
    import time

    from PySide6.QtCore import QObject

    from etools.core import updater
    from etools.ui.main_window import MainWindow

    gui = threading.get_ident()
    results = []
    calls = []

    class Host(QObject):
        _update_thread = None
        _check_updates = MainWindow._check_updates
        _finish_update_check = MainWindow._finish_update_check

        def _on_update_result(self, value):
            results.append((threading.get_ident(), value, self._update_thread))

    def lookup():
        calls.append(threading.get_ident())
        if len(calls) == 1:
            raise OSError("offline")
        return len(calls)

    monkeypatch.setattr(updater, "check_for_update", lookup)
    host = Host()
    for n in range(1, 21):
        host._check_updates(silent=True)
        first = host._update_thread
        assert first.wait(2000)
        # The finished event is still queued. A second click must not replace it.
        host._check_updates(silent=True)
        assert host._update_thread is first
        deadline = time.monotonic() + 2
        while len(results) < n and time.monotonic() < deadline:
            qapp.processEvents()
        assert results[-1] == (gui, None if n == 1 else n, None)
    assert len(calls) == len(results) == 20
    assert gui not in calls
