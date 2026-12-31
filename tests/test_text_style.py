"""Right-click text style (font / size / colors) for receive panes (offscreen)."""

from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QColor, QFont  # noqa: E402
from PySide6.QtWidgets import QMenu, QPlainTextEdit  # noqa: E402

from etools.ui.widgets import text_style  # noqa: E402
from etools.ui.widgets.text_style import (  # noqa: E402
    MAX_SIZE,
    MIN_SIZE,
    SCHEMES,
    TextStyle,
    TextStyler,
)


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _view(name: str = "logView") -> QPlainTextEdit:
    view = QPlainTextEdit()
    view.setObjectName(name)
    return view


def _menu_actions(menu: QMenu) -> dict[str, object]:
    return {a.text(): a for a in menu.actions() if a.text()}


# -- model --------------------------------------------------------------------------


def test_style_defaults_and_declarations(qapp):
    assert TextStyle().is_default
    assert TextStyle().declarations() == ""
    style = TextStyle(family="Fira Code", size=13, fg="#33FF66", bg="#0C0C0C")
    css = style.declarations()
    assert 'font-family: "Fira Code";' in css
    assert "font-size: 13pt;" in css
    assert "color: #33FF66;" in css
    assert "background: #0C0C0C;" in css


def test_background_alone_gets_readable_text(qapp):
    assert "color: #111111;" in TextStyle(bg="#FFFFFF").declarations()
    assert "color: #EEEEEE;" in TextStyle(bg="#101010").declarations()
    # An explicit text color always wins over the automatic one.
    assert "color: #FF0000;" in TextStyle(fg="#FF0000", bg="#FFFFFF").declarations()


def test_loader_rejects_malformed_and_unsafe_values(qapp):
    assert TextStyle.from_dict("nope").is_default
    assert TextStyle.from_dict(None).is_default
    style = TextStyle.from_dict(
        {"family": 'Evil"; } QWidget { color: red', "size": 9999, "fg": "not-a-color", "bg": "red"}
    )
    assert not any(ch in style.family for ch in '"{};')
    assert style.size == MAX_SIZE
    assert style.fg == ""
    assert style.bg == "#FF0000"
    assert TextStyle.from_dict({"size": 2}).size == MIN_SIZE
    assert TextStyle.from_dict({"size": 0}).size == 0
    assert TextStyle.from_dict({"size": "x"}).size == 0


def test_dict_round_trip(qapp):
    style = TextStyle(family="Consolas", size=12, fg="#112233", bg="#FFEEDD")
    assert TextStyle.from_dict(style.to_dict()) == style


# -- styler -------------------------------------------------------------------------


def test_styler_applies_font_sheet_and_resets(qapp):
    # The styler is created before the widget is ever shown, as in the real pages.
    view = _view()
    styler = TextStyler(view)
    styler.set_style(TextStyle(family="DejaVu Sans Mono", size=15, fg="#33FF66", bg="#0C0C0C"))
    sheet = view.styleSheet()
    assert "QPlainTextEdit#logView" in sheet
    assert "font-size: 15pt;" in sheet and "background: #0C0C0C;" in sheet
    view.ensurePolished()  # the style sheet font resolves when the widget is polished
    assert view.font().pointSize() == 15
    assert view.font().family() == "DejaVu Sans Mono"

    styler.reset()
    assert view.styleSheet() == ""
    assert styler.style.is_default
    # Reset hands the font back to whatever the theme gives an untouched view.
    untouched = _view()
    untouched.ensurePolished()
    view.ensurePolished()
    assert view.font().family() == untouched.font().family()
    assert view.font().pointSize() == untouched.font().pointSize()
    assert view.font().pixelSize() == untouched.font().pixelSize()


def test_reset_restores_theme_font_under_a_global_stylesheet(qapp):
    """Regression: reset must not pin the pre-polish font over the theme's font."""
    from etools.ui.styles import apply_stylesheet, build_stylesheet

    apply_stylesheet(qapp, build_stylesheet("dark"))
    try:
        view = _view()
        styler = TextStyler(view)
        styler.set_style(TextStyle(family="DejaVu Sans Mono", size=15))
        view.show()
        qapp.processEvents()
        assert view.font().pointSize() == 15
        styler.reset()
        qapp.processEvents()

        untouched = _view()
        untouched.show()
        qapp.processEvents()
        assert view.font().family() == untouched.font().family()
        assert view.font().pixelSize() == untouched.font().pixelSize()
        assert view.fontMetrics().height() == untouched.fontMetrics().height()
    finally:
        apply_stylesheet(qapp, "")


def test_styler_keeps_owner_base_sheet_under_custom_style(qapp):
    view = _view()
    styler = TextStyler(view)
    styler.set_base_sheet("QPlainTextEdit#logView { background: #CCE8CF; }")
    assert view.styleSheet() == "QPlainTextEdit#logView { background: #CCE8CF; }"
    styler.set_style(TextStyle(bg="#000000"))
    sheet = view.styleSheet()
    # The user's color is declared after the base one, so it wins.
    assert sheet.index("#CCE8CF") < sheet.index("#000000")
    styler.reset()
    assert view.styleSheet() == "QPlainTextEdit#logView { background: #CCE8CF; }"


def test_style_persists_per_scope(qapp):
    first = TextStyler(_view())
    first.bind("traffic.t1")
    first.set_style(TextStyle(size=14, fg="#ABCDEF", bg="#010203"))

    from etools.config import get_config

    saved = get_config().extra["ui"]["traffic.t1"]["text_style"]
    assert saved == {"family": "", "size": 14, "fg": "#ABCDEF", "bg": "#010203"}

    # A fresh view bound to the same scope (a restart) comes back styled.
    again_view = _view()
    again = TextStyler(again_view)
    again.bind("traffic.t1")
    assert again.style == TextStyle(size=14, fg="#ABCDEF", bg="#010203")
    assert "font-size: 14pt;" in again_view.styleSheet()

    # Another scope is unaffected.
    other = TextStyler(_view())
    other.bind("traffic.t2")
    assert other.style.is_default


def test_reset_is_saved_too(qapp):
    styler = TextStyler(_view())
    styler.bind("traffic.t3")
    styler.set_style(TextStyle(size=20))
    styler.reset()
    again = TextStyler(_view())
    again.bind("traffic.t3")
    assert again.style.is_default


def test_corrupt_saved_value_falls_back_to_default(qapp):
    from etools.ui.persist import store_value

    store_value("traffic.bad", "text_style", ["not", "a", "dict"])
    styler = TextStyler(_view())
    styler.bind("traffic.bad")
    assert styler.style.is_default


def test_same_scope_stays_in_sync_and_apply_all_reaches_others(qapp):
    a, b, c = TextStyler(_view()), TextStyler(_view()), TextStyler(_view())
    a.bind("sync.one")
    b.bind("sync.one")
    c.bind("sync.two")
    a.set_style(TextStyle(size=18))
    assert b.style.size == 18  # same scope follows
    assert c.style.size == 0  # a different scope does not

    a.apply_to_all()
    assert c.style.size == 18


def test_dead_views_are_dropped_from_the_registry(qapp):
    import gc

    view = _view()
    styler = TextStyler(view)
    assert styler in TextStyler.live()
    del styler, view
    gc.collect()
    assert all(item is not None for item in TextStyler.live())


# -- menu ---------------------------------------------------------------------------


def test_right_click_opens_menu_with_style_actions(qapp, monkeypatch):
    view = _view()
    styler = TextStyler(view)
    shown: list[QMenu] = []
    monkeypatch.setattr(text_style, "_exec_menu", lambda menu, pos: shown.append(menu))

    view.customContextMenuRequested.emit(QPoint(3, 3))  # what a right-click raises
    assert len(shown) == 1
    top = _menu_actions(shown[0])
    assert {"复制", "全选", "文本样式"} <= set(top)

    sub = top["文本样式"].menu()
    items = _menu_actions(sub)
    assert {
        "字体…",
        "字号",
        "文字颜色…",
        "背景颜色…",
        "配色方案",
        "恢复默认",
        "应用到所有收发区",
    } <= set(items)
    assert not items["恢复默认"].isEnabled()  # already default
    del styler


def test_menu_actions_change_the_style(qapp, monkeypatch):
    view = _view()
    styler = TextStyler(view)
    menu = QMenu()
    styler.populate(menu)
    items = _menu_actions(menu)

    # Quick size menu.
    sizes = _menu_actions(items["字号"].menu())
    assert sizes["默认"].isChecked()
    sizes["16 pt"].trigger()
    assert styler.style.size == 16

    # Color dialogs (patched): text, then background.
    monkeypatch.setattr(text_style, "_pick_color", lambda *a: QColor("#33ff66"))
    items["文字颜色…"].trigger()
    assert styler.style.fg == "#33FF66"
    monkeypatch.setattr(text_style, "_pick_color", lambda *a: QColor("#0c0c0c"))
    items["背景颜色…"].trigger()
    assert styler.style.bg == "#0C0C0C"

    # Cancelling a dialog changes nothing.
    monkeypatch.setattr(text_style, "_pick_color", lambda *a: QColor())
    items["背景颜色…"].trigger()
    assert styler.style.bg == "#0C0C0C"

    # Font dialog supplies family and size.
    font = QFont("DejaVu Serif")
    font.setPointSize(13)
    monkeypatch.setattr(text_style, "_pick_font", lambda *a: (True, font))
    items["字体…"].trigger()
    assert styler.style.family == font.family() and styler.style.size == 13
    monkeypatch.setattr(text_style, "_pick_font", lambda *a: (False, QFont()))
    items["字体…"].trigger()
    assert styler.style.size == 13

    # A fresh menu now offers "reset", which restores the default look.
    menu2 = QMenu()
    styler.populate(menu2)
    again = _menu_actions(menu2)
    assert again["恢复默认"].isEnabled()
    again["恢复默认"].trigger()
    assert styler.style.is_default
    assert view.styleSheet() == ""


def test_scheme_menu_sets_both_colors_and_marks_current(qapp):
    styler = TextStyler(_view())
    menu = QMenu()
    styler.populate(menu)
    schemes = _menu_actions(_menu_actions(menu)["配色方案"].menu())
    assert len(schemes) == len(SCHEMES)
    schemes["终端（黑底绿字）"].trigger()
    assert (styler.style.fg, styler.style.bg) == ("#33FF66", "#0C0C0C")

    menu2 = QMenu()
    styler.populate(menu2)
    schemes2 = _menu_actions(_menu_actions(menu2)["配色方案"].menu())
    assert schemes2["终端（黑底绿字）"].isChecked()
    assert not schemes2["纸张（白底黑字）"].isChecked()


def test_every_menu_label_has_both_languages(qapp):
    from etools.i18n_catalog import textstyle

    assert set(textstyle.ZH) == set(textstyle.EN)
    for scheme_id, _fg, _bg in SCHEMES:
        assert f"text.scheme.{scheme_id}" in textstyle.ZH


# -- integration with the real receive panes -----------------------------------------


def test_traffic_view_style_saved_under_its_page_scope(qapp):
    from etools.ui.widgets.traffic_view import TrafficView

    view = TrafficView()
    view.remember("serialx")
    view.styler.set_style(TextStyle(size=17, fg="#FFB000", bg="#1A1100"))
    assert "font-size: 17pt;" in view.view.styleSheet()

    restarted = TrafficView()
    restarted.remember("serialx")
    assert restarted.styler.style == TextStyle(size=17, fg="#FFB000", bg="#1A1100")
    assert "background: #1A1100;" in restarted.view.styleSheet()

    # A different page keeps its own look.
    other = TrafficView()
    other.remember("ethernetx")
    assert other.styler.style.is_default


def test_traffic_view_eye_care_and_custom_style_coexist(qapp):
    from etools.ui.styles import CONSOLES, build_stylesheet
    from etools.ui.widgets.traffic_view import TrafficView

    view = TrafficView()
    view.show()
    try:
        view._apply_eye_care(True)
        for name in ("light", "dark"):
            view.setStyleSheet(build_stylesheet(name))
            qapp.processEvents()
            assert view.view.palette().base().color() == QColor(CONSOLES[name].soft)
        view.styler.set_style(TextStyle(bg="#202020"))
        assert view.view.palette().base().color() == QColor("#202020")
        view._apply_eye_care(False)
        assert view.view.palette().base().color() == QColor("#202020")
        view.styler.reset()
        assert view.view.palette().base().color() == QColor(CONSOLES["dark"].base)
    finally:
        view.shutdown()
        view.close()


def test_traffic_direction_colors_preserve_payload_and_follow_theme(qapp):
    from etools.ui.styles import CONSOLES, build_stylesheet
    from etools.ui.widgets.send_edit import SendEdit
    from etools.ui.widgets.traffic_view import TrafficView

    view = TrafficView()
    view.show()
    send = SendEdit()
    send.show()
    try:
        view._apply_eye_care(False)
        view.append_rx(b"payload TX\n", "peer")
        view.append_tx(b"hello\n", "peer")
        view._flush()
        plain = view.to_plain_text()
        for name in ("dark", "light"):
            send.setStyleSheet(build_stylesheet(name))
            view.setStyleSheet(build_stylesheet(name))
            qapp.processEvents()
            colors = CONSOLES[name]
            assert send.palette().base().color() == QColor(colors.input)
            assert view.view.palette().text().color() == QColor(colors.ink)
            assert view.view.palette().highlight().color() == QColor(colors.selection)
            for row, tag in enumerate(("RX", "TX")):
                block = view.view.document().findBlockByNumber(row)
                formats = block.layout().formats()
                start = block.text().index(tag)
                assert any(
                    f.start == start
                    and f.length == 2
                    and f.format.foreground().color() == QColor(getattr(colors, tag.lower()))
                    for f in formats
                )
            assert view.to_plain_text() == plain
            for n in (1, 4, 5):
                send.setText("\n".join(["abc"] * n))
                qapp.processEvents()
                assert (send.verticalScrollBar().maximum() > 0) == (n > 4)
        view.styler.set_style(TextStyle(fg="#18315F", bg="#FFFFFF"))
        assert not view.view.document().firstBlock().layout().formats()
        view.styler.reset()
        qapp.processEvents()
        assert view.view.document().firstBlock().layout().formats()
        view.ts_check.setChecked(False)
        assert not view.view.document().firstBlock().layout().formats()
    finally:
        send.close()
        view.shutdown()
        view.close()


def test_default_console_contrast():
    from etools.ui.styles import CONSOLES
    from etools.ui.widgets.terminal_view import _ANSI_DARK, _ANSI_LIGHT

    def luminance(value):
        rgb = QColor(value).getRgbF()[:3]
        linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]
        return sum(v * w for v, w in zip(linear, (0.2126, 0.7152, 0.0722), strict=True))

    def check(ink, base):
        lo, hi = sorted([luminance(ink), luminance(base)])
        assert (hi + 0.05) / (lo + 0.05) >= 4.5, (ink, base)

    for name, c in CONSOLES.items():
        for base in (c.base, c.soft):
            for ink in (c.ink, c.meta, c.rx, c.tx):
                check(ink, base)
        for ink in _ANSI_DARK if name == "dark" else _ANSI_LIGHT:
            check(ink, c.base)
        check(c.ink, c.input)
        check(c.selected, c.selection)
        check(c.matched, c.match)


def test_traffic_view_still_renders_after_restyle(qapp):
    from etools.ui.widgets.traffic_view import TrafficView

    view = TrafficView()
    view.styler.set_style(TextStyle(family="DejaVu Sans Mono", size=12))
    view.append_rx(b"hello\r\n")
    view._flush()
    assert "hello" in view.to_plain_text()


def test_terminal_view_remembers_style(qapp):
    from etools.ui.widgets.terminal_view import TerminalView

    term = TerminalView(interactive=True)
    term.remember("terminal.test")
    term.styler.set_style(TextStyle(size=15, bg="#000000"))
    again = TerminalView()
    again.remember("terminal.test")
    assert again.styler.style == TextStyle(size=15, bg="#000000")


def test_rtt_and_swo_channel_views_get_the_menu(qapp):
    from etools.ui.widgets.rtt_panel import RttPanel
    from etools.ui.widgets.swo_panel import SwoPanel

    rtt = RttPanel()
    rtt._on_channels(2, 1)
    assert all(v.contextMenuPolicy().name == "CustomContextMenu" for v in rtt._views)
    rtt._views[0].findChild(TextStyler).set_style(TextStyle(size=16))
    # The second channel of the same panel follows (shared scope).
    assert rtt._views[1].findChild(TextStyler).style.size == 16

    swo = SwoPanel()
    swo._build_channel_tabs({0, 1})
    assert all(v.contextMenuPolicy().name == "CustomContextMenu" for v in swo._views.values())


def test_apply_all_ignores_deleted_qt_views_with_live_python_references(qapp):
    from PySide6.QtCore import QEvent

    view = _view()
    stale = TextStyler(view)
    view.deleteLater()
    qapp.sendPostedEvents(view, QEvent.Type.DeferredDelete)
    assert stale not in TextStyler.live()
    current = TextStyler(_view())
    current.apply_to_all()


@pytest.mark.parametrize("enabled", [False, True])
def test_theme_switch_protects_widget_enumeration_and_restores_gc(enabled):
    import gc

    from etools.ui.styles import apply_stylesheet

    class App:
        def styleSheet(self):
            return ""

        def topLevelWidgets(self):
            assert not gc.isenabled()
            return []

        def setStyleSheet(self, sheet):
            assert not gc.isenabled()
            raise RuntimeError("style failure")

    previous = gc.isenabled()
    try:
        (gc.enable if enabled else gc.disable)()
        with pytest.raises(RuntimeError, match="style failure"):
            apply_stylesheet(App(), "dark")
        assert gc.isenabled() == enabled
    finally:
        (gc.enable if previous else gc.disable)()
