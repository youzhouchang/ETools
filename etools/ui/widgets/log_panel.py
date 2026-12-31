"""Bottom log console — loads log_panel.ui."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QLabel, QPlainTextEdit, QPushButton, QWidget

from etools.i18n import tr
from etools.ui.icons import set_button_icon
from etools.ui.ui_loader import embed_form


class LogPanel(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._form = embed_form(self, "log_panel")
        self.view: QPlainTextEdit = self._form.findChild(QPlainTextEdit, "logView")
        self.clear_btn: QPushButton = self._form.findChild(QPushButton, "clearBtn")
        if self.view is None or self.clear_btn is None:
            raise RuntimeError("log_panel.ui missing logView/clearBtn")
        self.view.setObjectName("logView")
        self.clear_btn.setObjectName("ghost")
        set_button_icon(self.clear_btn, "clear", 16)
        self.clear_btn.clicked.connect(self.clear)
        self.retranslate()

    def retranslate(self) -> None:
        self._form.findChild(QLabel, "panelTitle").setText(tr("program.log_title"))
        self.clear_btn.setText(tr("program.log_clear"))

    def append(self, message: str, is_error: bool = False) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        prefix = "ERR" if is_error else "INF"
        cursor = self.view.textCursor()
        if (
            cursor.hasSelection()
            and cursor.selectionEnd() == self.view.document().characterCount() - 1
        ):
            # Freeze the end of a selection touching the tail. A live cursor
            # also tracks blocks evicted from the start of the bounded log.
            scroll = self.view.verticalScrollBar()
            position = scroll.value()
            cursor.setPosition(cursor.selectionStart())
            cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
            cursor.setKeepPositionOnInsert(True)
            self.view.setTextCursor(cursor)
            scroll.setValue(position)
        # Let Qt follow the tail only when the reader is already at the bottom.
        self.view.appendPlainText(f"[{ts}] {prefix}  {message}")

    def clear(self) -> None:
        self.view.clear()
