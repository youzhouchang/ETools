"""UI choices survive a restart."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit, QSpinBox  # noqa: E402


@pytest.fixture
def cfg_dir(tmp_path, monkeypatch):
    from etools import config

    monkeypatch.setattr(config, "get_config_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "get_log_dir", lambda: tmp_path / "logs")
    monkeypatch.setattr(config, "_config", None)
    return tmp_path


def _restart() -> None:
    """Forget the in-memory config so the next read comes from disk."""
    from etools import config
    from etools.ui import persist

    persist.flush()
    config._config = None


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_bind_state_round_trip(cfg_dir):
    from etools.ui import persist

    _app()

    def build():
        check, combo, spin, edit = QCheckBox(), QComboBox(), QSpinBox(), QLineEdit()
        combo.addItem("A", "a")
        combo.addItem("B", "b")
        spin.setRange(0, 100)
        persist.bind_state("t", check=check, combo=combo, spin=spin, edit=edit)
        return check, combo, spin, edit

    check, combo, spin, edit = build()
    check.setChecked(True)
    combo.setCurrentIndex(1)
    spin.setValue(42)
    edit.setText("hello")
    _restart()

    saved = json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))
    assert saved["extra"]["ui"]["t"] == {"check": True, "combo": "b", "spin": 42, "edit": "hello"}

    check, combo, spin, edit = build()
    assert check.isChecked()
    assert combo.currentData() == "b"
    assert spin.value() == 42
    assert edit.text() == "hello"


def test_bind_state_ignores_stale_values(cfg_dir):
    from etools.ui import persist

    _app()
    persist.store_value("t", "combo", "gone")
    persist.store_value("t", "spin", 10**9)
    combo, spin = QComboBox(), QSpinBox()
    combo.addItem("A", "a")
    spin.setRange(0, 100)
    persist.bind_state("t", combo=combo, spin=spin)
    assert combo.currentData() == "a"
    assert spin.value() == 100


def test_secrets_are_never_stored(cfg_dir):
    from etools.ui import persist

    _app()
    persist.store_value("t", "password", "hunter2")
    persist.store_value("t", "api_token", "x")
    assert persist.load_value("t", "password") is None
    assert persist.load_value("t", "api_token") is None


def test_writes_are_coalesced(cfg_dir):
    from etools import config
    from etools.ui import persist

    _app()
    persist.store_value("t", "n", 1)
    assert not (cfg_dir / "config.json").exists()  # still pending
    persist.store_value("t", "n", 2)
    persist.flush()
    assert json.loads((cfg_dir / "config.json").read_text(encoding="utf-8"))["extra"]["ui"][
        "t"
    ] == {"n": 2}
    config._config = None


def test_tool_prefs_are_coalesced_but_flushed(cfg_dir):
    from etools.ui.tool_prefs import load_tool_prefs, save_tool_prefs

    _app()
    save_tool_prefs("serial", {"baud": "9600"})
    assert load_tool_prefs("serial")["baud"] == "9600"
    _restart()
    assert load_tool_prefs("serial")["baud"] == "9600"


@pytest.fixture
def main_window(cfg_dir, monkeypatch):
    app = _app()
    from etools.config import AppConfig
    from etools.core.pyocd_driver import PyOCDDriver
    from etools.ui.main_window import MainWindow

    monkeypatch.setattr(PyOCDDriver, "discover", lambda self: [])
    monkeypatch.setattr(MainWindow, "_start_scan", lambda self, silent=False: None)
    monkeypatch.setattr(MainWindow, "_schedule_startup_update_check", lambda self: None)
    made: list[MainWindow] = []

    def make() -> MainWindow:
        from etools import config

        if config._config is None:
            config._config = AppConfig(auto_probe_scan=False).load()
            config._config.auto_probe_scan = False
        window = MainWindow()
        made.append(window)
        return window

    yield make
    for window in made:
        window.mcp_service.shutdown()
        window.close()
    app.processEvents()


def _close(window) -> None:
    window.mcp_service.shutdown()
    window.close()
    QApplication.instance().processEvents()
    _restart()


def test_settings_survive_restart(main_window):
    first = main_window()
    program = first.program_page
    probe = program.probe_panel
    probe.protocol_combo.setCurrentIndex(probe.protocol_combo.findData("jtag"))
    probe.freq_spin.setValue(4321)
    idx = probe.target_combo.findData("stm32f429xi")
    assert idx >= 0
    probe.target_combo.setCurrentIndex(idx)
    program.flash_panel.verify_check.setChecked(not program.flash_panel.verify_check.isChecked())
    verify = program.flash_panel.verify_check.isChecked()
    program.flash_panel.incremental_check.setChecked(True)
    first.serial_page.traffic.wrap_check.setChecked(True)
    first.serial_page.traffic.ts_check.setChecked(False)
    first.serial_page.local_echo.setChecked(False)
    first.serial_page.xfer_proto.setCurrentIndex(first.serial_page.xfer_proto.findData("xmodem"))
    first.mcp_page.client_combo.setCurrentIndex(1)
    first.mcp_page.allow_control.setChecked(True)
    first.mcp_page.port.setValue(40123)
    program.variable_monitor.interval_spin.setValue(250)
    program.variable_monitor.mode_combo.setCurrentIndex(
        program.variable_monitor.mode_combo.findData("rtt")
    )
    program.diag_panel.halt_check.setChecked(True)
    first.shell.set_current_tool("serial")
    _close(first)

    second = main_window()
    probe = second.program_page.probe_panel
    assert probe.protocol_combo.currentData() == "jtag"
    assert probe.freq_spin.value() == 4321
    assert probe.target_combo.currentData() == "stm32f429xi"
    assert second.program_page.flash_panel.verify_check.isChecked() == verify
    assert second.program_page.flash_panel.incremental_check.isChecked()
    assert second.serial_page.traffic.wrap_check.isChecked()
    assert not second.serial_page.traffic.ts_check.isChecked()
    assert not second.serial_page.local_echo.isChecked()
    assert second.serial_page.xfer_proto.currentData() == "xmodem"
    assert second.mcp_page.client_combo.currentIndex() == 1
    # Control permission is deliberately session-only.
    assert not second.mcp_page.allow_control.isChecked()
    assert not second.mcp_page.allow_dangerous.isChecked()
    assert second.mcp_page.port.value() == 40123
    assert second.program_page.variable_monitor.interval_spin.value() == 250
    assert second.program_page.variable_monitor.mode_combo.currentData() == "rtt"
    assert second.program_page.diag_panel.halt_check.isChecked()
    assert second.shell.current_tool == "serial"


def test_other_tool_prefs_survive_restart(main_window):
    first = main_window()
    uboot = first.program_page.flash_tools.uart_boot
    uboot.erase_check.setChecked(False)
    uboot.reset_invert.setChecked(True)
    prod = first.program_page.flash_tools.production
    prod.run_check.setChecked(False)
    prod.sn_prefix.setText("SN-")
    _close(first)

    second = main_window()
    uboot = second.program_page.flash_tools.uart_boot
    assert not uboot.erase_check.isChecked()
    assert uboot.reset_invert.isChecked()
    prod = second.program_page.flash_tools.production
    assert not prod.run_check.isChecked()
    assert prod.sn_prefix.text() == "SN-"


def test_remembered_passwords_come_back_only_when_ticked(main_window, cfg_dir):
    first = main_window()
    term, mqtt = first.terminal_page, first.mqtt_page
    term.host.setText("10.1.2.3")
    term.user.setText("root")
    term.port.setText("22")
    term.password.setText("ssh-pw")
    term.remember_pass.setChecked(True)
    mqtt.host.setText("broker.local")
    mqtt.user.setText("dev")
    mqtt.password.setText("mqtt-pw")  # box left clear: must not be stored
    term.persist_prefs()
    mqtt.persist_prefs()
    _close(first)

    assert "ssh-pw" not in (cfg_dir / "config.json").read_text(encoding="utf-8")
    second = main_window()
    assert second.terminal_page.remember_pass.isChecked()
    assert second.terminal_page.password.text() == "ssh-pw"
    assert not second.mqtt_page.remember_pass.isChecked()
    assert second.mqtt_page.password.text() == ""
    second.terminal_page.remember_pass.setChecked(False)
    _close(second)

    third = main_window()
    assert third.terminal_page.password.text() == ""


def test_plain_page_options_are_saved_without_connecting(main_window):
    first = main_window()
    first.mqtt_page.sub_topic.setText("a/b")
    first.mqtt_page.sub_topic.editingFinished.emit()
    first.can_page.fd_check.setChecked(True)
    _close(first)

    second = main_window()
    assert second.mqtt_page.sub_topic.text() == "a/b"
    assert second.can_page.fd_check.isChecked()


def test_editable_combo_text_is_saved(cfg_dir):
    from etools.ui import persist

    _app()
    box = QComboBox()
    box.setEditable(True)
    box.addItem("A")
    persist.bind_state("t", port=box)
    box.setEditText("/dev/custom")
    persist.flush()
    from etools import config

    config._config = None
    again = QComboBox()
    again.setEditable(True)
    again.addItem("A")
    persist.bind_state("t", port=again)
    assert again.currentText() == "/dev/custom"
