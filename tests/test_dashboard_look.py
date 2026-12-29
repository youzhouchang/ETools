"""Dashboard appearance: scale, limits, styles, live property editing."""

from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from etools.core.dashboard import (  # noqa: E402
    DashWidget,
    assess,
    effective_style,
    format_value,
    normalize_color,
    project_from_json,
    project_to_json,
    transform,
    zones,
)


def test_assess_reports_level_and_direction():
    spec = DashWidget(warn_low=3.4, crit_low=3.2, warn_high=60, crit_high=80)
    assert assess(spec, 50) == ("ok", "")
    assert assess(spec, 60) == ("warn", "high")
    assert assess(spec, 80) == ("crit", "high")
    assert assess(spec, 3.3) == ("warn", "low")
    assert assess(spec, 3.2) == ("crit", "low")
    assert assess(spec, float("nan")) == ("ok", "")
    assert assess(DashWidget(), 1e9) == ("ok", "")


def test_transform_applies_scale_and_offset():
    spec = DashWidget(scale=0.001, offset=-1.0)
    assert transform(spec, 3000) == pytest.approx(2.0)
    assert transform(DashWidget(scale=float("inf")), 1.0) is None


def test_format_value_uses_fixed_decimals_when_set():
    assert format_value(DashWidget(decimals=2), 3.14159) == "3.14"
    assert format_value(DashWidget(decimals=0), 2.6) == "3"
    assert format_value(DashWidget(), 123.456789) == "123.5"
    assert format_value(DashWidget(), float("nan")) == "—"


def test_zones_cover_the_alert_ranges():
    spec = DashWidget(minimum=0, maximum=200, warn_high=140, crit_high=170)
    assert zones(spec) == [(0.7, 0.85, "warn"), (0.85, 1.0, "crit")]
    low = DashWidget(minimum=0, maximum=100, warn_low=30, crit_low=10)
    assert zones(low) == [(0.0, 0.1, "crit"), (0.1, 0.3, "warn")]
    assert zones(DashWidget(minimum=5, maximum=5, warn_high=1)) == []
    assert zones(DashWidget()) == []


def test_normalize_color_and_style():
    assert normalize_color("#ABC") == "#aabbcc"
    assert normalize_color("#3B9EFF") == "#3b9eff"
    assert normalize_color("red") == ""
    assert normalize_color("#12345") == ""
    assert effective_style(DashWidget(type="gauge")) == "arc"
    assert effective_style(DashWidget(type="gauge", style="half")) == "half"
    assert effective_style(DashWidget(type="gauge", style="vertical")) == "arc"
    assert effective_style(DashWidget(type="bar", style="vertical")) == "vertical"
    assert effective_style(DashWidget(type="value")) == ""


def test_look_properties_round_trip_through_json():
    spec = DashWidget(
        type="gauge",
        title="Speed",
        style="half",
        decimals=1,
        scale=0.5,
        offset=2.0,
        color="#3ddc97",
        warn_high=140,
        crit_high=170,
        ticks=False,
        history=300,
        on_text="RUN",
    )
    loaded = project_from_json(project_to_json([spec]))[0]
    for name in (
        "style",
        "decimals",
        "scale",
        "offset",
        "color",
        "warn_high",
        "crit_high",
        "ticks",
        "history",
        "on_text",
    ):
        assert getattr(loaded, name) == getattr(spec, name), name
    assert loaded.warn_low is None and loaded.crit_low is None


def test_old_project_files_load_with_defaults():
    old = json.dumps({"version": 2, "widgets": [{"type": "gauge", "title": "T", "bind": "t"}]})
    spec = project_from_json(old)[0]
    assert (spec.decimals, spec.scale, spec.offset, spec.color) == (-1, 1.0, 0.0, "")
    assert spec.warn_high is None and spec.sparkline is True and spec.style == ""


def test_hostile_values_in_a_project_file_are_sanitised():
    raw = json.dumps(
        {
            "version": 3,
            "widgets": [
                {
                    "type": "bar",
                    "style": "spiral",
                    "color": "url(javascript:1)",
                    "decimals": 99,
                    "history": 10**9,
                    "scale": "NaN",
                    "warn_high": "inf",
                    "crit_low": "abc",
                    "on_text": "x" * 500,
                }
            ],
        }
    )
    spec = project_from_json(raw)[0]
    assert spec.style == "" and spec.color == ""
    assert spec.decimals == 8 and spec.history == 2000
    assert spec.scale == 1.0 and spec.warn_high is None and spec.crit_low is None
    assert len(spec.on_text) <= 24


@pytest.fixture
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_card_converts_and_flags_a_breach(qapp):
    from etools.ui.widgets.dashboard_cards import DashCard

    spec = DashWidget(
        type="value", bind="adc", unit="V", scale=0.001, decimals=2, warn_high=2.5, crit_high=3.0
    )
    card = DashCard(spec)
    card.resize(240, 140)
    card.show()
    card.push({"adc": 1200})
    assert card._value.text() == "1.20 V" and card.level == "ok"
    assert not card.badge.isVisible()
    card.push({"adc": 2600})
    assert card.level == "warn" and card.badge.isVisible()
    card.push({"adc": 3500})
    assert card.level == "crit"
    card.grab()
    card.push({"adc": 100})
    assert card.level == "ok" and not card.badge.isVisible()
    card.close()


@pytest.mark.parametrize(
    "spec",
    [
        DashWidget(type="gauge", style="arc", warn_high=70, crit_high=90),
        DashWidget(type="gauge", style="half"),
        DashWidget(type="gauge", style="ring", color="#ff8800"),
        DashWidget(type="bar", style="horizontal", warn_low=20),
        DashWidget(type="bar", style="vertical"),
        DashWidget(type="lamp", on_text="RUN", off_text="STOP"),
        DashWidget(type="value", sparkline=True),
    ],
)
def test_every_style_paints_before_and_after_data(qapp, spec):
    from etools.ui.widgets.dashboard_cards import DashCard

    card = DashCard(spec)
    for size in ((260, 200), (110, 80)):
        card.resize(*size)
        card.show()
        card.grab()
        for step in range(8):
            card.push({"1": step * 12.5})
            card.grab()
    card.close()


def test_page_edits_the_selected_card_live(qapp, monkeypatch):
    import etools.ui.tools.dashboard_page as dash_mod

    monkeypatch.setattr(dash_mod, "save_tool_prefs", lambda *_a, **_k: None)
    monkeypatch.setattr(dash_mod, "load_tool_prefs", lambda *_a, **_k: {})
    page = dash_mod.DashboardPage()
    page.lua_add({"type": "gauge", "title": "Speed", "bind": "s", "min": 0, "max": 200})
    page.lua_add({"type": "value", "title": "Temp", "bind": "t"})
    page.table.selectRow(0)
    assert page.style_combo.count() == 3 and page.style_combo.isVisibleTo(page)
    cards_before = list(page.canvas.cards)

    page.style_combo.setCurrentIndex(page.style_combo.findData("half"))
    page.limit_edits["warn_high"].setText("140")
    page.limit_edits["warn_high"].editingFinished.emit()
    page.color_edit.setText("#3ddc97")
    page.color_edit.editingFinished.emit()
    spec = page._items[0]
    assert (spec.style, spec.warn_high, spec.color) == ("half", 140.0, "#3ddc97")
    # Only the edited card was rebuilt, and the kind and layout stayed.
    assert page.canvas.cards[0] is not cards_before[0]
    assert page.canvas.cards[1] is cards_before[1]
    assert spec.type == "gauge" and spec.bind == "s"

    page.limit_edits["warn_high"].setText("")
    page.limit_edits["warn_high"].editingFinished.emit()
    assert page._items[0].warn_high is None

    page.table.selectRow(1)
    assert not page.style_combo.isVisibleTo(page)
    assert page.spark_check.isVisibleTo(page) and not page.ticks_check.isVisibleTo(page)
    page.close()


def test_lua_add_accepts_look_options(qapp, monkeypatch):
    import etools.ui.tools.dashboard_page as dash_mod

    monkeypatch.setattr(dash_mod, "save_tool_prefs", lambda *_a, **_k: None)
    monkeypatch.setattr(dash_mod, "load_tool_prefs", lambda *_a, **_k: {})
    page = dash_mod.DashboardPage()
    page.lua_add(
        {
            "type": "gauge",
            "bind": "s",
            "style": "ring",
            "decimals": 1,
            "scale": 0.1,
            "color": "#abc",
            "warn_high": 70,
            "crit_high": 90,
        }
    )
    spec = page._items[0]
    assert (spec.style, spec.decimals, spec.scale, spec.color) == ("ring", 1, 0.1, "#aabbcc")
    assert (spec.warn_high, spec.crit_high) == (70.0, 90.0)
    with pytest.raises(ValueError):
        page.lua_add({"type": "gauge", "scale": float("inf")})
    page.close()


@pytest.fixture
def monitor(qapp, monkeypatch):
    import etools.ui.tools.dashboard_page as dash_mod

    monkeypatch.setattr(dash_mod, "save_tool_prefs", lambda *_a, **_k: None)
    monkeypatch.setattr(dash_mod, "load_tool_prefs", lambda *_a, **_k: {})
    page = dash_mod.DashboardPage()
    page.resize(1080, 720)
    page.show()
    page.canvas.start.click()
    qapp.processEvents()
    yield page
    page.shutdown()
    page.close()
    page.deleteLater()
    qapp.processEvents()


def test_monitor_layout_is_non_destructive(monitor, qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    page = monitor
    original = project_to_json(page._items)
    assert len(page.canvas.cards) == 3 and page.canvas.monitor
    assert page.splitter.widget(0).isHidden()
    page._show_frame({"x": 1, "y": 2, "z": 3})
    card = page.canvas.cards[1]
    QTest.mouseClick(card, Qt.LeftButton)
    assert page.trend.card is card and card.samples[-1][1] == 2
    QTest.keyClick(page.canvas.cards[2], Qt.Key_Space)
    assert page.trend.card is page.canvas.cards[2]
    page.resize(720, 520)
    qapp.processEvents()
    assert not page.canvas.cards[0].geometry().intersects(card.geometry())
    assert not card.grip.isVisible()
    page.view_btn.click()
    qapp.processEvents()
    assert card.grip.isVisible() and not page.trend.isVisible()
    assert original == project_to_json(page._items)


def test_monitor_hold_and_dropouts(monitor):
    page = monitor
    card = page.canvas.cards[0]
    assert card.freshness(0, False) == "wait"
    page._show_frame({"v": 3.3})
    stamp = card.last_sample
    page.hold_btn.click()
    for n in range(200):
        page._show_frame({"v": n})
    assert card.freshness(stamp + 4, True) == "held"
    assert len(card.samples) == 1 and card.samples[-1][1] == 3.3
    page.hold_btn.click()
    assert len(card.samples) == 2 and card.samples[-1][1] == 199
    assert card.freshness(card.last_sample + 4, False) == "stale"
    page.lua_source("protocol")
    assert not page.canvas.cards[0].samples


def test_monitor_protocol_scaling_and_bounded_trace(monitor):
    page = monitor
    page.lua_source("protocol")
    page._items[0].bind = "A.mv"
    page._items[0].scale = 0.001
    page._items[0].warn_high = 3
    page._items[1].bind = "B.mv"
    page._rebuild()
    a, b = page.canvas.cards[:2]
    for n in range(401):
        page.protocol_frame({"A.mv": 3000 + n})
    assert a.level == "warn" and a.samples[-1][1] == pytest.approx(3.4)
    assert len(a.samples) == 300 and b.last_sample is None
    page.trend.cursor_x = 155
    page.trend.grab()
    a.samples.clear()
    for stamp in (1, 9, 20):
        a.push({"A.mv": 3000}, stamp)
    page.trend.grab()
