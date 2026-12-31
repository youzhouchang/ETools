"""Serial page: terminal tab and send/expect automation tab."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from etools.i18n import tr
from etools.ui.widgets.terminal_view import TerminalView


class SerialWorkTabsMixin:
    """Terminal and automation-script tabs for SerialPage."""

    def _build_terminal_tab(self) -> None:
        """Interactive terminal tab."""
        self.terminal_box = QWidget()
        terminal_lay = QVBoxLayout(self.terminal_box)
        terminal_lay.setContentsMargins(8, 8, 8, 8)
        terminal_lay.setSpacing(6)
        terminal_bar = QHBoxLayout()
        self.local_echo = QCheckBox(tr("serial.terminal.local_echo"))
        self.local_echo.setChecked(True)
        self.terminal_break = QPushButton(tr("serial.terminal.break"))
        self.terminal_break.setObjectName("ghost")
        self.terminal_break.setEnabled(False)
        self.terminal_clear = QPushButton(tr("mon.clear"))
        self.terminal_clear.setObjectName("ghost")
        terminal_bar.addWidget(self.local_echo)
        terminal_bar.addStretch(1)
        terminal_bar.addWidget(self.terminal_break)
        terminal_bar.addWidget(self.terminal_clear)
        self.terminal_view = TerminalView(interactive=True)
        self.terminal_view.remember(self.tool_id + ".terminal")
        self.terminal_view.setPlaceholderText(tr("serial.terminal.placeholder"))
        terminal_lay.addLayout(terminal_bar)
        terminal_lay.addWidget(self.terminal_view, 1)
        self.work_tabs.addTab(self.terminal_box, tr("serial.terminal"))

    def _build_script_tab(self) -> None:
        """Send / wait / expect automation tab."""
        self.script_box = QWidget()
        script_lay = QVBoxLayout(self.script_box)
        script_lay.setContentsMargins(8, 8, 8, 8)
        script_lay.setSpacing(6)
        script_bar = QHBoxLayout()
        self.script_run = QPushButton(tr("serial.script.run"))
        self.script_run.setObjectName("accent")
        self.script_stop = QPushButton(tr("serial.script.stop"))
        self.script_stop.setObjectName("ghost")
        self.script_stop.setEnabled(False)
        self.script_check = QPushButton(tr("serial.script.check"))
        self.script_check.setObjectName("ghost")
        self.script_check.clicked.connect(self._check_script)
        self.script_help = QLabel(tr("serial.script.help"))
        self.script_help.setObjectName("hint")
        self.script_help.setWordWrap(True)
        self.script_status = QLabel(tr("serial.script.idle"))
        self.script_status.setObjectName("scriptStatus")
        self.script_status.setTextFormat(Qt.TextFormat.PlainText)
        self.script_status.setWordWrap(True)
        script_bar.addWidget(self.script_run)
        script_bar.addWidget(self.script_stop)
        script_bar.addWidget(self.script_check)
        script_bar.addWidget(self.script_status, 1)
        self.script_edit = QPlainTextEdit()
        self.script_edit.setObjectName("serialScript")
        self.script_edit.setPlaceholderText(tr("serial.script.placeholder"))
        script_lay.addLayout(script_bar)
        script_lay.addWidget(self.script_edit, 1)
        script_lay.addWidget(self.script_help)
        self.work_tabs.addTab(self.script_box, tr("serial.script"))
        self._script_cmds: list = []
        self._script_index = 0
        self._script_rx = bytearray()  # Independent Lua receive buffer.
        self.lua_rx_cursor = 0
        self._expect_rx = bytearray()
        self._script_write = None
        self._script_timer = QTimer(self)
        self._script_timer.setSingleShot(True)
        self._script_timer.timeout.connect(self._script_step)
        self._script_running = False
        self._script_expect: bytes | None = None
        self._script_deadline: float = 0.0
        self.script_edit.textChanged.connect(self._invalidate_script_check)

    def _invalidate_script_check(self):
        if not self._script_running:
            self._script_feedback(tr("serial.script.idle"))

    def _script_feedback(self, text: str, tone: str = "idle") -> None:
        label = self.script_status
        label.setText(text)
        if label.property("tone") != tone:
            label.setProperty("tone", tone)
            label.style().unpolish(label)
            label.style().polish(label)

    def _select_script_line(self, line):
        block = self.script_edit.document().findBlockByNumber(line - 1)
        if block.isValid():
            cursor = QTextCursor(block)
            cursor.select(QTextCursor.SelectionType.LineUnderCursor)
            self.script_edit.setTextCursor(cursor)
            self.script_edit.ensureCursorVisible()

    def _check_script(self):
        from etools.core.serial_script import ScriptError, parse_script

        try:
            cmds = parse_script(self.script_edit.toPlainText())
            for cmd in cmds:
                if cmd.op in ("send", "expect"):
                    try:
                        cmd.text.encode(self._encoding_name())
                    except UnicodeEncodeError as exc:
                        raise ScriptError(str(exc), cmd.line) from exc
        except ScriptError as exc:
            self._select_script_line(exc.line)
            self._script_feedback(str(exc), "error")
            self.traffic.append_status(tr("serial.script.err", err=str(exc)))
            return []
        if cmds:
            self._script_feedback(tr("serial.script.valid", n=len(cmds)), "ok")
        else:
            self._script_feedback(tr("serial.script.empty"))
        return cmds

    def _on_script_run(self) -> None:
        if self._script_running or self._transferring:
            return
        cmds = self._check_script()
        if not cmds:
            return
        if not self._opened:
            self.traffic.append_status(tr("serial.script.need_open"))
            self._script_feedback(tr("serial.script.need_open"), "error")
            return
        self._script_cmds = cmds
        self._script_index = 0
        self._script_expect = None
        self._expect_rx.clear()
        self._script_running = True
        self._script_options = dict(
            encoding=self._encoding_name(),
            ending=self.ending.currentData() or "none",
            checksum=self.checksum.currentData() or "none",
        )
        self.script_edit.setReadOnly(True)
        self.script_check.setEnabled(False)
        self.script_run.setEnabled(False)
        self.script_stop.setEnabled(True)
        self._script_feedback(tr("serial.script.running"), "running")
        self.traffic.append_status(tr("serial.script.running"))
        self._script_timer.start(0)

    def _on_script_stop(self) -> None:
        self._finish_script("serial.script.stopped")

    def _finish_script(self, message_key: str) -> None:
        self._script_running = False
        self._script_timer.stop()
        self._script_expect = None
        if self._script_write is not None:
            self._script_write.cancel()
            self._script_write = None
        self._expect_rx.clear()
        self.script_edit.setReadOnly(False)
        self.script_check.setEnabled(True)
        self.script_run.setEnabled(True)
        self.script_stop.setEnabled(False)
        tone = {"serial.script.done": "ok", "serial.script.stopped": "idle"}.get(message_key)
        self._script_feedback(tr(message_key), tone or "error")
        self.traffic.append_status(tr(message_key))

    def _script_step(self) -> None:
        import time

        if not self._script_running:
            return
        if not self._opened:
            self._finish_script("serial.script.disconnected")
            return

        if self._script_write is not None:
            if not self._script_write.done():
                self._script_timer.start(10)
                return
            result, self._script_write = self._script_write, None
            if result.cancelled() or result.exception() is not None:
                self._finish_script("serial.script.err_send")
                return
            self._remember_sent(self._script_cmds[self._script_index - 1].text)

        needle = self._script_expect
        if needle is not None:
            index = self._expect_rx.find(needle)
            if index >= 0:
                del self._expect_rx[:index + len(needle)]
                self._script_expect = None
            elif time.monotonic() >= self._script_deadline:
                cmd = self._script_cmds[self._script_index - 1]
                self.traffic.append_status(
                    tr("serial.script.err", err=f"L{cmd.line} expect timeout: {cmd.text!r}")
                )
                self._finish_script("serial.script.timeout")
                return
            else:
                self._script_timer.start(10)
                return

        if self._script_index >= len(self._script_cmds):
            self._finish_script("serial.script.done")
            return

        cmd = self._script_cmds[self._script_index]
        self._script_index += 1
        self._select_script_line(cmd.line)
        self._script_feedback(
            tr(
                "serial.script.step",
                i=self._script_index,
                n=len(self._script_cmds),
                line=cmd.line,
                op=cmd.op,
            ),
            "running",
        )
        try:
            if cmd.op in ("send", "send_hex"):
                data = self.link.encode_payload(
                    cmd.text,
                    mode="hex" if cmd.op == "send_hex" else "ascii",
                    **self._script_options,
                )
                self._expect_rx.clear()
                self._script_write = self.enqueue_write(data)
                if self._script_write is None:
                    self._finish_script("serial.script.err_send")
                    return
            elif cmd.op == "log":
                self.traffic.append_status(cmd.text)
            elif cmd.op == "wait":
                self._script_timer.start(cmd.value)
                return
            elif cmd.op == "expect":
                self._script_deadline = time.monotonic() + max(1, cmd.value) / 1000.0
                self._script_expect = cmd.text.encode(self._script_options["encoding"])
        except Exception as exc:
            self.traffic.append_status(tr("serial.script.err", err=str(exc)))
            self._finish_script("serial.script.failed")
            return
        self._script_timer.start(0)

    def _terminal_write(self, data: bytes) -> None:
        """Execute received bytes on the terminal screen."""
        self.terminal_view.feed(data, encoding=self._encoding_name())

    def _terminal_send(self, data: bytes) -> None:
        if not self._opened or self._transferring:
            return
        self.enqueue_write(data, echo=self.local_echo.isChecked())

    def _terminal_reply(self, data: bytes) -> None:
        """Answer a host query (cursor position, device attributes) without echoing it."""
        # Binary traffic on the monitor may coincidentally contain a VT query.
        if not self._opened or self._transferring or not self.terminal_view.isVisible():
            return
        self.lua_write(data)

    def _send_break(self) -> None:
        try:
            self._link.send_break()
            self.traffic.append_status(tr("serial.terminal.break_sent"))
        except Exception as exc:  # noqa: BLE001
            self.traffic.append_status(tr("serial.err", err=str(exc)))
