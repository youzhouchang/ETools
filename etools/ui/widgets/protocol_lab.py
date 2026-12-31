"""Inspect sample frames and compare serial and DBC signals on one host time axis."""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import replace

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygon
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from etools.core.checksum import ALGORITHMS
from etools.core.dashboard import assess, transform
from etools.core.proto_codec import (
    DETEX_LAYOUT,
    DETEX_PACKAGE,
    message_class,
    require_protobuf,
    unwrap_detex,
    wrap_detex,
)
from etools.core.protocol_lab import WireDecoder, protobuf
from etools.i18n import tr
from etools.ui.widgets.signal_setup import SignalSetup, defaults

DEFAULT = "AA 55 u16le:rpm i16le:temp"
COLORS = ("#16b49b", "#539bfa", "#e59235", "#c084fc", "#ef6474", "#86ac28", "#00afed", "#bf8559")


def button(key, slot):
    control = QPushButton(tr("lab." + key))
    control.clicked.connect(slot)
    return control


def row(layout, *controls):
    bar = QHBoxLayout()
    for widget in controls:
        bar.addWidget(widget)
    layout.addLayout(bar)


class Trace(QWidget):
    picked = Signal(str, object)

    def __init__(self):
        super().__init__()
        self.series = {}
        self.refs = {}
        self.cursor = None
        self.setCursor(Qt.CrossCursor)
        self.setToolTip(tr("bench.pick_point"))
        self.setFocusPolicy(Qt.StrongFocus)
        self.captions = {}
        self.levels = {}
        self.visible_keys = []
        self.setMinimumHeight(165)
        self.dirty = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.redraw)
        self.timer.start(60)

    def redraw(self):
        if self.dirty and self.isVisible():
            self.update()
            self.dirty = False

    def extent(self):
        groups = [self.series[k] for k in self.visible_keys if self.series.get(k)]
        if not groups:
            return None
        return min(s[0][0] for s in groups), max(s[-1][0] for s in groups)

    def mousePressEvent(self, event):  # noqa: N802
        extent = self.extent()
        if not extent or event.button() != Qt.LeftButton:
            return
        start, end = extent
        lane = (self.height() - 24) / len(self.visible_keys)
        i = int(event.position().y() / lane)
        if not 0 <= i < len(self.visible_keys):
            return
        key = self.visible_keys[i]
        series = self.series[key]
        low = min(v for _, v in series)
        high = max(v for _, v in series)

        def distance(sample):
            stamp, value = sample
            x = 12 + (stamp - start) * (self.width() - 24) / max(1, end - start)
            y = (
                i * lane
                + 18
                + (1 - ((value - low) / (high - low) if high > low else 0.5)) * max(1, lane - 23)
            )
            return abs(x - event.position().x()), abs(y - event.position().y())

        index = min(enumerate(series), key=lambda entry: distance(entry[1]))[0]
        self.picked.emit(key, self.refs[key][index])

    def keyPressEvent(self, event):  # noqa: N802
        if self.cursor and event.key() in (Qt.Key_Left, Qt.Key_Right):
            key, ref = self.cursor
            refs = self.refs.get(key, ())
            if ref in refs:
                i = refs.index(ref) + (1 if event.key() == Qt.Key_Right else -1)
                if 0 <= i < len(refs):
                    self.picked.emit(key, refs[i])
                return
        super().keyPressEvent(event)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().base())
        p.setPen(self.palette().text().color())
        groups = [self.series[k] for k in self.visible_keys]
        if not groups:
            p.drawText(self.rect(), Qt.AlignCenter, tr("lab.waiting"))
            return
        start = min(series[0][0] for series in groups)
        end = max(series[-1][0] for series in groups)
        width = self.width() - 24
        height = (self.height() - 24) / len(groups)
        p.drawText(10, self.height() - 5, f"{start / 1000:.3f} ms")
        p.drawText(self.width() - 130, self.height() - 5, f"{end / 1000:.3f} ms")
        for i, series in enumerate(groups):
            base = int(i * height)
            p.setPen(self.palette().mid().color())
            p.drawLine(0, base, self.width(), base)
            low = min(v for _, v in series)
            high = max(v for _, v in series)
            key = self.visible_keys[i]
            readout = f"{series[-1][1]:.6g}"
            if self.cursor and self.cursor[0] == key and self.cursor[1] in self.refs[key]:
                j = self.refs[key].index(self.cursor[1])
                stamp, sample = series[j]
                readout = f"◆ {sample:.6g}   ·   {stamp / 1000:.3f} ms"
            color = {"warn": "#e99722", "crit": "#f04d50"}.get(self.levels.get(key), COLORS[i])
            p.setPen(QPen(QColor(color), 1.5))
            p.drawText(
                8,
                base + 14,
                f"{self.captions.get(key, key)}   {readout}    [{low:.5g}, {high:.5g}]",
            )
            points = QPolygon()
            hit = None
            for j, (stamp, v) in enumerate(series):
                x = 12 + int((stamp - start) * width / max(1, end - start))
                ratio = (v - low) / (high - low) if high > low else 0.5
                y = base + 18 + int((1 - ratio) * max(1, height - 23))
                points.append(QPoint(x, y))
                if self.cursor == (key, self.refs[key][j]):
                    hit = QPoint(x, y)
            if len(points) == 1:
                p.drawPoint(points[0])
            else:
                p.drawPolyline(points)
            if hit is not None:
                p.setPen(QPen(self.palette().text().color(), 1, Qt.DashLine))
                p.drawLine(hit.x(), base, hit.x(), int(base + height))
                p.setBrush(QColor(color))
                p.drawEllipse(hit, 4, 4)
                p.setBrush(Qt.NoBrush)


class ProtocolLab(QWidget):
    locate = Signal(object)
    frame_selected = Signal(object)

    def __init__(self, center, history, proto):
        super().__init__()
        self.proto_page = proto
        self.offline_model = lambda: None
        self.replay_running = lambda: False
        self.proto_cls = None
        self.center, self.history = center, history
        layout = QVBoxLayout(self)
        self.template = QLineEdit(DEFAULT)
        self.examples = QComboBox()
        self.examples.addItems(
            [tr("lab.examples"), "RPM + T", "Modbus RTU", "Float32", "DeteXLight", "Nested"]
        )
        self.examples.activated.connect(self.example)
        self.algo = QComboBox()
        self.algo.addItems(ALGORITHMS)
        self.skip = QSpinBox()
        self.skip.setRange(0, 4095)
        self.reverse = QCheckBox(tr("lab.reverse"))
        self.apply = button("apply", self.rebuild)
        self.apply.setObjectName("accent")
        row(layout, QLabel(tr("lab.layout")), self.template, self.examples, self.apply)
        row(
            layout,
            self.algo,
            QLabel(tr("lab.skip")),
            self.skip,
            self.reverse,
            button("inspect", self.inspect),
            button("append", self.append),
        )
        hint = QLabel(tr("lab.hint"))
        hint.setWordWrap(True)
        hint.setObjectName("hint")
        layout.addWidget(hint)
        self.sample = QLineEdit("AA 55 E8 03 19 00")
        self.sample.setMaxLength(3 * 4096 + 16)
        self.sample.textEdited.connect(self.unlink)
        self.template.textEdited.connect(self.unlink)
        self.algo.currentTextChanged.connect(self.unlink)
        self.skip.valueChanged.connect(self.unlink)
        self.reverse.toggled.connect(self.unlink)
        self.sample.setPlaceholderText(tr("lab.sample"))
        self.origin = QPushButton(tr("bench.origin"))
        self.origin.setEnabled(False)
        self.origin.clicked.connect(lambda: self.locate.emit(self.origin_seq))
        self.origin_seq = 0
        self.focus_ref = None
        self.field_keys = {}
        row(layout, QLabel("HEX"), self.sample, self.origin)
        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setTextFormat(Qt.PlainText)
        layout.addWidget(self.result)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            [tr("lab.offset"), tr("lab.field"), "HEX", tr("lab.value")]
        )
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setMaximumHeight(124)
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.cellClicked.connect(self.focus_field)
        layout.addWidget(self.table)
        self.dbc = QLabel()
        self.dbc.setTextFormat(Qt.PlainText)
        self.bad = QLabel(tr("bench.point_tip"))
        self.bad.setObjectName("hint")
        row(
            layout,
            QLabel(tr("lab.signals")),
            self.bad,
            self.dbc,
            setup := QPushButton(tr("bench.convert")),
            button_dbc := QPushButton("DBC · " + tr("can.dbc_load")),
        )
        button_dbc.clicked.connect(self.load_dbc)
        setup.clicked.connect(self.setup_signal)
        self.list = QListWidget()
        self.list.setMaximumWidth(270)
        self.list.setTextElideMode(Qt.ElideLeft)
        self.list.itemChanged.connect(self.select)
        self.list.itemDoubleClicked.connect(self.setup_signal)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.trace = Trace()
        self.trace.picked.connect(self.pick_point)
        graphs = QHBoxLayout()
        graphs.addWidget(self.list)
        graphs.addWidget(self.trace, 1)
        layout.addLayout(graphs, 1)
        self.creating = False
        self.decoders = {}
        self.settings = (DEFAULT, "none", 0, False)
        self.pending = deque()
        self.batch = QTimer(self)
        self.batch.timeout.connect(self.drain)
        self.batch.setInterval(10)
        self.chosen = None
        self.restore({})
        self.inspect()

    def example(self, index):
        if not index:
            return
        if index == 4:
            if not self.proto_page.path.text():
                self.proto_page.choose()
            self.proto_page.message.setText(DETEX_PACKAGE + "DeviceMessage")
            self.proto_page.detex.setChecked(True)
        layout, algo, sample = [
            (DEFAULT, "none", "AA 55 E8 03 19 00"),
            ("u8:id u8:fn u16be:addr u16be:count", "crc16_modbus", "01 03 00 00 00 01 84 0A"),
            ("FE EF f32le:x f32le:y", "none", "FE EF 00 00 80 3F 00 00 00 40"),
            (
                DETEX_LAYOUT,
                "crc32",
                wrap_detex(bytes.fromhex("0A 06 08 01 32 02 18 64")).hex(" ").upper(),
            ),
            (
                "AB u8:n repeat[n]:sensor{u8:id u8:len bytes[len]:data}",
                "none",
                "AB 02 01 02 FE FF 02 01 33",
            ),
        ][index - 1]
        self.examples.setCurrentIndex(index)
        self.template.setText(layout)
        self.algo.setCurrentText(algo)
        self.skip.setValue(2 if index == 4 else 0)
        self.reverse.setChecked(False)
        self.sample.setText(sample)
        self.rebuild()

    def options(self):
        return (
            self.template.text(),
            self.algo.currentText(),
            self.skip.value(),
            self.reverse.isChecked(),
        )

    def restore(self, config):
        self.proto_cls = None
        self.settings = (
            config.get("layout", DEFAULT),
            config.get("algo", "none"),
            config.get("skip", 0),
            config.get("reverse", False),
        )
        self.chosen = config.get("signals")
        self.template.setText(config.get("layout", DEFAULT))
        self.examples.setCurrentIndex(4 if self.template.text() == DETEX_LAYOUT else 0)
        self.algo.setCurrentText(config.get("algo", "none"))
        self.skip.setValue(config.get("skip", 0))
        self.reverse.setChecked(config.get("reverse", False))
        self.rebuild()

    def append(self):
        try:
            decoder = WireDecoder(*self.options())
            data = bytes.fromhex(self.sample.text())
            self.sample.setText(decoder.complete(data).hex(" ").upper())
            self.inspect()
        except ValueError as exc:
            self.result.setText(str(exc))

    def proto_type(self, tx=False):
        if "pb[" not in self.template.text():
            return None
        name = self.proto_page.message.text().strip()
        if self.template.text().strip() == DETEX_LAYOUT:
            name = DETEX_PACKAGE + ("Request" if tx else "DeviceMessage")
        return message_class(self.proto_page.path.text().strip(), name)

    def unlink(self):
        self.focus_ref = self.trace.cursor = None
        self.field_keys.clear()
        self.origin_seq = 0
        self.origin.setText(tr("bench.origin"))
        self.origin.setEnabled(False)
        self.trace.dirty = True

    def focus_field(self, row, column):
        item = self.table.item(row, 1)
        if item is None:
            return
        name = item.text()
        key = self.field_keys.get(name)
        raw = self.table.item(row, 2).text()
        if raw and self.origin_seq:
            self.sample.setSelection(int(self.table.item(row, 0).text()) * 3, len(raw))
        if key and self.focus_ref:
            self.focus_signal(key, self.focus_ref)

    def focus_signal(self, key, ref):
        if key not in self.field_keys.values():
            return
        for i in range(self.list.count()):
            item = self.list.item(i)
            if item.data(Qt.UserRole) == key:
                self.list.setCurrentItem(item)
                if item.checkState() != Qt.Checked:
                    if len(self.trace.visible_keys) >= 8:
                        self.result.setText(tr("bench.limit_signals"))
                        return
                    item.setCheckState(Qt.Checked)
                break
        self.trace.cursor = (key, ref)
        self.trace.dirty = True

    def pick_point(self, key, ref):
        from etools.core.protocol_lab import frame_bytes

        event, data = frame_bytes(self.history().events, ref)
        if event is None:
            self.result.setText(tr("bench.evicted"))
            return
        if event.source == "serial" and self.options() != self.settings:
            self.result.setText(tr("bench.apply_layout"))
            return
        self.inspect_event(event, data, ref)
        self.frame_selected.emit((event, data))
        for row in range(self.table.rowCount()):
            if self.field_keys.get(self.table.item(row, 1).text()) == key:
                self.table.selectRow(row)
                self.focus_field(row, 1)
                break

    def inspect_event(self, event, data, ref):
        self.unlink()
        self.sample.setText(data.hex(" ").upper())
        if event.source == "can":
            self.table.setRowCount(0)
            db = self.center.window.can_page.dbc_database
            try:
                signals = (
                    db.decode(int(event.peer, 16), data, is_extended=len(event.peer) == 8)
                    if db
                    else []
                )
            except ValueError:
                signals = []
            rows = []
            ranges = (
                db.byte_ranges(int(event.peer, 16), is_extended=len(event.peer) == 8)
                if signals
                else {}
            )
            for sig in signals:
                name = f"{sig.message}.{sig.name} {sig.unit}".strip()
                self.field_keys[name] = f"{event.peer}.{name}"
                start, stop = ranges[sig.name]
                rows.append((start, name, data[start:stop], sig.value))
            self.display_rows(rows)
            self.result.setText(
                f"CAN  {event.peer}   ·   {len(data)} B   ·   DBC" if rows else tr("bench.no_dbc")
            )
        else:
            self.inspect(tx=event.direction == "TX")
            for i in range(self.table.rowCount()):
                name = self.table.item(i, 1).text()
                self.field_keys[name] = f"{event.peer}.{name}"
        self.origin_seq = event.seq
        self.origin.setText(tr("bench.back", seq=event.seq))
        self.origin.setEnabled(True)
        applied = event.source == "can" or self.options() == self.settings
        self.focus_ref = ref if applied and event.direction == "RX" else None
        if self.focus_ref:
            for key in self.field_keys.values():
                if key in self.trace.visible_keys:
                    self.trace.cursor = (key, ref)
                    break
            self.trace.dirty = True

    def inspect(self, tx=False):
        self.unlink()
        self.table.setRowCount(0)
        try:
            data = bytes.fromhex(self.sample.text())
            decoder = WireDecoder(*self.options(), proto=self.proto_type(tx))
            decoder.inspect(data)
        except ValueError as exc:
            self.result.setText(str(exc))
            return
        self.result.setText(f"✓ {len(data)} B   ·   {decoder.algorithm}")
        self.display_rows(decoder.rows)

    def display_rows(self, rows):
        self.table.setRowCount(len(rows))
        for i, (pos, name, chunk, val) in enumerate(rows):
            for col, value in enumerate(
                (pos if pos is not None else "—", name, chunk.hex(" ").upper(), val)
            ):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.table.setItem(i, col, item)
        self.table.setColumnWidth(
            1, min(390, max(140, max((len(r[1]) for r in rows), default=0) * 8))
        )

    def load_dbc(self):
        self.center.window.can_page._on_load_dbc()
        self.rebuild()

    def rebuild(self):
        try:
            WireDecoder(*self.options())
            cls = self.proto_type()
        except ValueError as exc:
            self.table.setRowCount(0)
            self.result.setText(str(exc))
            return
        if self.settings != self.options():
            self.chosen = None
        offline = self.offline_model()
        if self.template.text().strip() == DETEX_LAYOUT:
            model = offline or self.center.pairs
            try:
                model.configure(self.proto_page.path.text().strip())
            except ValueError:
                # Some schemas describe only the downstream message.
                model.types = {}
                model.schema = ""
                model.reset()
            if offline:
                model.reset()
                for event in self.history().events:
                    model.feed(event)
                if not self.replay_running():
                    model.advance(0, finish=True)
        self.proto_cls = cls
        self.settings = self.options()
        if not offline:
            self.center.set_layout(self.settings, cls)
        self.inspect()
        self.reset()
        if self.isVisible():
            self.replot()

    def replot(self):
        self.reset(keep_selection=True)
        for event in self.history().events:
            if event.direction == "RX" and event.source in ("serial", "can"):
                self.pending.append(event)
                self.queued += len(event.data)
        self.drain()

    def drain(self):
        deadline = time.monotonic() + 0.004
        while self.pending:
            event = self.pending[0]
            if event.source == "serial" and len(event.data) - self.offset > 256:
                self.decode(
                    replace(event, data=event.data[self.offset : self.offset + 256]), self.offset
                )
                self.offset += 256
            else:
                self.pending.popleft()
                self.queued -= len(event.data)
                self.decode(
                    replace(event, data=event.data[self.offset :]) if self.offset else event,
                    self.offset,
                )
                self.offset = 0
            if time.monotonic() >= deadline:
                self.batch.start()
                return
        self.batch.stop()

    def reset(self, *, keep_selection=False):
        if not keep_selection:
            self.unlink()
        self.batch.stop()
        self.pending.clear()
        self.offset = self.queued = 0
        self.decoders.clear()
        self.list.clear()
        self.trace.series.clear()
        self.trace.refs.clear()
        self.trace.captions.clear()
        self.trace.levels.clear()
        self.calibration = {}
        self.trace.visible_keys.clear()
        self.trace.dirty = True
        db = self.center.window.can_page.dbc_database
        path = self.center.window.can_page.dbc_path.text()
        self.dbc.setToolTip(path)
        self.dbc.setText(f"DBC · {len(db.messages)}" if db else ("DBC ⚠" if path else "DBC —"))
        self.bad.setText(tr("bench.point_tip"))
        self.invalid = 0

    def select(self, item):
        if item.checkState() == Qt.Checked and len(self.trace.visible_keys) >= 8:
            item.setCheckState(Qt.Unchecked)
            return
        self.trace.visible_keys = [
            self.list.item(i).data(Qt.UserRole)
            for i in range(self.list.count())
            if self.list.item(i).checkState() == Qt.Checked
        ]
        if not self.creating:
            self.chosen = list(self.trace.visible_keys)
        self.trace.setMinimumHeight(max(165, len(self.trace.visible_keys) * 39 + 26))
        self.trace.dirty = True

    def setup_signal(self, *_):
        item = self.list.currentItem()
        if not item:
            self.result.setText(tr("bench.choose"))
            return
        key = item.data(Qt.UserRole)
        dash = self.center.window.dashboard_page
        spec = next((s for s in dash._items if s.bind == key), None)
        dialog = SignalSetup(self, spec or defaults(key))
        if not dialog.exec():
            return
        if spec:
            dash._items[dash._items.index(spec)] = dialog.spec
        else:
            dash._items.append(dialog.spec)
        dash.lua_source("protocol")
        dash._rebuild()
        dash._persist()
        self.replot()

    def push(self, key, stamp, value, ref=None):
        if not math.isfinite(value) or abs(value) > 1e300:
            return
        series = self.trace.series
        if key not in series and len(series) >= 256:
            return
        if key not in self.calibration:
            self.calibration[key] = next(
                (s for s in self.center.window.dashboard_page._items if s.bind == key), None
            )
        spec = self.calibration[key]
        if spec:
            value = transform(spec, value)
            if value is None or abs(value) > 1e300:
                return
        if key not in series:
            series[key] = deque(maxlen=2048)
            self.trace.refs[key] = deque(maxlen=2048)
            self.creating = True
            item = QListWidgetItem(key.replace(".payload.response.status.", "."), self.list)
            item.setData(Qt.UserRole, key)
            item.setToolTip(key)
            if self.chosen is not None:
                checked = key in self.chosen
            elif self.settings[0] == DETEX_LAYOUT:
                checked = key.endswith(
                    (".status.uptime_ms", ".status.ntc_centi_c", ".status.supply_mv")
                )
            else:
                checked = len(series) <= 3
            item.setCheckState(Qt.Checked if checked else Qt.Unchecked)
            self.creating = False
        if spec:
            level, direction = assess(spec, value)
            self.trace.levels[key] = level
            flag = {"low": "↓", "high": "↑"}.get(direction, "")
            self.trace.captions[key] = f"{flag} {spec.title or key}  {spec.unit}"
        series[key].append((stamp, value))
        self.trace.refs[key].append(ref)
        self.trace.dirty = True

    def feed(self, event):
        if event.direction != "RX" or event.source not in ("serial", "can"):
            return
        if self.pending or len(event.data) > 256:
            if len(self.pending) >= 10000 or self.queued + len(event.data) > 8 * 1024 * 1024:
                self.reset()
                self.bad.setText(tr("lab.overload"))
            self.pending.append(event)
            self.queued += len(event.data)
            if not self.batch.isActive():
                self.batch.start()
            return
        self.decode(event)

    def decode(self, event, offset=0):
        if event.source == "serial":
            stream = (event.slot, event.peer)
            if stream not in self.decoders or self.decoders[stream][0] != event.session:
                if stream not in self.decoders and len(self.decoders) >= 32:
                    return
                self.decoders[stream] = (
                    event.session,
                    WireDecoder(*self.settings, proto=self.proto_cls),
                )
            _, decoder = self.decoders[stream]
            before = decoder.errors
            last = 0
            for frame, end, size in decoder.frames(event.data):
                last = offset + end
                ref = (event.seq, offset + end, size)
                for key, value in frame.items():
                    self.push(f"{event.peer}.{key}", event.elapsed_us, value, ref)
            if last and decoder.dynamic and not decoder.header:
                self.history().frame_index.remember(event.seq, decoder.signature, last)
            if decoder.errors != before:
                self.invalid += decoder.errors - before
                self.bad.setText(f"{tr('lab.errors')} {self.invalid}")
        elif event.source == "can":
            db = self.center.window.can_page.dbc_database
            if db is None or not event.data:
                return
            try:
                arb = int(event.peer, 16)
            except ValueError:
                return
            for sig in db.decode(arb, event.data, is_extended=len(event.peer) == 8):
                key = f"{event.peer}.{sig.message}.{sig.name} {sig.unit}".strip()
                self.push(
                    key, event.elapsed_us, sig.value, (event.seq, len(event.data), len(event.data))
                )


class ProtoPage(QWidget):
    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        layout = QVBoxLayout(self)
        self.path = QLineEdit()
        self.message = QLineEdit()
        self.message.setPlaceholderText("package.Message")
        self.detex = QCheckBox("DeteXLight · CRC32")
        self.edit_button = QPushButton(tr("bench.editor"))
        self.edit_button.setObjectName("accent")
        self.edit_button.clicked.connect(self.editor)
        row(
            layout,
            button("schema", self.choose),
            self.path,
            self.message,
            self.detex,
            self.edit_button,
        )
        tip = QLabel(tr("lab.proto_hint"))
        tip.setWordWrap(True)
        layout.addWidget(tip)
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText('id: 1\nname: "board"')
        self.hex = QPlainTextEdit()
        self.hex.setPlaceholderText("HEX")
        layout.addWidget(self.text)
        row(
            layout,
            button("encode", lambda: self.run(True)),
            button("decode", lambda: self.run(False)),
        )
        layout.addWidget(self.hex)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        layout.addWidget(self.status)
        manager.task_finished.connect(self.finish)
        manager.task_failed.connect(self.failed)
        manager.task_cancelled.connect(self.cancelled)

    def editor(self):
        try:
            require_protobuf()
            from etools.ui.widgets.message_editor import MessageEditor

            if not self.path.text():
                self.choose()
                if not self.path.text():
                    return
            editor = MessageEditor(self)
            if editor.exec():
                self.run(True)
            editor.deleteLater()
        except (OSError, ValueError, KeyError) as exc:
            self.status.setText(str(exc))

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("lab.schema"), "", "Protobuf (*.proto)")
        if path:
            self.path.setText(path)

    def run(self, encode):
        path, name = self.path.text().strip(), self.message.text().strip()
        try:
            data = (
                self.text.toPlainText().encode()
                if encode
                else bytes.fromhex(self.hex.toPlainText())
            )
        except ValueError as exc:
            self.status.setText(str(exc))
            return

        framed = self.detex.isChecked()

        def convert():
            raw = unwrap_detex(data) if framed and not encode else data
            output = protobuf(path, name, raw, encode=encode)
            return encode, wrap_detex(output) if framed and encode else output

        if self.manager.start("Protobuf", convert):
            self.status.setText(tr("lab.working"))

    def finish(self, key, result):
        if key == "Protobuf":
            encoded, data = result
            if encoded:
                self.hex.setPlainText(data.hex(" ").upper())
            else:
                self.text.setPlainText(data.decode("utf8", "replace"))
            self.status.setText(f"✓ {len(data)} B")

    def failed(self, key, message):
        if key == "Protobuf":
            self.status.setText(message[:512])

    def cancelled(self, key):
        self.failed(key, "—")
