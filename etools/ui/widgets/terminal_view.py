"""Terminal widget: a VT screen painted into a monospace text pane.

Keystrokes are sent to the host. Received bytes are executed by
:class:`~etools.ui.widgets.vt_screen.VtScreen`, so carriage return, cursor
motion and color sequences behave like a terminal instead of showing up as
text.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QKeyEvent,
    QPalette,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from etools.ui.widgets.text_style import TextStyler
from etools.ui.widgets.vt_screen import Cell, Color, VtScreen

_ANSI = (
    "#000000",
    "#aa0000",
    "#00aa00",
    "#aa5500",
    "#0000aa",
    "#aa00aa",
    "#00aaaa",
    "#aaaaaa",
    "#555555",
    "#ff5555",
    "#55ff55",
    "#ffff55",
    "#5555ff",
    "#ff55ff",
    "#55ffff",
    "#ffffff",
)
# Standard foreground roles use the pane's actual background, including user presets.
# Keep explicit color pairs, indexed cube colors and RGB pixels under the peer's control.
_ANSI_DARK = (
    "#96A8BA",
    "#FF878D",
    "#69D9A2",
    "#F6CA75",
    "#87B8FF",
    "#D6A2FF",
    "#67D7EA",
    "#DCE6F3",
    "#ACBDD0",
    "#FF9DA1",
    "#86EEB6",
    "#FFE093",
    "#AACDFF",
    "#E3BCFF",
    "#91EBEF",
    "#FFFFFF",
)
_ANSI_LIGHT = (
    "#1C3045",
    "#AB283A",
    "#116A43",
    "#88500A",
    "#1756A9",
    "#743E9E",
    "#006579",
    "#4A5866",
    "#566578",
    "#B02640",
    "#047047",
    "#835708",
    "#2149AE",
    "#773CB2",
    "#006575",
    "#3B5066",
)
_CUBE = (0, 95, 135, 175, 215, 255)


def _qcolor(color: Color) -> QColor:
    if isinstance(color, tuple):
        return QColor(*color)
    if color < 16:
        return QColor(_ANSI[color])
    if color < 232:
        index = color - 16
        red, green, blue = index // 36, (index // 6) % 6, index % 6
        return QColor(_CUBE[red], _CUBE[green], _CUBE[blue])
    gray = 8 + (color - 232) * 10
    return QColor(gray, gray, gray)


class TerminalView(QPlainTextEdit):
    """Interactive terminal used by the serial console and the SSH shell."""

    send_bytes = Signal(bytes)
    #: Bytes the terminal itself must send, such as a cursor-position report.
    reply_bytes = Signal(bytes)
    size_changed = Signal(int, int)

    def __init__(self, parent: QWidget | None = None, *, interactive: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("logView")
        self.setProperty("ioPane", True)
        self.setUndoRedoEnabled(False)
        self.setReadOnly(not interactive)
        self._interactive = bool(interactive)
        self._stick_bottom = True
        self._encoding = "utf-8"
        self._vt = VtScreen()
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setFixedPitch(True)
        if font.pointSize() <= 0:
            font.setPointSize(10)
        self.setFont(font)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setCenterOnScroll(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setCursorWidth(0)
        self.document().setDocumentMargin(6.0)
        self.styler = TextStyler(self)
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(16)
        self._flush_timer.timeout.connect(self.flush)

    def remember(self, scope: str) -> None:
        """Restore and persist the text style chosen from the right-click menu."""
        self.styler.bind(scope)

    def set_wrap(self, wrap: bool) -> None:
        """Ignored: a terminal keeps one row per screen line, whatever the width."""
        del wrap

    def dimensions(self) -> tuple[int, int]:
        return self._vt.cols, self._vt.rows

    def fit(self) -> tuple[int, int]:
        """Match the grid to the viewport and return ``(cols, rows)``."""
        metrics = self.fontMetrics()
        col_w = max(1, metrics.horizontalAdvance("M"))
        row_h = max(1, metrics.lineSpacing())
        cols = max(20, (self.viewport().width() - 12) // col_w)
        rows = max(8, self.viewport().height() // row_h)
        before = self.dimensions()
        self._vt.resize(cols, rows)
        if self.dimensions() != before:
            self.size_changed.emit(*self.dimensions())
            self._paint()
        return self.dimensions()

    def feed(self, data: bytes, *, encoding: str | None = None) -> None:
        """Execute bytes from the host. Updates are coalesced to one paint."""
        if encoding:
            self._encoding = encoding
            self._vt.set_encoding(encoding)
        self._vt.feed(data)
        reply = self._vt.take_reply()
        if reply:
            self.reply_bytes.emit(reply)
        # Keep a deadline under continuous traffic. Hidden tabs paint when shown.
        if self.isVisible() and not self._flush_timer.isActive():
            self._flush_timer.start()

    def append_text(self, text: str) -> None:
        """Show a note of our own (a log line) as if the host had printed it."""
        if not text:
            return
        normalized = text.replace("\r\n", "\n").replace("\n", "\r\n")
        self.feed(normalized.encode(self._encoding, errors="replace"))

    def flush(self) -> None:
        """Paint the screen now."""
        self._flush_timer.stop()
        self._paint()

    def clear(self) -> None:
        self._vt.reset()
        self._vt.set_encoding(self._encoding)
        super().clear()
        self._stick_bottom = True

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if hasattr(self, "_vt"):
            self.fit()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        before = self.dimensions()
        self.fit()
        if self.dimensions() == before:
            self._paint()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if not hasattr(self, "_vt"):
            return
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self.fit()
            self._paint()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if not self._interactive:
            super().keyPressEvent(event)
            return
        key = event.key()
        if key == Qt.Key.Key_C and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.copy()
            event.accept()
            return
        if key == Qt.Key.Key_V and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.paste()
            event.accept()
            return
        special = {
            Qt.Key.Key_Return: b"\r",
            Qt.Key.Key_Enter: b"\r",
            Qt.Key.Key_Backspace: b"\x7f",
            Qt.Key.Key_Tab: b"\t",
            Qt.Key.Key_Escape: b"\x1b",
            Qt.Key.Key_Up: b"\x1b[A",
            Qt.Key.Key_Down: b"\x1b[B",
            Qt.Key.Key_Right: b"\x1b[C",
            Qt.Key.Key_Left: b"\x1b[D",
            Qt.Key.Key_Home: b"\x1b[H",
            Qt.Key.Key_End: b"\x1b[F",
            Qt.Key.Key_Delete: b"\x1b[3~",
            Qt.Key.Key_PageUp: b"\x1b[5~",
            Qt.Key.Key_PageDown: b"\x1b[6~",
        }
        if key in special:
            self.send_bytes.emit(special[key])
            event.accept()
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            char = event.text().upper()
            if len(char) == 1 and 1 <= ord(char) <= 26:
                self.send_bytes.emit(bytes([ord(char)]))
                event.accept()
                return
        text = event.text()
        if text:
            self.send_bytes.emit(text.encode(self._encoding, errors="replace"))
            event.accept()
            return
        super().keyPressEvent(event)

    def insertFromMimeData(self, source) -> None:  # noqa: N802
        """Pasting types the text; it is not inserted into the screen locally."""
        if not self._interactive:
            return
        text = source.text()
        if not text:
            return
        data = (
            text.replace("\r\n", "\n").replace("\n", "\r").encode(self._encoding, errors="replace")
        )
        if self._vt.bracketed_paste:
            data = b"\x1b[200~" + data + b"\x1b[201~"
        self.send_bytes.emit(data)

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        bar = self.verticalScrollBar()
        self._stick_bottom = bar.value() >= bar.maximum() - 2

    # -- painting -----------------------------------------------------------------

    def _paint(self) -> None:
        if not self._vt.used:
            if self.toPlainText():
                super().clear()
            return
        bar = self.verticalScrollBar()
        at_bottom = self._stick_bottom and bar.value() >= bar.maximum() - 2
        rows = self._vt.visible_rows()
        cursor = self._vt.cursor if self._vt.cursor_visible else None
        doc = self.document()
        writer = QTextCursor(doc)
        writer.beginEditBlock()
        writer.select(QTextCursor.SelectionType.Document)
        writer.removeSelectedText()
        plain = QTextCharFormat()
        for index, row in enumerate(rows):
            if index:
                writer.insertText("\n", plain)
            limit = cursor[1] + 1 if cursor is not None and cursor[0] == index else 0
            self._write_row(writer, row, limit, index, cursor)
        writer.endEditBlock()
        if at_bottom:
            bar.setValue(bar.maximum())

    def _write_row(
        self,
        writer: QTextCursor,
        row: list[Cell],
        limit: int,
        row_index: int,
        cursor: tuple[int, int] | None,
    ) -> None:
        last = len(row)
        while last > limit and _blank(row[last - 1]):
            last -= 1
        # Compare Python attributes before creating expensive Qt format objects.
        # Ordinary firmware logs need just one format per line.
        run_key = None
        run_fmt = None
        run = []
        for col, cell in enumerate(row[:last]):
            if cell.cont:
                continue
            here = cursor is not None and cursor == (row_index, col)
            key = (cell.fg, cell.bg, cell.bold, cell.underline, cell.inverse, here)
            if key != run_key:
                if run:
                    writer.insertText("".join(run), run_fmt)
                    run.clear()
                run_fmt = self._format(cell, here)
                run_key = key
            run.append(" " if cell.hidden or not cell.char else cell.char)
        if run:
            writer.insertText("".join(run), run_fmt)

    def _format(self, cell: Cell, cursor: bool) -> QTextCharFormat:
        fmt = QTextCharFormat()
        fg_own = cell.fg is not None
        bg_own = cell.bg is not None
        index = _bright(cell.fg, cell.bold) if fg_own else None
        if isinstance(index, int) and 0 <= index < 16 and not bg_own:
            colors = _ANSI_DARK if self.palette().base().color().lightness() < 128 else _ANSI_LIGHT
            fg = QColor(colors[index])
        else:
            fg = _qcolor(index) if fg_own else None
        bg = _qcolor(cell.bg) if bg_own else None
        if cell.inverse or cursor:
            palette = self.palette()
            default_fg = palette.color(QPalette.ColorRole.Text)
            default_bg = palette.color(QPalette.ColorRole.Base)
            fg, bg = (bg if bg is not None else default_bg), (fg if fg is not None else default_fg)
        if fg is not None:
            fmt.setForeground(fg)
        if bg is not None:
            fmt.setBackground(bg)
        if cell.bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        # The cursor is the reversed cell itself. Underline stays a text attribute.
        if cell.underline:
            fmt.setFontUnderline(True)
        return fmt


def _bright(color: Color, bold: bool) -> Color:
    if bold and isinstance(color, int) and color < 8:
        return color + 8
    return color


def _blank(cell: Cell) -> bool:
    return cell.char in ("", " ") and cell.fg is None and cell.bg is None and not cell.inverse
