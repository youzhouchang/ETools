"""Flash operation panel — loads flash_panel.ui."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QWidget,
)

from etools.config import get_config
from etools.core.models import FIRMWARE_EXTENSIONS
from etools.i18n import tr
from etools.ui.icons import set_button_icon
from etools.ui.persist import request_save
from etools.ui.ui_loader import embed_form


class FlashPanel(QFrame):
    """Firmware path and flash operations."""

    availability_changed = Signal()
    program_requested = Signal(str, bool)
    erase_requested = Signal()
    erase_range_requested = Signal(int, int)
    read_requested = Signal(int, int, str)
    verify_requested = Signal(str)
    reset_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("FlashPanelHost")
        self.setStyleSheet("QFrame#FlashPanelHost { border: none; background: transparent; }")
        self._ops_connected = False
        self._busy = False
        self._form = embed_form(self, "flash_panel")
        self._form.setObjectName("panel")
        self._bind()
        self._init_state()
        self._wire()
        self.set_ops_enabled(False)

    def _bind(self) -> None:
        f = self._form
        self.fw_edit: QLineEdit = f.findChild(QLineEdit, "fwEdit")
        self.browse_btn: QPushButton = f.findChild(QPushButton, "browseBtn")
        self.fw_info: QLabel = f.findChild(QLabel, "fwInfo")
        self.verify_check: QCheckBox = f.findChild(QCheckBox, "verifyCheck")
        self.program_btn: QPushButton = f.findChild(QPushButton, "programBtn")
        self.erase_btn: QPushButton = f.findChild(QPushButton, "eraseBtn")
        self.verify_btn: QPushButton = f.findChild(QPushButton, "verifyBtn")
        self.reset_btn: QPushButton = f.findChild(QPushButton, "resetBtn")
        self.addr_edit: QSpinBox = f.findChild(QSpinBox, "addrEdit")
        self.size_edit: QSpinBox = f.findChild(QSpinBox, "sizeEdit")
        self.read_btn: QPushButton = f.findChild(QPushButton, "readBtn")
        for n, w in [
            ("fwEdit", self.fw_edit),
            ("browseBtn", self.browse_btn),
            ("programBtn", self.program_btn),
            ("eraseBtn", self.erase_btn),
            ("verifyBtn", self.verify_btn),
            ("resetBtn", self.reset_btn),
            ("addrEdit", self.addr_edit),
            ("sizeEdit", self.size_edit),
            ("readBtn", self.read_btn),
            ("verifyCheck", self.verify_check),
            ("fwInfo", self.fw_info),
        ]:
            if w is None:
                raise RuntimeError(f"flash_panel.ui missing widget: {n}")

    def _init_state(self) -> None:
        from PySide6.QtWidgets import QSizePolicy

        self.browse_btn.setObjectName("ghost")
        self.program_btn.setObjectName("accent")
        self.erase_btn.setObjectName("danger")
        self.fw_info.setObjectName("hint")

        for spin, w in ((self.addr_edit, 140), (self.size_edit, 120)):
            spin.setFixedWidth(w)
            spin.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            spin.setFixedHeight(28)

        self.fw_info.setMinimumHeight(0)
        self.fw_info.setMaximumHeight(0)

        set_button_icon(self.browse_btn, "open", 16)
        set_button_icon(self.program_btn, "program", 16)
        set_button_icon(self.erase_btn, "erase", 16)
        set_button_icon(self.verify_btn, "verify", 16)
        set_button_icon(self.reset_btn, "reset", 16)
        set_button_icon(self.read_btn, "read", 16)

        from PySide6.QtWidgets import QHBoxLayout

        self.incremental_check = QCheckBox()
        self.incremental_check.setObjectName("incrementalCheck")
        lay = self._form.layout()
        idx = lay.indexOf(self.verify_check)
        if idx >= 0:
            lay.removeWidget(self.verify_check)
            row = QHBoxLayout()
            row.setSpacing(16)
            row.addWidget(self.verify_check)
            row.addWidget(self.incremental_check)
            row.addStretch(1)
            lay.insertLayout(idx, row)

        cfg = get_config()
        if cfg.last_firmware:
            self.fw_edit.setText(cfg.last_firmware)
        self.verify_check.setChecked(cfg.verify_after_program)
        self.incremental_check.setChecked(bool((cfg.extra or {}).get("incremental_program")))
        self.incremental_check.toggled.connect(self._save_incremental)
        self.verify_check.toggled.connect(self._save_verify)
        self._update_fw_info()
        self.retranslate()

    def _save_verify(self, checked: bool) -> None:
        get_config().verify_after_program = bool(checked)
        request_save()

    def _save_incremental(self, checked: bool) -> None:
        cfg = get_config()
        extra = dict(cfg.extra or {})
        extra["incremental_program"] = bool(checked)
        cfg.extra = extra
        request_save()

    @property
    def incremental(self) -> bool:
        return self.incremental_check.isChecked()

    def retranslate(self) -> None:
        self.verify_check.setText(tr("flash.verify_after"))
        self.incremental_check.setText(tr("flash.incremental"))
        self.incremental_check.setToolTip(tr("flash.incremental_tip"))
        self.program_btn.setText(tr("act.program"))
        self.erase_btn.setText(tr("act.erase"))
        self.verify_btn.setText(tr("act.verify"))
        self.reset_btn.setText(tr("act.reset"))
        self.read_btn.setText(tr("act.read_chip"))
        self.browse_btn.setToolTip(tr("flash.recent_tip"))
        self._update_fw_info()

    def _wire(self) -> None:
        self.browse_btn.clicked.connect(self._browse)
        from PySide6.QtCore import Qt

        self.browse_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.browse_btn.customContextMenuRequested.connect(
            lambda _pos: self.show_firmware_history()
        )
        self.program_btn.clicked.connect(self._on_program)
        self.erase_btn.clicked.connect(self._on_erase_clicked)
        self.verify_btn.clicked.connect(self._on_verify)
        self.reset_btn.clicked.connect(self.reset_requested.emit)
        self.read_btn.clicked.connect(self._on_read)
        self.fw_edit.textChanged.connect(lambda _=None: self._update_fw_info())

    def _browse(self) -> None:
        start = str(Path(self.fw_edit.text()).parent) if self.fw_edit.text() else ""
        path, _ = QFileDialog.getOpenFileName(
            self, tr("flash.choose_fw"), start, FIRMWARE_EXTENSIONS
        )
        if path:
            self.fw_edit.setText(path)
            self.remember_firmware(path)

    def remember_firmware(self, path: str) -> None:
        cfg = get_config()
        cfg.last_firmware = path
        extra = dict(cfg.extra or {})
        history = [p for p in (extra.get("firmware_history") or []) if isinstance(p, str)]
        history = [path] + [p for p in history if p != path]
        extra["firmware_history"] = history[:10]
        cfg.extra = extra
        request_save()

    def show_firmware_history(self, at_button=None) -> None:
        """Popup of recent firmware paths for one-click restore."""
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QMenu

        history = (get_config().extra or {}).get("firmware_history") or []
        menu = QMenu(self)
        if not history:
            menu.addAction("—")
        else:
            for p in history:
                menu.addAction(str(p), lambda t=str(p): self.fw_edit.setText(t))
        btn = at_button or self.browse_btn
        pos: QPoint = btn.mapToGlobal(btn.rect().bottomLeft())
        menu.exec(pos)

    def _update_fw_info(self) -> None:
        p = Path(self.fw_edit.text().strip())
        if p.is_file():
            size = p.stat().st_size
            self.fw_info.setText(
                f"{p.name} · {size:,} bytes · {p.suffix.lstrip('.').upper()}"
            )
            self.fw_info.setMaximumHeight(16777215)
        else:
            self.fw_info.setText("")
            self.fw_info.setMaximumHeight(0)

    def firmware_path(self) -> str:
        return self.fw_edit.text().strip()

    def set_ops_enabled(self, enabled: bool) -> None:
        self._ops_connected = enabled
        self._apply_enabled()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._apply_enabled()

    @property
    def is_busy(self) -> bool:
        return bool(self._busy)

    def _apply_enabled(self) -> None:
        enabled = self._ops_connected and not self._busy
        for w in (
            self.program_btn,
            self.erase_btn,
            self.verify_btn,
            self.reset_btn,
            self.read_btn,
        ):
            w.setEnabled(enabled)
        self.availability_changed.emit()

    def _on_program(self) -> None:
        path = self.firmware_path()
        verify = self.verify_check.isChecked()
        cfg = get_config()
        cfg.verify_after_program = verify
        request_save()
        if path:
            self.remember_firmware(path)
        # An open firmware tab can supply the file when this field is empty.
        self.program_requested.emit(path, verify)

    def _on_erase_clicked(self) -> None:
        menu = QMenu(self)
        act_all = menu.addAction(tr("act.erase"))
        act_range = menu.addAction(tr("act.erase_range"))
        chosen = menu.exec(self.erase_btn.mapToGlobal(self.erase_btn.rect().bottomLeft()))
        if chosen is act_all:
            self._confirm_erase_all()
        elif chosen is act_range:
            self._confirm_erase_range()

    def _confirm_erase_all(self) -> None:
        ret = QMessageBox.warning(
            self,
            tr("confirm.erase_all_title"),
            tr("confirm.erase_all_text"),
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if ret == QMessageBox.StandardButton.Ok:
            self.erase_requested.emit()

    def _confirm_erase_range(self) -> None:
        addr = int(self.addr_edit.value())
        size = int(self.size_edit.value())
        if size <= 0:
            QMessageBox.warning(self, tr("confirm.erase_range_title"), tr("erase.range_invalid"))
            return
        ret = QMessageBox.warning(
            self,
            tr("confirm.erase_range_title"),
            tr("confirm.erase_range_text", addr=addr, size=size),
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if ret == QMessageBox.StandardButton.Ok:
            self.erase_range_requested.emit(addr, size)

    def _on_verify(self) -> None:
        self.verify_requested.emit(self.firmware_path())

    def _on_read(self) -> None:
        addr = int(self.addr_edit.value())
        size = int(self.size_edit.value())
        if size <= 0:
            return
        out, _ = QFileDialog.getSaveFileName(
            self, tr("flash.save_dump"), tr("flash.dump_name"), tr("flash.bin_filter")
        )
        if out:
            self.read_requested.emit(addr, size, out)
