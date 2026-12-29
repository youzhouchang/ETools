"""VT100 / xterm screen for the serial and SSH terminals.

Bytes are decoded and executed, not pasted into a text box. Carriage return
goes to column 0, line feed moves down, and control sequences (cursor
motion, erase, colors, bracketed-paste mode, the alternate screen) update
the cell grid. Anything unrecognized is consumed so it cannot leak onto the
screen as ``[?2004h``.
"""

from __future__ import annotations

import codecs
import unicodedata
from dataclasses import dataclass, replace

Color = None | int | tuple[int, int, int]
_MAX_COLS = 500
_MAX_ROWS = 200


def char_width(ch: str) -> int:
    """Display columns of one Unicode character. Combining marks take none."""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


@dataclass
class Pen:
    """Current graphic rendition, copied onto each cell as it is written."""

    fg: Color = None
    bg: Color = None
    bold: bool = False
    underline: bool = False
    inverse: bool = False
    hidden: bool = False

    def reset(self) -> None:
        self.fg = self.bg = None
        self.bold = self.underline = self.inverse = self.hidden = False


@dataclass
class Cell:
    """One column of the screen."""

    char: str = " "
    fg: Color = None
    bg: Color = None
    bold: bool = False
    underline: bool = False
    inverse: bool = False
    hidden: bool = False
    cont: bool = False  # second column of a double-width character

    @classmethod
    def blank(cls) -> Cell:
        return cls()

    @classmethod
    def written(cls, char: str, pen: Pen, *, cont: bool = False) -> Cell:
        return cls(
            "" if cont else char,
            pen.fg,
            pen.bg,
            pen.bold,
            pen.underline,
            pen.inverse,
            pen.hidden,
            cont,
        )


class VtScreen:
    """A terminal screen with scrollback, fed raw device bytes."""

    def __init__(self, cols: int = 80, rows: int = 24, scrollback: int = 2000) -> None:
        self.cols = 80
        self.rows = 24
        self.scrollback = max(0, scrollback)
        self.pen = Pen()
        self._encoding = "utf-8"
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._reply = bytearray()
        self._state = "ground"
        self._params: list[int] = []
        self._param_acc = ""
        self._private = False
        self.autowrap = True
        self.insert_mode = False
        self.cursor_visible = True
        self.bracketed_paste = False
        self.origin_mode = False
        self._lnm = False
        self._wrap_next = False
        self.cx = 0
        self.cy = 0
        self.top = 0
        self.bottom = 23
        self._saved: tuple[int, int, Pen] | None = None
        self._alt = False
        self._used = False
        self.history: list[list[Cell]] = []
        self.screen: list[list[Cell]] = []
        self._used_row: list[bool] = []
        self._main: tuple | None = None
        self.resize(cols, rows)

    # -- input --------------------------------------------------------------------

    def set_encoding(self, encoding: str) -> None:
        """Decode later bytes with *encoding*. The current screen is kept."""
        name = encoding or "utf-8"
        if name == self._encoding:
            return
        try:
            decoder = codecs.getincrementaldecoder(name)
        except LookupError:
            return
        self._encoding = name
        self._decoder = decoder(errors="replace")

    def feed(self, data: bytes) -> None:
        """Execute *data*. Split UTF-8 sequences may finish in a later call."""
        if not data:
            return
        for ch in self._decoder.decode(data):
            self._put(ch)

    def take_reply(self) -> bytes:
        """Bytes the host asked for (cursor position, device attributes)."""
        data = bytes(self._reply)
        self._reply.clear()
        return data

    def reset(self) -> None:
        """RIS: empty the screen, the scrollback and every mode."""
        cols, rows, encoding, scrollback = self.cols, self.rows, self._encoding, self.scrollback
        self.__init__(cols, rows, scrollback)
        self.set_encoding(encoding)

    # -- geometry -----------------------------------------------------------------

    def resize(self, cols: int, rows: int) -> None:
        """Change the grid. Lines that fall off the top join the scrollback."""
        cols = max(2, min(_MAX_COLS, int(cols)))
        rows = max(1, min(_MAX_ROWS, int(rows)))
        if self.screen and cols == self.cols and rows == self.rows:
            return
        self.cols, self.rows = cols, rows

        def resized(grid, x, y, *, remember):
            # Drop unused space below the cursor first, then scroll from the top.
            offset = max(0, y + 1 - rows)
            if remember:
                for row in grid[:offset]:
                    self._remember(row)
            grid = [self._fit(row, cols) for row in grid[offset : offset + rows]]
            grid.extend(self._blank() for _ in range(rows - len(grid)))
            used = [any(not _empty(cell) for cell in row) for row in grid]
            return grid, used, min(x, cols - 1), y - offset, 0, rows - 1

        if self._main is not None:
            grid, _, x, y, _, _ = self._main
            self._main = resized(grid, x, y, remember=self._alt)
        self.screen, self._used_row, self.cx, self.cy, self.top, self.bottom = resized(
            self.screen, self.cx, self.cy, remember=not self._alt
        )
        if self._saved is not None:
            x, y, pen = self._saved
            self._saved = min(x, cols - 1), min(y, rows - 1), pen
        self.history = [self._fit(row, cols) for row in self.history]
        self._wrap_next = False

    def plain(self) -> str:
        """The text a person should see: scrollback, then used screen rows."""
        lines = [
            "".join(cell.char for cell in row if not cell.cont).rstrip()
            for row in self.visible_rows()
        ]
        while lines and lines[-1] == "":
            lines.pop()
        return "\n".join(lines)

    def visible_rows(self) -> list[list[Cell]]:
        """Scrollback plus every screen row down to the cursor or the last used row."""
        end = self.cy
        for index in range(self.rows - 1, -1, -1):
            if self._used_row[index]:
                end = max(end, index)
                break
        if self._alt:
            end = self.rows - 1
        rows = [] if self._alt else self.history.copy()
        rows.extend(self.screen[: end + 1])
        return rows

    @property
    def cursor(self) -> tuple[int, int]:
        """Cursor as ``(row, col)`` within :meth:`visible_rows`."""
        return (0 if self._alt else len(self.history)) + self.cy, self.cx

    @property
    def used(self) -> bool:
        """False until the host has sent something worth showing."""
        return self._used

    # -- parser -------------------------------------------------------------------

    def _put(self, ch: str) -> None:
        if self._state == "esc":
            self._escape(ch)
            return
        if self._state == "csi":
            self._csi(ch)
            return
        if self._state in ("osc", "osc-esc"):
            self._osc(ch)
            return
        if self._state == "charset":
            self._state = "ground"  # ESC ( B and friends: the designator is one byte
            return
        order = ord(ch)
        if ch == "\x1b":
            self._state = "esc"
        elif ch == "\r":
            self.cx = 0
            self._wrap_next = False
        elif ch in "\n\v\f":
            self._linefeed(with_cr=self._lnm)
        elif ch == "\b":
            self._backspace()
        elif ch == "\t":
            self._tab()
        elif order < 0x20 or order == 0x7F:
            return
        else:
            self._write(ch)
            self._used = True

    def _escape(self, ch: str) -> None:
        self._state = "ground"
        if ch == "[":
            self._state = "csi"
            self._params = []
            self._param_acc = ""
            self._private = False
        elif ch == "]":
            self._state = "osc"
        elif ch in "()":
            self._state = "charset"
        elif ch == "7":
            self._saved = (self.cx, self.cy, replace(self.pen))
        elif ch == "8" and self._saved is not None:
            self.cx, self.cy, pen = self._saved
            self.pen = pen
        elif ch == "D":
            self._linefeed(with_cr=False)
        elif ch == "E":
            self._linefeed(with_cr=True)
        elif ch == "M":
            self._reverse_index()
        elif ch == "c":
            self.reset()

    def _csi(self, ch: str) -> None:
        if ch == "?" and not self._param_acc and not self._params:
            self._private = True
            return
        # Cap incomplete sequences across reads, including noisy binary UART data.
        if len(self._params) >= 64 or (len(self._param_acc) >= 9 and "0" <= ch <= "9"):
            self._state = "ground"
            return
        if "0" <= ch <= "9":
            self._param_acc += ch
            return
        if ch == ";":
            self._push_param()
            return
        self._push_param()
        params, private = self._params, self._private
        self._state = "ground"
        if "\x40" <= ch <= "\x7e":
            self._dispatch(ch, params, private)

    def _push_param(self) -> None:
        self._params.append(int(self._param_acc) if self._param_acc else 0)
        self._param_acc = ""

    def _osc(self, ch: str) -> None:
        # Titles and colors end at BEL, or at ST (ESC \). The text is not shown.
        if self._state == "osc-esc":
            self._state = "ground"
            if ch != "\\":
                self._put(ch)
            return
        if ch == "\x07":
            self._state = "ground"
        elif ch == "\x1b":
            self._state = "osc-esc"

    def _dispatch(self, command: str, params: list[int], private: bool) -> None:
        if private:
            self._mode(command, params, True)
            return
        if command in "Hf":
            self._cup(params)
        elif command == "A":
            self._move(0, -_count(params))
        elif command == "B":
            self._move(0, _count(params))
        elif command == "C":
            self._move(_count(params), 0)
        elif command == "D":
            self._move(-_count(params), 0)
        elif command == "G":
            self.cx = min(self.cols - 1, max(0, _count(params) - 1))
            self._wrap_next = False
        elif command == "d":
            self.cy = self._row(_count(params))
        elif command == "J":
            self._erase_display(_which(params))
        elif command == "K":
            self._erase_line(_which(params))
        elif command == "L":
            self._insert_lines(_count(params))
        elif command == "M":
            self._delete_lines(_count(params))
        elif command == "P":
            self._delete_cells(_count(params))
        elif command == "@":
            self._insert_cells(_count(params))
        elif command == "X":
            self._erase_cells(_count(params))
        elif command == "m":
            self._sgr(params or [0])
        elif command in "hl":
            self._mode(command, params, False)
        elif command == "r":
            self._scroll_region(params)
        elif command == "s":
            self._saved = (self.cx, self.cy, replace(self.pen))
        elif command == "u" and self._saved is not None:
            self.cx, self.cy, pen = self._saved
            self.pen = pen
        elif command == "n":
            self._report(params)
        elif command == "c":
            self._reply.extend(b"\x1b[?6c")

    def _mode(self, command: str, params: list[int], private: bool) -> None:
        enable = command == "h"
        for number in params or [0]:
            if private and number == 7:
                self.autowrap = enable
            elif private and number == 25:
                self.cursor_visible = enable
            elif private and number == 2004:
                self.bracketed_paste = enable
            elif private and number == 6:
                self.origin_mode = enable
                self.cx, self.cy = 0, self.top
            elif private and number in (47, 1047, 1049):
                self._set_alternate(enable, save_cursor=number == 1049)
            elif not private and number == 4:
                self.insert_mode = enable
            elif not private and number == 20:
                self._lnm = enable

    def _report(self, params: list[int]) -> None:
        kind = params[0] if params else 0
        if kind == 5:
            self._reply.extend(b"\x1b[0n")
        elif kind == 6:
            self._reply.extend(f"\x1b[{self.cy + 1};{self.cx + 1}R".encode())

    # -- cursor and editing -------------------------------------------------------

    def _cup(self, params: list[int]) -> None:
        row = _count(params[:1])
        col = _count(params[1:2])
        self.cy = self._row(row)
        self.cx = min(self.cols - 1, max(0, col - 1))
        self._wrap_next = False
        self._used = True

    def _row(self, one_based: int) -> int:
        origin = self.top if self.origin_mode else 0
        return min(self.bottom, max(origin, origin + one_based - 1))

    def _move(self, dx: int, dy: int) -> None:
        self.cx = min(self.cols - 1, max(0, self.cx + dx))
        self.cy = min(self.bottom, max(self.top, self.cy + dy))
        self._wrap_next = False

    def _linefeed(self, *, with_cr: bool) -> None:
        if with_cr:
            self.cx = 0
        self._wrap_next = False
        if self.cy == self.bottom:
            self._scroll(1)
        elif self.cy < self.rows - 1:
            self.cy += 1
        self._used = True

    def _reverse_index(self) -> None:
        if self.cy == self.top:
            self._scroll(-1)
        elif self.cy > 0:
            self.cy -= 1

    def _scroll(self, count: int) -> None:
        if count > 0:
            for _ in range(count):
                row = self.screen.pop(self.top)
                if self.top == 0 and not self._alt:
                    self._remember(row)
                self.screen.insert(self.bottom, self._blank())
                self._used_row.pop(self.top)
                self._used_row.insert(self.bottom, False)
        elif count < 0:
            for _ in range(-count):
                self.screen.pop(self.bottom)
                self.screen.insert(self.top, self._blank())
                self._used_row.pop(self.bottom)
                self._used_row.insert(self.top, False)

    def _remember(self, row: list[Cell]) -> None:
        if not any(not _empty(cell) for cell in row):
            return
        self.history.append(row)
        extra = len(self.history) - self.scrollback
        if extra > 0:
            del self.history[:extra]

    def _backspace(self) -> None:
        self._wrap_next = False
        if self.cx <= 0:
            return
        self.cx -= 1
        if self.screen[self.cy][self.cx].cont and self.cx > 0:
            self.cx -= 1

    def _tab(self) -> None:
        self._wrap_next = False
        self.cx = min(self.cols - 1, (self.cx // 8 + 1) * 8)

    def _write(self, ch: str) -> None:
        width = char_width(ch)
        if width == 0:
            return
        if self._wrap_next and self.autowrap:
            self._wrap_next = False
            self.cx = 0
            self._linefeed(with_cr=False)
        if self.cx + width > self.cols:
            if self.autowrap:
                self.cx = 0
                self._linefeed(with_cr=False)
            else:
                self.cx = max(0, self.cols - width)
        if self.insert_mode:
            self._insert_cells(width)
        row = self.screen[self.cy]
        row[self.cx] = Cell.written(ch, self.pen)
        if width == 2 and self.cx + 1 < self.cols:
            row[self.cx + 1] = Cell.written(ch, self.pen, cont=True)
        self._used_row[self.cy] = True
        if self.cx + width >= self.cols:
            self.cx = self.cols - 1
            self._wrap_next = True
        else:
            self.cx += width

    def _insert_cells(self, count: int) -> None:
        row = self.screen[self.cy]
        for _ in range(min(count, self.cols - self.cx)):
            row.insert(self.cx, Cell.blank())
            row.pop()

    def _delete_cells(self, count: int) -> None:
        row = self.screen[self.cy]
        for _ in range(min(count, self.cols - self.cx)):
            if self.cx < self.cols:
                row.pop(self.cx)
                row.append(Cell.blank())

    def _erase_cells(self, count: int) -> None:
        row = self.screen[self.cy]
        for index in range(self.cx, min(self.cols, self.cx + count)):
            row[index] = Cell.blank()

    def _erase_line(self, which: int) -> None:
        row = self.screen[self.cy]
        start = 0 if which in (1, 2) else self.cx
        end = self.cx + 1 if which == 1 else self.cols
        for index in range(start, end):
            row[index] = Cell.blank()
        self._used_row[self.cy] = any(not _empty(cell) for cell in row)

    def _erase_display(self, which: int) -> None:
        if which == 3:
            self.history.clear()
            which = 2
        if which == 2:
            self.screen = [self._blank() for _ in range(self.rows)]
            self._used_row = [False] * self.rows
            return
        self._erase_line(0 if which == 0 else 1)
        rows = range(self.cy + 1, self.rows) if which == 0 else range(0, self.cy)
        for index in rows:
            self.screen[index] = self._blank()
            self._used_row[index] = False

    def _insert_lines(self, count: int) -> None:
        if not self.top <= self.cy <= self.bottom:
            return
        for _ in range(min(count, self.bottom - self.cy + 1)):
            self.screen.pop(self.bottom)
            self.screen.insert(self.cy, self._blank())
            self._used_row.pop(self.bottom)
            self._used_row.insert(self.cy, False)

    def _delete_lines(self, count: int) -> None:
        if not self.top <= self.cy <= self.bottom:
            return
        for _ in range(min(count, self.bottom - self.cy + 1)):
            self.screen.pop(self.cy)
            self.screen.insert(self.bottom, self._blank())
            self._used_row.pop(self.cy)
            self._used_row.insert(self.bottom, False)

    def _scroll_region(self, params: list[int]) -> None:
        top = _count(params[:1]) - 1
        bottom = (_count(params[1:2]) if len(params) > 1 else self.rows) - 1
        if 0 <= top < bottom < self.rows:
            self.top, self.bottom = top, bottom
            self.cx, self.cy = 0, self.top if self.origin_mode else 0

    def _set_alternate(self, enable: bool, *, save_cursor: bool) -> None:
        if enable == self._alt:
            return
        if save_cursor:
            if enable:
                self._saved = (self.cx, self.cy, replace(self.pen))
            elif self._saved is not None:
                self.cx, self.cy, pen = self._saved
                self.pen = pen
        held = (self.screen, self._used_row, self.cx, self.cy, self.top, self.bottom)
        self.screen, self._used_row, self.cx, self.cy, self.top, self.bottom = self._main or (
            [self._blank() for _ in range(self.rows)],
            [False] * self.rows,
            0,
            0,
            0,
            self.rows - 1,
        )
        self._main = held if enable else None
        self._alt = enable
        self._wrap_next = False

    def _sgr(self, params: list[int]) -> None:
        index = 0
        while index < len(params):
            code = params[index]
            index += 1
            if code == 0:
                self.pen.reset()
            elif code == 1:
                self.pen.bold = True
            elif code == 4:
                self.pen.underline = True
            elif code == 7:
                self.pen.inverse = True
            elif code == 8:
                self.pen.hidden = True
            elif code == 22:
                self.pen.bold = False
            elif code == 24:
                self.pen.underline = False
            elif code == 27:
                self.pen.inverse = False
            elif code == 28:
                self.pen.hidden = False
            elif code == 39:
                self.pen.fg = None
            elif code == 49:
                self.pen.bg = None
            elif 30 <= code <= 37:
                self.pen.fg = code - 30
            elif 40 <= code <= 47:
                self.pen.bg = code - 40
            elif 90 <= code <= 97:
                self.pen.fg = code - 90 + 8
            elif 100 <= code <= 107:
                self.pen.bg = code - 100 + 8
            elif code in (38, 48) and index < len(params):
                color, index = _extended_color(params, index)
                if color is not None:
                    if code == 38:
                        self.pen.fg = color
                    else:
                        self.pen.bg = color

    def _blank(self) -> list[Cell]:
        return [Cell.blank() for _ in range(self.cols)]

    @staticmethod
    def _fit(row: list[Cell], cols: int) -> list[Cell]:
        row = list(row[:cols])
        row.extend(Cell.blank() for _ in range(cols - len(row)))
        return row


def _count(params: list[int]) -> int:
    """A cursor count: a missing or zero parameter means 1."""
    return params[0] if params and params[0] > 0 else 1


def _which(params: list[int]) -> int:
    return params[0] if params else 0


def _extended_color(params: list[int], index: int) -> tuple[Color, int]:
    kind = params[index]
    index += 1
    if kind == 5 and index < len(params):
        return params[index] & 255, index + 1
    if kind == 2 and index + 2 < len(params):
        red, green, blue = (value & 255 for value in params[index : index + 3])
        return (red, green, blue), index + 3
    return None, index


def _empty(cell: Cell) -> bool:
    return cell.char in ("", " ") and cell.fg is None and cell.bg is None and not cell.cont
