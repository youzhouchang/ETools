"""Network connectivity check dialog (TCP / UDP port)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from etools.core.net_diag import check_tcp_port, check_udp_port
from etools.i18n import tr
from etools.ui.persist import bind_state
from etools.ui.runtime import OpRunner


class NetDiagDialog(QDialog):
    def __init__(self, parent: QWidget | None = None, host: str = "127.0.0.1") -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("diag.title"))
        self.setMinimumWidth(420)
        self._runner = OpRunner(self)

        root = QVBoxLayout(self)
        form = QFormLayout()
        self.host = QLineEdit(host)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(8080)
        self.kind = QComboBox()
        self.kind.addItem("TCP", "tcp")
        self.kind.addItem("UDP", "udp")
        form.addRow(tr("net.remote_host"), self.host)
        form.addRow(tr("net.remote_port"), self.port)
        form.addRow(tr("diag.kind"), self.kind)
        root.addLayout(form)

        row = QHBoxLayout()
        self.check_btn = QPushButton(tr("diag.check"))
        self.check_btn.setObjectName("accent")
        self.result = QLabel(tr("diag.idle"))
        self.result.setObjectName("mutedLabel")
        self.result.setWordWrap(True)
        self.result.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.check_btn)
        row.addWidget(self.result, 1)
        root.addLayout(row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self.check_btn.clicked.connect(self._check)
        bind_state("net_diag", port=self.port, kind=self.kind)

    def _check(self) -> None:
        host = self.host.text().strip()
        if not host or self._runner.busy:
            return
        self.check_btn.setEnabled(False)
        self._show_result("mutedLabel", tr("diag.running"))
        for control in (self.kind, self.host, self.port):
            control.setEnabled(False)
        check = check_udp_port if self.kind.currentData() == "udp" else check_tcp_port
        port = self.port.value()
        self._runner.start(
            lambda: check(host, port),
            lambda result: self._on_done(*result),
            lambda error: self._on_done(False, 0, error),
            on_cancel=self.reject,
        )

    def done(self, result):
        if self._runner.busy:
            self._runner.cancel()
            return
        super().done(result)

    def _on_done(self, ok: bool, ms: float, msg: str) -> None:
        for control in (self.check_btn, self.kind, self.host, self.port):
            control.setEnabled(True)
        if msg == "no-reply":
            self._show_result("statusWarn", tr("diag.unknown", ms=f"{ms:.0f}"))
        elif ok:
            self._show_result("statusOk", tr("diag.ok", ms=f"{ms:.0f}", msg=msg))
        else:
            self._show_result("statusErr", tr("diag.fail", msg=msg))

    def _show_result(self, style: str, message: str) -> None:
        self.result.setText(message)
        self.result.setObjectName(style)
        st = self.result.style()
        st.unpolish(self.result)
        st.polish(self.result)
