"""Flash session owned by the program tool, hosted by the main window."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from etools.core.models import ProbeInfo, ProgressInfo, ProgressStage, TargetInfo
from etools.i18n import tr
from etools.logger import get_logger
from etools.ui.kit import toast

log = get_logger("ui.program")


class ProgramController:
    """Probe scan, connect, and flash operations for the Program tool.

    The main window keeps thin wrappers so existing call sites and tests
    still reach these methods. Widget state stays on the window.
    """

    def __init__(self, host) -> None:
        self.host = host

    def _toolbar_open_firmware(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        from etools.core.models import FIRMWARE_EXTENSIONS

        path, _ = QFileDialog.getOpenFileName(self.host, tr("act.open"), "", FIRMWARE_EXTENSIONS)
        if not path:
            return
        self.host.flash_panel.fw_edit.setText(path)
        self.host.flash_panel.remember_firmware(path)
        self.host.hex_preview.load_file(path)
        self.host._goto_tab("Hex")
        self._log(tr("log.firmware_opened", name=Path(path).name))

    def _toolbar_program(self) -> None:
        path = self._firmware_to_program()
        if not path:
            self._toolbar_open_firmware()
            path = self._firmware_to_program()
            if not path:
                return
        self._start_program(path, self.host.flash_panel.verify_check.isChecked())

    def _toolbar_erase(self) -> None:
        ret = QMessageBox.warning(
            self.host,
            tr("confirm.erase_all_title"),
            tr("confirm.erase_all_text"),
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if ret == QMessageBox.StandardButton.Ok:
            self._start_erase()

    def _toolbar_verify(self) -> None:
        path = self._firmware_to_program()
        if path:
            self._start_verify(path)

    def _toolbar_reset(self) -> None:
        self._start_reset()

    def _toolbar_read_chip(self) -> None:
        self.host._goto_tab("Hex")
        addr = int(self.host.hex_preview.addr_spin.value())
        size = self.host.hex_preview._read_size_bytes()
        self._start_read_chip(addr, size)

    def _wire(self) -> None:
        self.host.probe_panel.connect_requested.connect(self._start_connect)
        self.host.probe_panel.disconnect_requested.connect(self._do_disconnect)

        self.host.flash_panel.program_requested.connect(self._start_program)
        self.host.flash_panel.erase_requested.connect(self._start_erase)
        self.host.flash_panel.erase_range_requested.connect(self._start_erase_range)
        self.host.flash_panel.read_requested.connect(self._start_read)
        self.host.flash_panel.verify_requested.connect(self._start_verify)
        self.host.flash_panel.reset_requested.connect(self._start_reset)

        self.host.target_info_panel.refresh_btn.clicked.connect(self._start_refresh_info)

        self.host.hex_preview.read_chip_requested.connect(self._start_read_chip)
        self.host.hex_preview.fill_requested.connect(self._start_fill_ram)
        self.host.flash_panel.fw_edit.textChanged.connect(self._on_firmware_path_changed)
        self.host.device_manager.catalog_changed.connect(self._on_catalog_changed)

    def _hotplug_tick(self) -> None:
        if self.host._runner.busy:
            return
        # A live session owns the probe. Enumerating USB now only risks
        # disturbing it, and the list cannot change what we are connected to.
        if self.host.driver.connected:
            return
        self.host._start_scan(silent=True)

    def _on_progress_info(self, info: ProgressInfo) -> None:
        text = info.message or info.stage.value
        extra = info.format_bytes
        if extra:
            text = f"{text}  ({extra})"
        if info.stage != ProgressStage.IDLE and not info.is_error:
            self._log(text, False)

        flash_stages = (
            ProgressStage.PROGRAM,
            ProgressStage.ERASE,
            ProgressStage.READ,
            ProgressStage.VERIFY,
            ProgressStage.CONNECT,
        )
        if info.stage == ProgressStage.DONE:
            self._show_progress(100, text)
        elif info.is_error or info.stage == ProgressStage.ERROR:
            self._hide_progress()
        elif info.stage in flash_stages:
            if info.indeterminate:
                self.host.progress.setRange(0, 0)
                self.host.progress_label.setText(text)
                self.host.progress_label.show()
                self.host.progress.show()
            else:
                self._show_progress(info.percent, text)

    def _show_progress(self, percent: int, label: str = "") -> None:
        self.host.progress.setRange(0, 100)
        self.host.progress.setValue(max(0, min(100, percent)))
        self.host.progress.show()
        if label:
            self.host.progress_label.setText(label)
            self.host.progress_label.show()
        else:
            self.host.progress_label.hide()

    def _hide_progress(self) -> None:
        self.host.progress.setRange(0, 100)
        self.host.progress.setValue(0)
        self.host.progress_label.hide()
        self.host.progress.show()

    def _notify(self, title: str, text: str, *, error: bool = False) -> None:
        if error:
            QMessageBox.warning(self.host, title, text)
        else:
            QMessageBox.information(self.host, title, text)

    def _hint(self, text: str) -> None:
        """Log and show a routine result without a dialog."""
        self._log(text)
        self._show_progress(100, text)
        toast(text)

    def _firmware_to_program(self, fallback: str = "") -> str:
        """Program the firmware tab on screen, otherwise the path field."""
        current = self.host.hex_preview.current_firmware_path()
        chosen = current or (fallback or self.host.flash_panel.firmware_path()).strip()
        if current and self.host.flash_panel.firmware_path() != current:
            edit = self.host.flash_panel.fw_edit
            edit.blockSignals(True)
            edit.setText(current)
            edit.blockSignals(False)
            self.host.flash_panel.remember_firmware(current)
            self.host.flash_panel._update_fw_info()
        return chosen

    def _log(self, message: str, is_error: bool = False) -> None:
        self.host.log_panel.append(message, is_error)
        if is_error:
            log.error(message)
        else:
            log.info(message)

    def _set_status(self, text: str, kind: str = "warn") -> None:
        obj = {"ok": "statusOk", "err": "statusErr", "warn": "statusWarn"}.get(kind, "statusWarn")
        self.host.conn_badge.setText(text)
        self.host.conn_badge.setObjectName(obj)
        st = self.host.conn_badge.style()
        st.unpolish(self.host.conn_badge)
        st.polish(self.host.conn_badge)

    def _run_async(self, fn, on_ok, on_err=None, *, quiet_busy: bool = False) -> bool:
        if self.host.workflow_active:
            return False

        def ok(result) -> None:
            self._set_busy(False)
            on_ok(result)

        def err(msg: str) -> None:
            self._set_busy(False)
            if not quiet_busy:
                self._log(msg, True)
            self._hide_progress()
            if on_err:
                on_err(msg)

        if not self.host._runner.start(fn, ok, err):
            return False
        if not quiet_busy:
            self._set_busy(True)
        return True

    def _set_busy(self, busy: bool) -> None:
        self.host.flash_panel.set_busy(busy)
        for key, action in getattr(self.host, "_flash_menu_actions", {}).items():
            action.setEnabled(getattr(self.host.flash_panel, key + "_btn").isEnabled())

    def _start_scan(self, silent: bool = False) -> None:
        if self.host._runner.busy:
            return
        if not silent:
            self._log(tr("log.scan_probes"))
            self.host.probe_panel.set_scanning_hint(True)

        def on_ok(probes) -> None:
            probes = probes or []
            ids = tuple(p.unique_id for p in probes)
            if ids != self.host._last_probe_ids:
                self.host._last_probe_ids = ids
                if probes:
                    self._log(tr("log.probe_list", n=len(probes)))
                else:
                    if not silent:
                        self._log(tr("log.probe_none"), True)
            self.host.probe_panel.set_probes(probes)

        def on_err(msg: str) -> None:
            self.host.probe_panel.set_probes([])
            if not silent:
                self._log(tr("log.probe_scan_err", err=msg), True)

        self._run_async(self.host.service.scan_probes, on_ok, on_err, quiet_busy=silent)

    #: A connect click can land while a background scan holds the runner.
    #: Wait for it (150 ms steps) instead of dropping the click and leaving the
    #: panel stuck on "connecting".
    CONNECT_WAIT_STEPS = 80

    def _start_connect(
        self,
        probe: ProbeInfo,
        target: TargetInfo,
        on_done: Callable[[bool, str], None] | None = None,
        _waited: int = 0,
    ) -> None:
        """Connect on a worker. ``on_done(ok, message)`` fires on the GUI thread."""
        if getattr(self.host, "_close_approved", False):
            if on_done:
                on_done(False, tr("connection.closing"))
            return
        if not _waited and self.host.probe_panel.connecting:
            if on_done:
                on_done(False, tr("log.connect_busy"))
            return
        bound = self.host.probe_panel.bound_uid
        if bound and probe.unique_id != bound:
            message = tr("usb.changed")
            self._log(message, True)
            if on_done:
                on_done(False, message)
            return
        if _waited == 0:
            self._log(
                tr(
                    "log.connecting",
                    probe=probe.display_name,
                    target=target.target_override,
                )
            )
            self.host.probe_panel.set_connecting()
            self._set_status(tr("status.probe_connecting"), "warn")
            self._show_progress(0, tr("status.probe_connecting"))
        if self.host._runner.busy and _waited < self.CONNECT_WAIT_STEPS:
            QTimer.singleShot(
                150, self.host, lambda: self._start_connect(probe, target, on_done, _waited + 1)
            )
            return

        def finish(ok: bool, message: str) -> None:
            if on_done is not None:
                on_done(ok, message)

        def on_ok(result) -> None:
            if result.ok:
                self.host.probe_panel.set_connected(True, result.detail or result.message)
                self.host.flash_panel.set_ops_enabled(True)
                self.host.hex_preview.set_chip_read_enabled(True)
                self.host.rtt_panel.set_connected(True)
                self.host.swo_panel.set_connected(True)
                self.host.variable_monitor.set_connected(True)
                self._tools_connected(True)
                details_for_flash = getattr(result, "data", None)
                if details_for_flash is not None and getattr(details_for_flash, "flash_size", 0):
                    self.host.hex_preview._flash_size_hint = int(details_for_flash.flash_size)
                else:
                    self.host.hex_preview._flash_size_hint = 0
                self._set_status(tr("log.connected", target=target.target_override), "ok")
                self._log(result.message)
                details = getattr(result, "data", None)
                if details is not None:
                    self.host.target_info_panel.apply(details)
                else:
                    self._start_refresh_info()
                self._auto_preview_chip(details)
                finish(True, result.message)
            else:
                from etools.core.probe_errors import ProbeTargetAbsent

                absent = isinstance(getattr(result, "error", None), ProbeTargetAbsent)
                if absent:
                    self.host.probe_panel.set_target_absent(result.message)
                else:
                    self.host.probe_panel.set_error(result.message)
                self.host.flash_panel.set_ops_enabled(False)
                self.host.hex_preview.set_chip_read_enabled(False)
                self.host.target_info_panel.clear()
                self._tools_connected(False)
                self._set_status(
                    result.message if absent else tr("status.failed"),
                    "warn" if absent else "err",
                )
                self._log(result.message, not absent)
                self._hint_serial_lines()
                self._hide_progress()
                finish(False, result.message)

        def on_err(msg: str) -> None:
            self.host.probe_panel.set_error(msg)
            self.host.flash_panel.set_ops_enabled(False)
            self.host.hex_preview.set_chip_read_enabled(False)
            self.host.target_info_panel.clear()
            self._tools_connected(False)
            self._set_status(tr("status.failed"), "err")
            finish(False, msg)

        def connect():
            if bound:
                probes = self.host.service.scan_probes()
                matches = [p for p in probes if bound.lower() in p.unique_id.lower()]
                if len(matches) != 1 or matches[0].unique_id != bound:
                    raise RuntimeError(tr("usb.changed"))
            return self.host.service.connect(probe, target)

        if not self._run_async(connect, on_ok, on_err):
            self._log(tr("log.connect_busy"), True)
            on_err(tr("log.connect_busy"))

    def _hint_serial_lines(self) -> None:
        """Point at DTR/RTS when a serial port is open while the probe fails.

        Many boards wire those lines to NRST or BOOT0, so an open port can hold
        the chip in reset or in the bootloader and the probe cannot attach.
        """
        page = getattr(self.host, "serial_page", None)
        link = getattr(page, "_link", None)
        if link is None or not getattr(link, "is_open", False):
            return
        settings = link.settings
        if settings.get("dtr") or settings.get("rts"):
            self._log(tr("log.connect_serial_lines", port=settings.get("port", "")), True)

    def _tools_connected(self, connected: bool) -> None:
        page = getattr(self.host, "program_page", None)
        tools = getattr(page, "flash_tools", None)
        if tools is not None:
            tools.set_connected(connected)

    def _auto_preview_chip(self, details: object | None) -> None:
        addr = 0x0800_0000
        size = 0x1000
        if details is not None:
            base = int(getattr(details, "flash_base", 0) or 0)
            flash_size = int(getattr(details, "flash_size", 0) or 0)
            if base:
                addr = base
            if flash_size:
                size = min(0x1000, flash_size)
        try:
            self.host.hex_preview.addr_spin.setValue(addr)
            self.host.hex_preview.size_spin.setValue(size)
        except Exception:
            log.debug("sync hex spins failed", exc_info=True)
        self._log(tr("log.hex_loading", addr=f"{addr:08X}", size=f"{size:,}"))
        self._start_read_chip(addr, size)

    def _do_disconnect(self) -> None:
        try:
            self.host.service.disconnect()
        except Exception as exc:
            self._log(tr("log.disconnect_err", err=str(exc)), True)
        self.host.probe_panel.set_connected(False)
        self.host.flash_panel.set_ops_enabled(False)
        self.host.hex_preview.set_chip_read_enabled(False)
        self.host.rtt_panel.set_connected(False)
        self.host.swo_panel.set_connected(False)
        self.host.variable_monitor.set_connected(False)
        self.host.target_info_panel.clear()
        self._tools_connected(False)
        self._set_status(tr("status.disconnected"), "warn")
        self._hide_progress()
        self._log(tr("log.disconnected"))

    def _on_catalog_changed(self) -> None:
        self.host.probe_panel.reload_targets()
        self._log(tr("log.devices_updated"))

    def _on_firmware_path_changed(self, path: str) -> None:
        path = path.strip()
        if not path or not Path(path).is_file():
            return
        try:
            self.host.hex_preview.load_file(path)
            if Path(path).suffix.lower() in {".elf", ".axf", ".alf"}:
                self.host.variable_monitor.load_path(path)
            self._log(tr("log.hex_loaded", name=Path(path).name))
        except Exception:
            log.exception("hex preview load")

    def _start_read_chip(self, addr: int, size: int) -> None:
        self._show_progress(0, tr("log.chip_read", addr=f"0x{addr:08X}"))

        def work():
            data = self.host.service.read_memory_bytes(addr, size)
            return addr, data

        def on_ok(result) -> None:
            a, data = result
            self.host.hex_preview.load_bytes(a, data, source=None)
            done = tr("op.read_ok_text", size=f"{len(data):,}")
            self._hint(done)

        def on_err(msg: str) -> None:
            self._log(msg, True)
            self._hide_progress()
            self._notify(tr("op.read_fail"), msg, error=True)

        self._run_async(work, on_ok, on_err)

    def _start_program(self, path: str, verify: bool = True) -> None:
        path = self._firmware_to_program(path)
        if not path:
            return
        self._show_progress(0, tr("log.programming"))
        name = Path(path).name

        def on_ok(result) -> None:
            self._set_busy(False)
            self._log(result.message, not result.ok)
            if result.ok:
                self._show_progress(100, tr("op.program_ok"))
                self._notify(tr("op.program_ok"), tr("op.program_ok_text", name=name))
            else:
                self._hide_progress()
                self._notify(
                    tr("op.program_fail"),
                    result.message or tr("op.program_fail"),
                    error=True,
                )

        def on_err(msg: str) -> None:
            self._set_busy(False)
            self._log(msg, True)
            self._hide_progress()
            self._notify(tr("op.program_fail"), msg, error=True)

        incremental = bool(getattr(self.host.flash_panel, "incremental", False))

        def work():
            if incremental:
                return self.host.service.program_file(path, verify=verify, incremental=True)
            return self.host.service.program_file(path, verify=verify)

        if not self._run_async(work, on_ok, on_err):
            self._log(tr("log.busy"), True)

    # -- host API for the flash tool panels (option bytes, production, …) --

    @property
    def service(self):
        return self.host.service

    @property
    def connected(self) -> bool:
        return bool(self.host.service.connected)

    def run_job(self, fn, on_ok, on_err=None) -> bool:
        started = self._run_async(fn, on_ok, on_err)
        if not started:
            self._log(tr("log.busy"), True)
        return started

    def log(self, message: str, is_error: bool = False) -> None:
        self._log(message, is_error)

    def progress(self, percent: int, label: str = "") -> None:
        if percent < 0:
            self._hide_progress()
        else:
            self._show_progress(percent, label)

    def firmware_path(self) -> str:
        return self._firmware_to_program()

    def use_firmware(self, path: str) -> None:
        """Make ``path`` the firmware of the Flash tab."""
        self.host.flash_panel.fw_edit.setText(path)
        self.host.flash_panel.remember_firmware(path)
        self._log(tr("log.firmware_opened", name=Path(path).name))

    def refresh_target(self) -> None:
        """Re-read target details after the session was re-opened."""
        self._start_refresh_info()

    def mark_disconnected(self) -> None:
        self._do_disconnect()

    def stop_debug_views(self) -> None:
        """Stop RTT / SWO / variable sampling before the session may be re-opened.

        They hold the current pyOCD session; an option-byte reload replaces it
        and their readers would otherwise fail on the closed one.
        """
        page = self.host.program_page
        streaming = page.rtt_panel._reader.running or page.swo_panel._reader.running
        connected = self.connected
        for panel in (page.rtt_panel, page.swo_panel, page.variable_monitor):
            panel.set_connected(False)
            panel.set_connected(connected)
        if streaming:
            self._log(tr("log.debug_views_stopped"))

    def _start_erase(self) -> None:
        self._show_progress(0, tr("log.erasing"))
        address, size = self._memory_window()

        def on_ok(result) -> None:
            self._finish_erase(result, address, size)

        def on_err(msg: str) -> None:
            self._set_busy(False)
            self._log(msg, True)
            self._hide_progress()
            self._notify(tr("op.erase_fail"), msg, error=True)

        self._run_async(self.host.service.erase_all, on_ok, on_err)

    def _start_erase_range(self, address: int, size: int) -> None:
        self._show_progress(0, tr("log.erasing_range"))

        def on_ok(result) -> None:
            self._finish_erase(result, address, size)

        def on_err(msg: str) -> None:
            self._set_busy(False)
            self._log(msg, True)
            self._hide_progress()
            self._notify(tr("op.erase_fail"), msg, error=True)

        self._run_async(lambda: self.host.service.erase_range(address, size), on_ok, on_err)

    def _memory_window(self) -> tuple[int, int]:
        addr = int(self.host.hex_preview.addr_spin.value())
        size = int(self.host.hex_preview.size_spin.value())
        return addr, max(1, min(size, 256 * 1024))

    def _finish_erase(self, result, address: int, size: int) -> None:
        self._set_busy(False)
        self._log(result.message, not result.ok)
        if not result.ok:
            self._hide_progress()
            self._notify(tr("op.erase_fail"), result.message or tr("op.erase_fail"), error=True)
            return
        self._show_progress(100, tr("log.erase_done"))
        self.host._goto_tab("Hex")
        self._reload_erased_memory(int(address), int(size))

    def _reload_erased_memory(self, address: int, size: int) -> None:
        size = max(1, min(int(size), 256 * 1024))

        def work():
            data = self.host.service.read_memory_bytes(address, size, fresh=True)
            return address, data

        def on_ok(result) -> None:
            addr, data = result
            self.host.hex_preview.load_bytes(addr, data, source=tr("log.erase_done"))
            self._show_progress(100, tr("log.erase_done"))
            QMessageBox.information(
                self.host, tr("log.erase_done"), tr("log.erase_done_text")
            )

        def on_err(msg: str) -> None:
            QMessageBox.warning(
                self.host,
                tr("log.erase_done"),
                tr("log.erase_refresh_failed", err=msg),
            )

        if not self._run_async(work, on_ok, on_err):
            self._log(tr("log.busy"), True)

    def _start_read(self, address: int, size: int, out_path: str) -> None:
        self._show_progress(0, tr("log.reading"))

        def on_ok(result) -> None:
            self._set_busy(False)
            self._log(result.message, not result.ok)
            self._hide_progress()
            if result.ok:
                self._notify(tr("op.save_ok"), tr("op.read_saved", path=out_path))
            else:
                self._notify(tr("op.read_fail"), result.message or tr("op.read_fail"), error=True)

        def on_err(msg: str) -> None:
            self._set_busy(False)
            self._log(msg, True)
            self._hide_progress()
            self._notify(tr("op.read_fail"), msg, error=True)

        self._run_async(
            lambda: self.host.service.read_flash(address, size, out_path), on_ok, on_err
        )

    def _start_verify(self, path: str) -> None:
        path = self._firmware_to_program(path)
        if not path:
            return
        self._show_progress(0, tr("log.verifying"))
        name = Path(path).name

        def on_ok(result) -> None:
            self._set_busy(False)
            if result.ok:
                self._hint(result.message or tr("op.verify_ok_text", name=name))
            else:
                self._log(result.message, True)
                self._hide_progress()
                self._notify(
                    tr("op.verify_fail"),
                    result.message or tr("op.verify_fail"),
                    error=True,
                )

        def on_err(msg: str) -> None:
            self._set_busy(False)
            self._log(msg, True)
            self._hide_progress()
            self._notify(tr("op.verify_fail"), msg, error=True)

        self._run_async(lambda: self.host.service.verify_file(path), on_ok, on_err)

    def _start_reset(self) -> None:
        def on_ok(result) -> None:
            self._set_busy(False)
            self._log(result.message, not result.ok)

        def on_err(msg: str) -> None:
            self._set_busy(False)
            self._log(msg, True)

        self._run_async(lambda: self.host.service.reset_target(halt=False), on_ok, on_err)

    def _start_refresh_info(self) -> None:
        def on_ok(details) -> None:
            self.host.target_info_panel.apply(details)

        def on_err(msg: str) -> None:
            self._log(msg, True)

        self._run_async(self.host.service.target_details, on_ok, on_err, quiet_busy=True)

    def _start_fill_ram(self, addr: int, size: int, value: int) -> None:
        self._show_progress(0, tr("log.filling"))

        def on_ok(result) -> None:
            self._set_busy(False)
            if result.ok:
                self._hint(result.message or tr("op.fill_ok"))
            else:
                self._log(result.message, True)
                self._hide_progress()
                self._notify(tr("op.fill_fail"), result.message or tr("op.fill_fail"), error=True)

        def on_err(msg: str) -> None:
            self._set_busy(False)
            self._log(msg, True)
            self._hide_progress()
            self._notify(tr("op.fill_fail"), msg, error=True)

        self._run_async(lambda: self.host.service.fill_memory(addr, size, value), on_ok, on_err)
