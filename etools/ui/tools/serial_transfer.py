"""Serial page: raw file send and YMODEM/XMODEM transfers."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QComboBox, QProgressBar, QPushButton

from etools.i18n import tr


class SerialTransferMixin:
    """File transfer controls and workers for SerialPage."""

    @property
    def _transferring(self) -> bool:
        runner = getattr(self, "_runner", None)
        return bool(runner and runner.busy)

    def _build_transfer_controls(self) -> None:
        """Protocol pickers, send/receive buttons, and the progress row."""
        self.xfer_proto = QComboBox()
        self.xfer_proto.setFixedHeight(28)
        for pid, label in (
            ("ymodem", "YMODEM"),
            ("xmodem", "XMODEM"),
            ("zmodem", "ZMODEM"),
            ("raw", "Raw"),
        ):
            self.xfer_proto.addItem(label, pid)
        self.xfer_proto.setToolTip(tr("serial.xfer_proto_tip"))
        self.xfer_proto.currentIndexChanged.connect(lambda _i: self._relabel_xfer_buttons())
        self.xmode_combo = QComboBox()
        self.xmode_combo.setFixedHeight(28)
        self.xmode_combo.addItem(tr("serial.xmode_crc"), "crc")
        self.xmode_combo.addItem(tr("serial.xmode_checksum"), "checksum")
        self.xmode_combo.setToolTip(tr("serial.xmode_tip"))
        self.ymodem_btn = QPushButton(tr("serial.ymodem_send"))
        self.ymodem_btn.setObjectName("ghost")
        self.ymodem_btn.setFixedHeight(28)
        self.ymodem_btn.setMinimumWidth(80)
        self.ymodem_btn.setEnabled(False)
        self.ymodem_btn.setToolTip(tr("serial.ymodem_tip"))
        self.ymodem_recv_btn = QPushButton(tr("serial.ymodem_recv"))
        self.ymodem_recv_btn.setObjectName("ghost")
        self.ymodem_recv_btn.setFixedHeight(28)
        self.ymodem_recv_btn.setMinimumWidth(80)
        self.ymodem_recv_btn.setEnabled(False)
        self.ymodem_recv_btn.setToolTip(tr("serial.ymodem_recv_tip"))
        self.xfer_progress = QProgressBar()
        self.xfer_progress.setFixedHeight(18)
        self.xfer_progress.setRange(0, 100)
        self.xfer_progress.setValue(0)
        self.xfer_progress.setVisible(False)
        self.xfer_cancel_btn = QPushButton(tr("serial.xfer_cancel"))
        self.xfer_cancel_btn.setObjectName("ghost")
        self.xfer_cancel_btn.setFixedHeight(18)
        self.xfer_cancel_btn.setVisible(False)

    def _xfer_mode(self) -> str:
        return "checksum" if self.xmode_combo.currentData() == "checksum" else "crc"

    def _relabel_xfer_buttons(self) -> None:
        """Send/Recv labels follow the selected protocol."""
        proto = str(self.xfer_proto.currentData() or "ymodem")
        name = {
            "ymodem": "YMODEM",
            "xmodem": "XMODEM",
            "zmodem": "ZMODEM",
            "raw": "RAW",
        }.get(proto, proto.upper())
        self.ymodem_btn.setText(tr("serial.xfer_send", proto=name))
        self.ymodem_btn.setToolTip(tr("serial.xfer_send_tip", proto=name))
        self.ymodem_recv_btn.setText(tr("serial.xfer_recv", proto=name))
        self.ymodem_recv_btn.setToolTip(tr("serial.xfer_recv_tip", proto=name))

    def _show_xfer_progress(self, on: bool) -> None:
        self.xfer_progress.setVisible(on)
        self.xfer_cancel_btn.setVisible(on)
        if not on:
            self.xfer_progress.setValue(0)
        self._xfer_cancel = False

    def _cancel_transfer(self) -> None:
        self._xfer_cancel = True

    def _on_xfer_progress(self, done: int, total: int) -> None:
        if not self._transferring:
            return
        if total > 0:
            self.xfer_progress.setMaximum(max(1, total))
            self.xfer_progress.setValue(min(done, total))
            self.xfer_progress.setFormat("%v / %m B")
        else:
            self.xfer_progress.setMaximum(0)

    def _run_transfer(
        self, label: str, work, on_result: Callable[[bool, str], None] | None = None
    ) -> None:
        if self.writer.pending:
            self.traffic.append_status(tr("usb.drain"))
            if on_result:
                on_result(False, tr("usb.drain"))
            return
        if not self._opened or self._transferring:
            if on_result:
                on_result(False, "serial port is closed or busy")
            return
        self._stop_cyclic()
        if self._script_running:
            self._on_script_stop()
        self._reconfig_timer.stop()
        link = self._link
        link.begin_transfer()
        self._show_xfer_progress(True)
        self._set_send_enabled(False)
        controls = (
            self.baud, self.xfer_proto, self.xmode_combo, self.cyclic_check,
            self.script_run, self.dtr, self.rts,
        )
        for widget in controls:
            widget.setEnabled(False)

        def finish() -> None:
            link.end_transfer()
            self._show_xfer_progress(False)
            self._set_send_enabled(self._opened)
            for widget in controls:
                widget.setEnabled(True)
            self._update_connection_note()

        def on_ok(result) -> None:
            finish()
            if getattr(result, "ok", False):
                extra = getattr(result, "filename", "") or ""
                self.traffic.append_status(
                    tr(
                        "serial.ymodem_done",
                        n=result.bytes_sent,
                        p=result.packets,
                    )
                    + (f"  {extra}" if extra else "")
                )
                payload = getattr(result, "data", None)
                if payload and on_result is None:
                    self._save_received_file(extra or "ymodem.bin", bytes(payload))
                if on_result is not None:
                    on_result(True, f"{result.bytes_sent} bytes in {result.packets} packets")
            else:
                message = getattr(result, "message", "failed")
                self.traffic.append_status(tr("serial.ymodem_err", err=message))
                if on_result is not None:
                    on_result(False, str(message))

        def on_err(msg: str) -> None:
            finish()
            self.traffic.append_status(tr("serial.ymodem_err", err=msg))
            if on_result is not None:
                on_result(False, msg)

        runner = getattr(self, "_runner", None)
        if runner is None:
            from etools.ui.runtime import OpRunner

            self._runner = OpRunner(self)
            self._runner.busy_changed.connect(lambda _busy: self.notify_state())
            runner = self._runner
        if not runner.start(work, on_ok, on_err):
            finish()
            self.traffic.append_status(tr("serial.ymodem_err", err=label))
            if on_result is not None:
                on_result(False, "another transfer or operation is running")

    def mcp_send_file(
        self,
        name: str,
        data: bytes,
        protocol: str,
        mode: str,
        on_result: Callable[[bool, str], None],
    ) -> str:
        """Start a file transfer for an MCP call. Returns an error text, or ``""``."""
        if not self._opened:
            return "serial port is not open"
        self.traffic.append_status(tr("serial.ymodem_start", name=name, size=len(data)))
        link = self._link
        progress = self._relay.progress.emit
        cancelled = lambda: self._xfer_cancel  # noqa: E731

        def work():
            from etools.core.file_xfer import send_file

            return send_file(
                link.write,
                link.transfer_read,
                name,
                data,
                protocol=protocol,
                mode=mode,
                on_progress=progress,
                cancel=cancelled,
            )

        self._run_transfer("start", work, on_result)
        return ""

    def _save_received_file(self, name: str, data: bytes) -> None:
        from pathlib import Path

        from PySide6.QtWidgets import QFileDialog

        path, _ = QFileDialog.getSaveFileName(self, tr("serial.ymodem_save"), name)
        if not path:
            return
        try:
            Path(path).write_bytes(data)
        except OSError as exc:
            self.traffic.append_status(tr("serial.ymodem_err", err=str(exc)))
            return
        self.traffic.append_status(tr("serial.ymodem_saved", path=path, size=len(data)))

    def _on_ymodem_send(self) -> None:
        """YMODEM download to an IAP bootloader (runs in the background)."""
        from pathlib import Path

        from PySide6.QtWidgets import QFileDialog

        if not self._opened:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, tr("serial.ymodem_send"), "", "Firmware (*.bin *.hex *.elf *.dat);;All (*.*)"
        )
        if not path:
            return
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            self.traffic.append_status(tr("serial.ymodem_err", err=str(exc)))
            return
        name = Path(path).name
        self.traffic.append_status(tr("serial.ymodem_start", name=name, size=len(data)))
        link = self._link
        mode = self._xfer_mode()
        xfer_cancel = lambda: self._xfer_cancel  # noqa: E731
        progress = self._relay.progress.emit
        proto = self.xfer_proto.currentData() or "ymodem"

        def work():
            from etools.core.file_xfer import send_file

            return send_file(
                link.write,
                link.transfer_read,
                name,
                data,
                protocol=proto,
                mode=mode,
                on_progress=progress,
                cancel=xfer_cancel,
            )

        self._run_transfer("start", work)

    def _on_ymodem_recv(self) -> None:
        """Receive a file pushed by a peer / bootloader (YMODEM or XMODEM)."""
        if not self._opened:
            return
        self.traffic.append_status(tr("serial.ymodem_recv_start"))
        link = self._link
        mode = self._xfer_mode()
        xfer_cancel = lambda: self._xfer_cancel  # noqa: E731
        progress = self._relay.progress.emit
        proto = self.xfer_proto.currentData() or "ymodem"

        def work():
            from etools.core.file_xfer import receive_file

            return receive_file(
                link.write,
                link.transfer_read,
                protocol=proto,
                mode=mode,
                timeout=90.0,
                on_progress=progress,
                cancel=xfer_cancel,
            )

        self._run_transfer("recv", work)
