"""VT screen: control sequences update the grid instead of showing up as text."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from etools.ui.widgets.vt_screen import VtScreen  # noqa: E402

# What a Linux bash prompt sends around every redraw.
_PROMPT = b"\r\r\n\x1b[?2004l\r\x1b[?2004hunitx@unitx:~$ "


def test_bracketed_paste_and_carriage_return_do_not_become_text():
    screen = VtScreen()
    screen.feed(_PROMPT * 3)
    assert "[?2004" not in screen.plain()
    assert screen.bracketed_paste
    lines = screen.plain().split("\n")
    assert lines.count("unitx@unitx:~$") == 3
    # A redraw is one new row, not a blank row plus the prompt.
    assert lines[-3:] == ["unitx@unitx:~$"] * 3


def test_command_echo_and_reply_stay_on_their_own_rows():
    screen = VtScreen()
    screen.feed(_PROMPT)
    screen.feed(b"ls")
    screen.feed(b"\r\r\n\x1b[?2004l\rDesktop  Documents\tPublic")
    screen.feed(b"\r\r\n\x1b[?2004hunitx@unitx:~$ ")
    lines = [line for line in screen.plain().split("\n") if line]
    assert lines[0] == "unitx@unitx:~$ ls"
    assert lines[-1] == "unitx@unitx:~$"
    # A tab is a cursor move, so the columns land on the next stop.
    assert lines[1].startswith("Desktop  Documents") and lines[1].endswith("Public")
    assert "\t" not in lines[1]
    assert "\x1b" not in screen.plain()


def test_escape_split_across_reads_is_still_consumed():
    screen = VtScreen()
    for chunk in (b"\x1b[?20", b"04hready\r\n"):
        screen.feed(chunk)
    assert screen.plain() == "ready"
    assert screen.bracketed_paste


def test_cursor_motion_erase_and_color():
    screen = VtScreen(cols=20, rows=6)
    screen.feed(b"\x1b[1;31mRED\x1b[0m\r\n\x1b[2;1H!\x1b[K")
    assert screen.screen[0][0].char == "R"
    assert screen.screen[0][0].fg == 1
    assert screen.screen[0][0].bold
    assert screen.plain().split("\n")[0] == "RED"
    assert screen.plain().split("\n")[1] == "!"
    assert screen.screen[1][1].char == " "


def test_scrollback_keeps_lines_that_scroll_off():
    screen = VtScreen(cols=10, rows=4, scrollback=20)
    screen.feed(b"a\r\n" * 6)
    assert screen.plain().split("\n") == ["a"] * 6


def test_host_queries_are_answered_and_not_printed():
    screen = VtScreen()
    screen.feed(b"\x1b[6n\x1b[5n\x1b[c")
    assert screen.plain() == ""
    assert screen.take_reply() == b"\x1b[1;1R\x1b[0n\x1b[?6c"
    assert screen.take_reply() == b""


def test_alternate_screen_restores_the_shell():
    screen = VtScreen(cols=10, rows=4)
    screen.feed(b"keep\x1b[?1049h\x1b[Hvim\x1b[?1049l")
    assert "vim" not in screen.plain()
    assert screen.plain() == "keep"


def test_utf8_arrives_split_and_wide_characters_take_two_columns():
    screen = VtScreen(cols=10, rows=3)
    text = "中文".encode()
    screen.feed(text[:1])
    screen.feed(text[1:])
    assert screen.plain() == "中文"
    assert screen.cx == 4  # two characters, two columns each


def test_widget_paints_the_prompt_without_the_control_bytes(qapp):
    from etools.ui.widgets.terminal_view import TerminalView

    view = TerminalView()
    view.resize(600, 300)
    view.show()
    qapp.processEvents()
    view.feed(_PROMPT + b"ls\r\r\n\x1b[?2004l\rok\r\r\n\x1b[?2004hunitx@unitx:~$ ")
    view.flush()
    text = view.toPlainText()
    assert "[?2004" not in text
    assert "\x1b" not in text
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    assert lines == ["unitx@unitx:~$ ls", "ok", "unitx@unitx:~$"]
    view.close()


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("end", [b"\x07", b"\x1b\\"])
def test_split_osc_title_is_consumed(end):
    screen = VtScreen()
    for byte in b"\x1b]0;user@board" + end + b"ready":
        screen.feed(bytes([byte]))
    assert screen.plain() == "ready"


def test_resize_inside_alternate_screen_keeps_main_grid_and_saved_cursor_valid():
    screen = VtScreen(cols=30, rows=6)
    screen.feed(b"1\r\n2\r\n3\r\n4\r\n5\r\n6\x1b[?1049hvim")
    screen.resize(10, 3)
    screen.feed(b"\x1b[?1049l!")
    assert screen.plain().splitlines() == ["1", "2", "3", "4", "5", "6!"]
    screen.feed(b"\x1b7")
    screen.resize(5, 1)
    screen.feed(b"\x1b8X")
    assert screen.plain().endswith("6!X")
    screen.feed(b"\x1b[?1049h")
    assert "vim" not in screen.plain()


def test_noisy_control_sequences_have_bounded_state_and_recover():
    screen = VtScreen(cols=12, rows=3)
    screen.feed(b"\x1b[" + b"9" * 5000 + b"m")
    screen.feed(b"\x1b[" + b";" * 5000 + b"m")
    assert len(screen._params) <= 64
    screen.feed(b"\x1b[999999999L\x1b[999999999P\x1b[HOK")
    assert screen.screen[0][0].char == "O"
