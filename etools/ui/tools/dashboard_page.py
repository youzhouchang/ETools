"""Dashboard shared by serial, network, and MQTT frames.

The field list and the live dashboard are two views of one JSON project.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from etools.core.dashboard import (
    ATTITUDE_MODES,
    ATTITUDE_SHAPES,
    HISTORY_MAX,
    HISTORY_MIN,
    MAX_DECIMALS,
    STYLES,
    WIDGET_TYPES,
    DashWidget,
    ensure_layout,
    lookup,
    new_widget,
    normalize_color,
    project_from_json,
    project_to_json,
)
from etools.core.frame_hub import LUA_SOURCE, frame_hub
from etools.i18n import tr
from etools.ui.shell import ToolActionSpec
from etools.ui.tool_prefs import load_tool_prefs, save_tool_prefs
from etools.ui.tools.base import ToolPage
from etools.ui.widgets.dash_canvas import DashCanvas, DashPalette
from etools.ui.widgets.dash_trend import DashTrend


class _Relay(QObject):
    frame = Signal(str, object)


_TYPE_KEYS = {
    "value": "dash.type.value",
    "gauge": "dash.type.gauge",
    "bar": "dash.type.bar",
    "lamp": "dash.type.lamp",
    "plot": "dash.type.plot",
    "multiplot": "dash.type.multi",
    "attitude3d": "dash.type.attitude3d",
}
_ATTITUDE_MODE_KEYS = {
    "euler": "dash.attitude_mode.euler",
    "quat": "dash.attitude_mode.quat",
}
_ATTITUDE_SHAPE_KEYS = {
    "aircraft": "dash.shape.aircraft",
    "quad": "dash.shape.quad",
    "cube": "dash.shape.cube",
    "horizon": "dash.shape.horizon",
}
_STYLE_KEYS = {
    "arc": "dash.style.arc",
    "half": "dash.style.half",
    "ring": "dash.style.ring",
    "horizontal": "dash.style.horizontal",
    "vertical": "dash.style.vertical",
}
_ALL_VALUE = ("value", "gauge", "bar", "lamp", "plot")
_LIMIT_KINDS = ("value", "gauge", "bar")
_ATTITUDE_DEFAULT_BIND = {
    "euler": "roll,pitch,yaw",
    "quat": "qw,qx,qy,qz",
}


class DashboardPage(ToolPage):
    tool_id = "dash"
    tool_title_key = "tool.dash"

    def _build(self) -> None:
        self._items: list[DashWidget] = []
        self._last_frame: dict[str, float] = {}
        self._stamps = {}
        self._paused = {}
        self._relay = _Relay(self)
        self._relay.frame.connect(self._on_frame)
        self._listener = lambda source, frame: self._relay.frame.emit(source, frame)
        frame_hub.subscribe(self._listener)
        self.destroyed.connect(lambda: frame_hub.unsubscribe(self._listener))

        self.ctx_box = self.ctx_group(tr("dash.title"))
        self.source = QComboBox()
        self.source.setFixedHeight(28)
        self.lbl_source = self.form_row(tr("dash.source"), self.source)
        self.kind = QComboBox()
        self.kind.setFixedHeight(28)
        self.lbl_kind = self.form_row(tr("dash.type"), self.kind)
        self.title_edit = QLineEdit()
        self.title_edit.setFixedHeight(28)
        self.lbl_title = self.form_row(tr("dash.name"), self.title_edit)
        self.attitude_mode = QComboBox()
        self.attitude_mode.setFixedHeight(28)
        self.lbl_attitude_mode = self.form_row(tr("dash.attitude_mode"), self.attitude_mode)
        self.attitude_shape = QComboBox()
        self.attitude_shape.setFixedHeight(28)
        self.lbl_attitude_shape = self.form_row(tr("dash.shape"), self.attitude_shape)
        self.bind_edit = QLineEdit("1")
        self.bind_edit.setFixedHeight(28)
        self.bind_edit.setPlaceholderText(tr("dash.bind_ph"))
        self.lbl_bind = self.form_row(tr("dash.bind"), self.bind_edit)
        self.unit_edit = QLineEdit()
        self.unit_edit.setFixedHeight(28)
        self.lbl_unit = self.form_row(tr("dash.unit"), self.unit_edit)
        self.min_spin = QDoubleSpinBox()
        self.min_spin.setRange(-1_000_000, 1_000_000)
        self.min_spin.setDecimals(3)
        self.min_spin.setFixedHeight(28)
        self.lbl_min = self.form_row(tr("dash.min"), self.min_spin)
        self.max_spin = QDoubleSpinBox()
        self.max_spin.setRange(-1_000_000, 1_000_000)
        self.max_spin.setDecimals(3)
        self.max_spin.setValue(100)
        self.max_spin.setFixedHeight(28)
        self.lbl_max = self.form_row(tr("dash.max"), self.max_spin)

        # Appearance and alert properties. Each row only shows for the kinds it affects.
        self._prop_rows: list[tuple[QLabel, QWidget, str, tuple[str, ...]]] = []
        self._loading = False
        self.decimals_spin = QSpinBox()
        self.decimals_spin.setRange(-1, MAX_DECIMALS)
        self.decimals_spin.setSpecialValueText(tr("dash.auto"))
        self.scale_spin = QDoubleSpinBox()
        self.scale_spin.setRange(-1e9, 1e9)
        self.scale_spin.setDecimals(6)
        self.scale_spin.setValue(1.0)
        self.offset_spin = QDoubleSpinBox()
        self.offset_spin.setRange(-1e9, 1e9)
        self.offset_spin.setDecimals(6)
        self.color_edit = QLineEdit()
        self.color_edit.setPlaceholderText(tr("dash.color_ph"))
        self.color_edit.setMaxLength(7)
        self.color_btn = QPushButton(tr("dash.color_pick"))
        self.color_btn.setObjectName("ghost")
        color_host = QWidget()
        color_row = QHBoxLayout(color_host)
        color_row.setContentsMargins(0, 0, 0, 0)
        color_row.setSpacing(6)
        color_row.addWidget(self.color_edit, 1)
        color_row.addWidget(self.color_btn)
        self.style_combo = QComboBox()
        self.limit_edits: dict[str, QLineEdit] = {}
        for name in ("warn_low", "warn_high", "crit_low", "crit_high"):
            edit = QLineEdit()
            edit.setPlaceholderText(tr("dash.limit_ph"))
            edit.setToolTip(tr("dash.limit_tip"))
            self.limit_edits[name] = edit
        self.spark_check = QCheckBox()
        self.history_spin = QSpinBox()
        self.history_spin.setRange(HISTORY_MIN, HISTORY_MAX)
        self.history_spin.setValue(120)
        self.on_edit = QLineEdit()
        self.off_edit = QLineEdit()
        self.ticks_check = QCheckBox()
        self.scale_spin.setToolTip(tr("dash.scale_tip"))
        self.offset_spin.setToolTip(tr("dash.scale_tip"))
        for key, widget, kinds in (
            ("dash.style", self.style_combo, ("gauge", "bar")),
            ("dash.color", color_host, ("value", "gauge", "bar", "lamp")),
            ("dash.decimals", self.decimals_spin, ("value", "gauge", "bar", "plot")),
            ("dash.scale", self.scale_spin, ("value", "gauge", "bar", "plot")),
            ("dash.offset", self.offset_spin, ("value", "gauge", "bar", "plot")),
            ("dash.warn_low", self.limit_edits["warn_low"], _LIMIT_KINDS),
            ("dash.warn_high", self.limit_edits["warn_high"], _LIMIT_KINDS),
            ("dash.crit_low", self.limit_edits["crit_low"], _LIMIT_KINDS),
            ("dash.crit_high", self.limit_edits["crit_high"], _LIMIT_KINDS),
            ("dash.sparkline", self.spark_check, ("value",)),
            ("dash.history", self.history_spin, ("value",)),
            ("dash.ticks", self.ticks_check, ("gauge",)),
            ("dash.on_text", self.on_edit, ("lamp",)),
            ("dash.off_text", self.off_edit, ("lamp",)),
        ):
            for control in (widget,):
                if isinstance(control, (QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox)):
                    control.setFixedHeight(28)
            label = self.form_row(tr(key), widget)
            self._prop_rows.append((label, widget, key, kinds))
        self.spark_check.setChecked(True)
        self.ticks_check.setChecked(True)

        row = QHBoxLayout()
        self.add_btn = QPushButton(tr("dash.add"))
        self.apply_btn = QPushButton(tr("dash.apply"))
        self.remove_btn = QPushButton(tr("dash.remove"))
        for btn in (self.add_btn, self.apply_btn, self.remove_btn):
            btn.setObjectName("ghost")
            btn.setFixedHeight(28)
            row.addWidget(btn)
        host = QWidget()
        host.setLayout(row)
        self.ctx_layout.addWidget(host)
        self.live_hint = QLabel(tr("dash.live_hint"))
        self.live_hint.setObjectName("hint")
        self.live_hint.setWordWrap(True)
        self.ctx_layout.addWidget(self.live_hint)
        self.lbl_palette = QLabel(tr("dash.palette"))
        self.palette = DashPalette(self._palette_entries())
        self.palette.setToolTip(tr("dash.drag_hint"))
        outer = self.ctx_box.layout()
        outer.insertWidget(0, self.palette)
        outer.insertWidget(0, self.lbl_palette)
        self.save_btn = QPushButton(tr("dash.save"))
        self.load_btn = QPushButton(tr("dash.load"))
        for btn in (self.save_btn, self.load_btn):
            btn.setObjectName("ghost")
            btn.setFixedHeight(28)
            self.ctx_action(btn)

        box = self.main_group(tr("tool.dash"))
        lay = box.layout()
        switch = QHBoxLayout()
        self.view_btn = QPushButton(tr("dash.view"))
        self.fields_btn = QPushButton(tr("dash.fields"))
        self.monitor_btn = QPushButton()
        for btn in (self.monitor_btn, self.view_btn, self.fields_btn):
            btn.setObjectName("dashMode")
            btn.setCheckable(True)
            btn.setFixedHeight(28)
            switch.addWidget(btn)
        self.status = QLabel()
        self.status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        switch.addWidget(self.status, 1)
        self.hold_btn = QPushButton()
        self.hold_btn.setObjectName("dashHold")
        self.hold_btn.setCheckable(True)
        self.hold_btn.setMinimumHeight(30)
        self.hold_btn.toggled.connect(self._hold)
        switch.addWidget(self.hold_btn)
        lay.addLayout(switch)

        self.stack = QStackedWidget()
        self.canvas = DashCanvas()
        self.empty = self.canvas.notice
        self.canvas.start.clicked.connect(self._starter_layout)
        self.canvas.open_layout.clicked.connect(self._load_file)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self.canvas)
        self.table = QTableWidget(0, 6)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.stack.addWidget(scroll)
        self.stack.addWidget(self.table)
        lay.addWidget(self.stack, 3)
        self.trend = DashTrend()
        lay.addWidget(self.trend, 2)
        self.monitor_btn.clicked.connect(lambda: self._show(2))
        self._clock = QTimer(self)
        self._clock.setInterval(120)
        self._clock.timeout.connect(self._update_status)

        self.view_btn.clicked.connect(lambda: self._show(0))
        self.fields_btn.clicked.connect(lambda: self._show(1))
        self.add_btn.clicked.connect(self._add)
        self.apply_btn.clicked.connect(self._apply)
        self.remove_btn.clicked.connect(self._remove)
        self.save_btn.clicked.connect(self._save_file)
        self.load_btn.clicked.connect(self._load_file)
        self.table.itemSelectionChanged.connect(self._load_row)
        self.kind.currentIndexChanged.connect(self._on_kind_changed)
        self.attitude_mode.currentIndexChanged.connect(lambda _=0: self._on_kind_changed())
        self.palette.add_requested.connect(self.canvas.add_widget)
        self.color_btn.clicked.connect(self._pick_color)
        # Appearance edits apply to the selected card at once.
        for edit in (self.title_edit, self.unit_edit, self.color_edit, self.on_edit, self.off_edit):
            edit.editingFinished.connect(self._live_apply)
        for edit in self.limit_edits.values():
            edit.editingFinished.connect(self._live_apply)
        for spin in (self.min_spin, self.max_spin, self.scale_spin, self.offset_spin):
            spin.editingFinished.connect(self._live_apply)
        for spin in (self.decimals_spin, self.history_spin):
            spin.editingFinished.connect(self._live_apply)
        self.decimals_spin.valueChanged.connect(lambda _v: self._live_apply())
        self.style_combo.currentIndexChanged.connect(lambda _i: self._live_apply())
        self.spark_check.toggled.connect(lambda _c: self._live_apply())
        self.ticks_check.toggled.connect(lambda _c: self._live_apply())
        self.canvas.changed.connect(self._on_canvas_changed)
        self.canvas.selected.connect(self._on_canvas_selected)
        self._fill_sources()
        self._fill_attitude_modes()
        self._fill_attitude_shapes()
        self._load_prefs()
        self.autosave_prefs()
        self.source.currentIndexChanged.connect(self._source_changed)
        self.retranslate()

    def retranslate(self) -> None:
        self.ctx_box.setTitle(tr("dash.title"))
        self.lbl_source.setText(tr("dash.source"))
        self.lbl_kind.setText(tr("dash.type"))
        self.lbl_title.setText(tr("dash.name"))
        self.lbl_attitude_mode.setText(tr("dash.attitude_mode"))
        self.lbl_attitude_shape.setText(tr("dash.shape"))
        self.lbl_palette.setText(tr("dash.palette"))
        self.palette.retranslate()
        self.lbl_bind.setText(tr("dash.bind"))
        self.lbl_unit.setText(tr("dash.unit"))
        self.lbl_min.setText(tr("dash.min"))
        self.lbl_max.setText(tr("dash.max"))
        self.bind_edit.setPlaceholderText(tr("dash.bind_ph"))
        for label, _widget, key, _kinds in self._prop_rows:
            label.setText(tr(key))
        self.decimals_spin.setSpecialValueText(tr("dash.auto"))
        self.color_edit.setPlaceholderText(tr("dash.color_ph"))
        self.color_btn.setText(tr("dash.color_pick"))
        self.scale_spin.setToolTip(tr("dash.scale_tip"))
        self.offset_spin.setToolTip(tr("dash.scale_tip"))
        for edit in self.limit_edits.values():
            edit.setPlaceholderText(tr("dash.limit_ph"))
            edit.setToolTip(tr("dash.limit_tip"))
        self.live_hint.setText(tr("dash.live_hint"))
        self.add_btn.setText(tr("dash.add"))
        self.apply_btn.setText(tr("dash.apply"))
        self.remove_btn.setText(tr("dash.remove"))
        self.save_btn.setText(tr("dash.save"))
        self.load_btn.setText(tr("dash.load"))
        self.monitor_btn.setText(tr("dash.monitor"))
        self.view_btn.setText(tr("dash.layout"))
        self.hold_btn.setText(tr("dash.resume" if self.hold_btn.isChecked() else "dash.freeze"))
        self.hold_btn.setToolTip(tr("dash.freeze_tip"))

        self.fields_btn.setText(tr("dash.fields"))
        self.empty.setText(tr("dash.empty"))
        self.canvas.help.setText(tr("dash.intro"))
        self.canvas.start.setText(tr("dash.starter"))
        self.canvas.open_layout.setText(tr("dash.load"))
        self.table.setHorizontalHeaderLabels(
            [
                tr("dash.type"),
                tr("dash.name"),
                tr("dash.bind"),
                tr("dash.unit"),
                tr("dash.min"),
                tr("dash.max"),
            ]
        )
        current_kind = self.kind.currentData()
        current_source = self.source.currentData()
        self._loading = True
        self._fill_sources()
        self.kind.clear()
        for kind in WIDGET_TYPES:
            self.kind.addItem(tr(_TYPE_KEYS[kind]), kind)
        index = self.kind.findData(current_kind)
        if index >= 0:
            self.kind.setCurrentIndex(index)
        index = self.source.findData(current_source)
        if index >= 0:
            self.source.setCurrentIndex(index)
        current_mode = self.attitude_mode.currentData()
        self._fill_attitude_modes()
        index = self.attitude_mode.findData(current_mode)
        if index >= 0:
            self.attitude_mode.setCurrentIndex(index)
        current_shape = self.attitude_shape.currentData()
        self._fill_attitude_shapes()
        index = self.attitude_shape.findData(current_shape)
        if index >= 0:
            self.attitude_shape.setCurrentIndex(index)
        self._loading = False
        self._on_kind_changed()
        self._fill_table()

    def toolbar_actions(self) -> list[ToolActionSpec]:
        return [
            ToolActionSpec("save", "dash.save", "save", self._save_file),
            ToolActionSpec("open", "dash.load", "open", self._load_file),
        ]

    def persist_prefs(self) -> None:
        self._persist()

    def shutdown(self) -> None:
        self._persist()
        frame_hub.unsubscribe(self._listener)

    def _fill_sources(self) -> None:
        self.source.blockSignals(True)
        self.source.clear()
        self.source.addItem(tr("dash.source.any"), "any")
        self.source.addItem(tr("tool.serial"), "serial")
        self.source.addItem(tr("bench.signals"), "protocol")
        for i in range(2, 9):
            self.source.addItem(tr("tool.serial") + f" {i}", f"serial{i}")
        self.source.addItem(tr("tool.ethernet"), "ethernet")
        self.source.addItem(tr("tool.mqtt"), "mqtt")
        self.source.addItem(tr("dash.source.lua"), LUA_SOURCE)
        self.source.blockSignals(False)

    def _palette_entries(self) -> list[tuple[str, str, str]]:
        rows = [(kind, "", key) for kind, key in _TYPE_KEYS.items() if kind != "attitude3d"]
        rows.extend(("attitude3d", shape, key) for shape, key in _ATTITUDE_SHAPE_KEYS.items())
        return rows

    def _fill_attitude_modes(self) -> None:
        self.attitude_mode.blockSignals(True)
        self.attitude_mode.clear()
        for mode in ATTITUDE_MODES:
            self.attitude_mode.addItem(tr(_ATTITUDE_MODE_KEYS[mode]), mode)
        self.attitude_mode.blockSignals(False)

    def _fill_attitude_shapes(self) -> None:
        self.attitude_shape.blockSignals(True)
        self.attitude_shape.clear()
        for shape in ATTITUDE_SHAPES:
            self.attitude_shape.addItem(tr(_ATTITUDE_SHAPE_KEYS[shape]), shape)
        self.attitude_shape.blockSignals(False)

    def _on_kind_changed(self, _index: int = 0) -> None:
        kind = str(self.kind.currentData() or "value")
        self._update_property_rows(kind)
        is_attitude = kind == "attitude3d"
        self.lbl_attitude_mode.setVisible(is_attitude)
        self.attitude_mode.setVisible(is_attitude)
        self.lbl_attitude_shape.setVisible(is_attitude)
        self.attitude_shape.setVisible(is_attitude)
        mode = str(self.attitude_mode.currentData() or "euler")
        if not is_attitude:
            self.bind_edit.setPlaceholderText(tr("dash.bind_ph"))
            return
        default_bind = _ATTITUDE_DEFAULT_BIND.get(mode, "roll,pitch,yaw")
        self.bind_edit.setPlaceholderText(default_bind)
        if self.bind_edit.text().strip() in ("", "1"):
            self.bind_edit.setText(default_bind)

    def _update_property_rows(self, kind: str) -> None:
        """Show only the property rows that apply to *kind*, and refill the style list."""
        for label, widget, _key, kinds in self._prop_rows:
            visible = kind in kinds
            label.setVisible(visible)
            widget.setVisible(visible)
        current = self.style_combo.currentData()
        self.style_combo.blockSignals(True)
        self.style_combo.clear()
        for style in STYLES.get(kind, ()):
            self.style_combo.addItem(tr(_STYLE_KEYS[style]), style)
        index = self.style_combo.findData(current)
        if index >= 0:
            self.style_combo.setCurrentIndex(index)
        self.style_combo.blockSignals(False)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._clock.start()
        self._update_status()

    def hideEvent(self, event):  # noqa: N802
        self._clock.stop()
        super().hideEvent(event)

    def _starter_layout(self):
        if self._items:
            return
        for i, kind in enumerate(("gauge", "bar", "value")):
            spec = new_widget(kind)
            spec.bind = str(i + 1)
            spec.title = tr("dash.input", n=i + 1)
            spec.row_span = 12
            spec.col_span = 4
            self._items.append(spec)
        if self.source.currentData() == "protocol":
            self.lua_source("any")
        self._rebuild()
        self._show(2)
        self._persist()

    def _show(self, index: int) -> None:
        active = index == 2
        self.splitter.widget(0).setVisible(not active)
        self.stack.setCurrentIndex(0 if active else index)
        self.monitor_btn.setChecked(active)
        self.canvas.set_monitor(active)
        self._select_trace(self.table.currentRow())

        self.view_btn.setChecked(index == 0)
        self.fields_btn.setChecked(index == 1)

    def _select_trace(self, index):
        cards = self.canvas.cards
        if index < 0 or index >= len(cards):
            index = next((i for i, c in enumerate(cards) if c.spec.type in _ALL_VALUE), -1)
        card = cards[index] if self.canvas.monitor and index >= 0 else None
        if card:
            self.canvas.highlight(index)
        self.trend.select(card)
        self.trend.setVisible(bool(card and card.spec.type in _ALL_VALUE))

    def _hold(self, paused):
        self.hold_btn.setText(tr("dash.resume" if paused else "dash.freeze"))
        if not paused:
            for card in self.canvas.cards:
                entry = self._paused.get(id(card.spec))
                if entry:
                    card.push(*entry)
                    if card.last_sample == entry[1]:
                        self._stamps[id(card.spec)] = entry[1]
            self._paused.clear()
        else:
            for card in self.canvas.cards:
                card.freeze()
        self._update_status()

    def _source_changed(self):
        if self._loading:
            return
        self._last_frame.clear()
        self._stamps.clear()
        self._paused.clear()
        self.hold_btn.setChecked(False)
        self._rebuild()

    def _update_status(self):
        if not self.isVisible():
            return
        now = time.monotonic()
        cards = self.canvas.cards
        paused = self.hold_btn.isChecked()
        states = [c.freshness(now, paused) for c in cards]
        state = "wait"
        if paused:
            state = "held"
        elif "live" in states:
            state = "live"
        elif "stale" in states:
            state = "stale"
        status = tr("dash." + state)
        if state == "live":
            status += f"  {states.count('live')}/{len(cards)}"
        for level in ("crit", "warn"):
            count = sum(c.level == level for c in cards)
            if count:
                status += f"    {tr('dash.level.' + level)} {count}"
        text = f"{self.source.currentText()}    ·    {status}   "
        self.status.setToolTip(text)
        self.status.setText(
            self.status.fontMetrics().elidedText(text, Qt.ElideLeft, self.status.width())
        )
        if self.trend.isVisible() and self.trend.card and not paused:
            stamp = self.trend.card.last_sample
            if stamp != getattr(self, "_drawn", None):
                self.trend.update()
                self._drawn = stamp

    def _feed_card(self, card, frame):
        stamp = time.monotonic()
        if self.hold_btn.isChecked():
            if any(lookup(frame, k) is not None for k in card.spec.binds()):
                self._paused[id(card.spec)] = (frame, stamp)
            return
        card.push(frame, stamp)
        if card.last_sample == stamp:
            self._stamps[id(card.spec)] = stamp

    def _form_spec(self) -> DashWidget:
        return DashWidget(
            type=str(self.kind.currentData() or "value"),
            title=self.title_edit.text().strip(),
            unit=self.unit_edit.text().strip(),
            minimum=float(self.min_spin.value()),
            maximum=float(self.max_spin.value()),
            bind=self.bind_edit.text().strip() or "1",
            mode=str(self.attitude_mode.currentData() or "euler"),
            shape=str(self.attitude_shape.currentData() or "aircraft"),
            decimals=int(self.decimals_spin.value()),
            scale=float(self.scale_spin.value()),
            offset=float(self.offset_spin.value()),
            color=normalize_color(self.color_edit.text()),
            style=str(self.style_combo.currentData() or ""),
            warn_low=self._limit("warn_low"),
            warn_high=self._limit("warn_high"),
            crit_low=self._limit("crit_low"),
            crit_high=self._limit("crit_high"),
            sparkline=self.spark_check.isChecked(),
            history=int(self.history_spin.value()),
            on_text=self.on_edit.text().strip(),
            off_text=self.off_edit.text().strip(),
            ticks=self.ticks_check.isChecked(),
        )

    def _limit(self, name: str) -> float | None:
        """An alert limit field: empty or not a finite number means the limit is off."""
        text = self.limit_edits[name].text().strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            return None
        return value if value == value and abs(value) != float("inf") else None

    def _pick_color(self) -> None:
        current = QColor(normalize_color(self.color_edit.text()) or "#3b9eff")
        chosen = QColorDialog.getColor(current, self, tr("dash.color"))
        if chosen.isValid():
            self.color_edit.setText(chosen.name())
            self._live_apply()

    def _live_apply(self) -> None:
        """Apply the form to the selected card without touching the others."""
        if self._loading:
            return
        row = self.table.currentRow()
        if row < 0 or row >= len(self._items):
            return
        previous = self._items[row]
        spec = self._form_spec()
        # Type, binding and layout are changed only through Apply.
        for keep in ("type", "bind", "mode", "shape", "row", "col", "row_span", "col_span"):
            setattr(spec, keep, getattr(previous, keep))
        if spec == previous:
            return
        self._items[row] = spec
        card = self.canvas.refresh_card(row)
        self._select_trace(row)
        if id(previous) in self._paused:
            self._paused[id(spec)] = self._paused.pop(id(previous))
        stamp = self._stamps.pop(id(previous), None)
        if (
            card is not None
            and self._last_frame
            and stamp is not None
            and not self.hold_btn.isChecked()
        ):
            self._stamps[id(spec)] = stamp
            card.push(self._last_frame, stamp)
        self._fill_table(keep_row=row)
        self._persist()

    def _add(self) -> None:
        spec = self._form_spec()
        fresh = new_widget(spec.type, spec.shape)
        spec.row_span = fresh.row_span
        spec.col_span = fresh.col_span
        self._items.append(spec)
        self._rebuild()
        self._persist()

    def _apply(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._items):
            return
        previous = self._items[row]
        spec = self._form_spec()
        spec.row = previous.row
        spec.col = previous.col
        spec.row_span = previous.row_span
        spec.col_span = previous.col_span
        self._items[row] = spec
        if previous.bind == spec.bind:
            for cache in (self._paused, self._stamps):
                if id(previous) in cache:
                    cache[id(spec)] = cache.pop(id(previous))
        self._rebuild()
        self._persist()

    def _remove(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._items):
            return
        del self._items[row]
        self._rebuild()
        self._persist()

    def _load_row(self) -> None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._items):
            return
        spec = self._items[row]
        self.canvas.highlight(row)
        self._select_trace(row)
        self._loading = True
        try:
            self._load_spec(spec)
        finally:
            self._loading = False

    def _load_spec(self, spec: DashWidget) -> None:
        index = self.kind.findData(spec.type)
        if index >= 0:
            self.kind.setCurrentIndex(index)
        mode_index = self.attitude_mode.findData(spec.mode)
        if mode_index >= 0:
            self.attitude_mode.setCurrentIndex(mode_index)
        shape_index = self.attitude_shape.findData(spec.shape)
        if shape_index >= 0:
            self.attitude_shape.setCurrentIndex(shape_index)
        self.title_edit.setText(spec.title)
        self.bind_edit.setText(spec.bind)
        self.unit_edit.setText(spec.unit)
        self.min_spin.setValue(spec.minimum)
        self.max_spin.setValue(spec.maximum)
        self.decimals_spin.setValue(spec.decimals)
        self.scale_spin.setValue(spec.scale)
        self.offset_spin.setValue(spec.offset)
        self.color_edit.setText(spec.color)
        style_index = self.style_combo.findData(spec.style)
        self.style_combo.setCurrentIndex(max(0, style_index))
        for name, edit in self.limit_edits.items():
            limit = getattr(spec, name)
            edit.setText("" if limit is None else f"{limit:g}")
        self.spark_check.setChecked(spec.sparkline)
        self.history_spin.setValue(spec.history)
        self.on_edit.setText(spec.on_text)
        self.off_edit.setText(spec.off_text)
        self.ticks_check.setChecked(spec.ticks)

    def _fill_table(self, keep_row: int = -1) -> None:
        self.table.blockSignals(keep_row >= 0)
        self.table.setRowCount(len(self._items))
        for row, spec in enumerate(self._items):
            values = [
                tr(_TYPE_KEYS.get(spec.type, "dash.type.value")),
                spec.title,
                spec.bind,
                spec.unit,
                f"{spec.minimum:g}",
                f"{spec.maximum:g}",
            ]
            for col, text in enumerate(values):
                self.table.setItem(row, col, QTableWidgetItem(text))
        if keep_row >= 0:
            self.table.selectRow(keep_row)
            self.table.blockSignals(False)

    def _rebuild(self) -> None:
        ensure_layout(self._items)
        self.canvas.set_items(self._items)
        self._fill_table()
        self._select_trace(self.table.currentRow())
        self._paused = {id(s): self._paused[id(s)] for s in self._items if id(s) in self._paused}
        self._stamps = {id(s): self._stamps[id(s)] for s in self._items if id(s) in self._stamps}
        if self._last_frame and not self.hold_btn.isChecked():
            for card in self.canvas.cards:
                stamp = self._stamps.get(id(card.spec))
                if stamp is not None:
                    card.push(self._last_frame, stamp)

    def _on_canvas_changed(self) -> None:
        self._fill_table()
        self._select_trace(self.table.currentRow())
        self._persist()

    def _on_canvas_selected(self, index: int) -> None:
        if index < 0 or index >= self.table.rowCount():
            self.table.clearSelection()
            return
        self.table.selectRow(index)
        self._select_trace(index)

    def protocol_frame(self, frame):
        if self.source.currentData() not in ("any", "protocol"):
            return
        keys = {k for spec in self._items for k in spec.binds()}
        self._last_frame = {k: v for k, v in self._last_frame.items() if k in keys}
        self._last_frame.update({k: v for k, v in frame.items() if k in keys})
        for spec, card in zip(self._items, self.canvas.cards, strict=False):
            if any(bind in frame for bind in spec.binds()):
                self._feed_card(card, self._last_frame)

    def _on_frame(self, source: str, frame: object) -> None:
        if not isinstance(frame, dict):
            return
        wanted = str(self.source.currentData() or "any")
        if wanted != "any" and source != wanted:
            return
        self._show_frame(frame)

    def _show_frame(self, frame: dict) -> None:
        self._last_frame = dict(frame)
        for card in self.canvas.cards:
            self._feed_card(card, self._last_frame)

    # -- Lua bridge helpers --------------------------------------------

    def lua_widgets(self) -> list[dict]:
        return [
            {
                "index": index + 1,
                "type": spec.type,
                "title": spec.title,
                "bind": spec.bind,
                "unit": spec.unit,
                "min": spec.minimum,
                "max": spec.maximum,
            }
            for index, spec in enumerate(self._items)
        ]

    def lua_values(self) -> list[dict]:
        """Value(s) each widget shows for the last frame it received."""
        rows = []
        for index, spec in enumerate(self._items):
            values = [lookup(self._last_frame, bind) for bind in spec.binds()]
            row = {"index": index + 1, "title": spec.title, "bind": spec.bind}
            if len(values) == 1:
                if values[0] is not None:
                    row["value"] = values[0]
            else:
                row["values"] = [v for v in values if v is not None]
            rows.append(row)
        return rows

    def lua_source(self, name: str | None = None) -> str:
        if name is not None:
            index = self.source.findData(str(name))
            if index < 0:
                raise ValueError(f"unknown dashboard source: {name}")
            self.source.setCurrentIndex(index)
            self._persist()
        return str(self.source.currentData() or "any")

    def lua_push(self, fields: dict[str, float]) -> None:
        """Show *fields* on the dashboard only (not forwarded to the map)."""
        self._show_frame(fields)

    def lua_add(self, spec: dict) -> int:
        kind = str(spec.get("type") or "value")
        if kind not in WIDGET_TYPES:
            raise ValueError(f"unknown widget type: {kind}")
        shape = str(spec.get("shape") or "aircraft")
        item = new_widget(kind, shape)
        item.title = str(spec.get("title") or "")
        item.bind = str(spec.get("bind") or item.bind or "1")
        item.unit = str(spec.get("unit") or "")
        if spec.get("min") is not None:
            item.minimum = float(spec["min"])
        if spec.get("max") is not None:
            item.maximum = float(spec["max"])
        if kind == "attitude3d":
            item.mode = str(spec.get("mode") or "euler")
            item.shape = shape
        self._apply_lua_look(item, spec)
        self._items.append(item)
        self._rebuild()
        self._persist()
        return len(self._items)

    @staticmethod
    def _apply_lua_look(item: DashWidget, spec: dict) -> None:
        """Optional appearance keys of ``dash.add``: decimals, scale, color, limits, ..."""

        def number(key: str) -> float | None:
            raw = spec.get(key)
            if raw is None:
                return None
            value = float(raw)
            if value != value or abs(value) == float("inf"):
                raise ValueError(f"{key} must be a finite number")
            return value

        for key in ("scale", "offset"):
            value = number(key)
            if value is not None:
                setattr(item, key, value)
        for key in ("warn_low", "warn_high", "crit_low", "crit_high"):
            setattr(item, key, number(key))
        if spec.get("decimals") is not None:
            item.decimals = max(-1, min(MAX_DECIMALS, int(spec["decimals"])))
        if spec.get("color") is not None:
            item.color = normalize_color(spec["color"])
        style = str(spec.get("style") or "")
        if style in STYLES.get(item.type, ()):
            item.style = style
        if spec.get("sparkline") is not None:
            item.sparkline = bool(spec["sparkline"])
        if spec.get("ticks") is not None:
            item.ticks = bool(spec["ticks"])
        item.on_text = str(spec.get("on_text") or "")[:24]
        item.off_text = str(spec.get("off_text") or "")[:24]

    def lua_remove(self, index: int) -> bool:
        row = int(index) - 1
        if not 0 <= row < len(self._items):
            return False
        del self._items[row]
        self._rebuild()
        self._persist()
        return True

    def _save_file(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, tr("dash.save"), "dashboard.json", "JSON (*.json)"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(project_to_json(self._items))
        except OSError as exc:
            self.empty.setText(str(exc))
            return
        self._persist()

    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, tr("dash.load"), "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            self._items = project_from_json(text)
            self._show(2 if self._items else 0)
        except (OSError, ValueError, TypeError) as exc:
            self.empty.setText(str(exc))
            return
        self._rebuild()
        self._persist()

    def _load_prefs(self) -> None:
        prefs = load_tool_prefs(self.tool_id)
        self._stamps.clear()
        self._paused.clear()
        self.hold_btn.setChecked(False)
        self._last_frame.clear()
        self._items = []
        raw = prefs.get("project")
        if isinstance(raw, str) and raw.strip():
            try:
                self._items = project_from_json(raw)
            except (ValueError, TypeError):
                self._items = []
        source = str(prefs.get("source") or "any")
        index = self.source.findData(source)
        if index >= 0:
            self.source.setCurrentIndex(index)
        self._rebuild()
        self._show(2 if self._items else 0)

    def _persist(self) -> None:
        save_tool_prefs(
            self.tool_id,
            {
                "source": str(self.source.currentData() or "any"),
                "project": project_to_json(self._items),
            },
        )
