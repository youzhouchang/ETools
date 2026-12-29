"""Non-modal connection/task inspector and cross-link timeline."""

from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from etools.core.proto_codec import DETEX_LAYOUT, DETEX_PACKAGE, detex_event_frame
from etools.core.timeline import export_csv
from etools.i18n import tr
from etools.ui.activity import SOURCES, source_name
from etools.ui.widgets.capture_bar import CaptureBar
from etools.ui.widgets.protocol_lab import ProtocolLab, ProtoPage


class EventModel(QAbstractTableModel):
    columns = ("#", "ms", "source", "direction", "peer", "size", "payload")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self.hex_mode = False
        self.mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)

    def rowCount(self, parent=None):  # noqa: N802
        return 0 if parent is not None and parent.isValid() else len(self.rows)

    def columnCount(self, parent=None):  # noqa: N802
        return len(self.columns)

    def headerData(self, section, orientation, role):  # noqa: N802
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            key = self.columns[section]
            return key if key == "#" else tr("activity." + key)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        e = self.rows[index.row()]
        col = index.column()
        if role == Qt.ForegroundRole and e.label:
            return QColor("#d78b23")
        if role == Qt.FontRole and col in (1, 6):
            return self.mono
        if role == Qt.ToolTipRole:
            return f"{e.utc}\n{e.preview(True)}"
        if role == Qt.DisplayRole:
            if col == 6:
                return ("⚑ " + e.label + "   " if e.label else "") + e.preview(self.hex_mode)
            return (
                e.seq,
                f"{e.elapsed_us / 1000:.3f}",
                source_name(e.source),
                e.direction,
                e.peer,
                len(e.data),
            )[col]


class ActivityDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName("activityDialog")
        self.center = window.activity
        self.resize(1020, 600)
        self.setWindowTitle(tr("activity.title"))
        self.tabs = QTabWidget()
        root = QVBoxLayout(self)
        root.addWidget(self.tabs)
        monitor = QWidget()
        layout = QVBoxLayout(monitor)
        bar = QHBoxLayout()
        self.source = QComboBox()
        self.source.addItem(tr("activity.all"), "")
        for key in SOURCES:
            self.source.addItem(source_name(key), key)
        self.direction = QComboBox()
        self.direction.addItems(["RX + TX", "RX", "TX"])
        self.query = QLineEdit()
        self.query.setPlaceholderText(tr("activity.filter"))
        self.hex_mode = QCheckBox("HEX")
        self.follow = QCheckBox(tr("activity.follow"))
        self.follow.setChecked(True)
        self.pause = QPushButton(tr("activity.pause"))
        self.pause.setCheckable(True)
        clear = QPushButton(tr("mon.clear"))
        save = QPushButton(tr("activity.export"))
        save.setObjectName("accent")
        for control in (
            self.source,
            self.direction,
            self.query,
            self.hex_mode,
            self.follow,
            self.pause,
            clear,
            save,
        ):
            bar.addWidget(control)
        layout.addLayout(bar)
        self.capture = CaptureBar(self)
        layout.addWidget(self.capture)
        self.table = QTableView()
        self.model = EventModel(self)
        self.table.setModel(self.model)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(25)
        self.table.horizontalHeader().setStretchLastSection(True)
        for col, width in enumerate([70, 120, 103, 70, 165, 70]):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table)
        self.summary = QLabel()
        layout.addWidget(self.summary)
        self.tabs.addTab(monitor, tr("activity.timeline"))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(
            [tr("activity.name"), tr("activity.state"), tr("activity.action")]
        )
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.tree.setColumnWidth(0, 225)
        self.tree.setColumnWidth(2, 145)
        self.tree.setIndentation(16)
        self.tree.setAlternatingRowColors(True)
        self.tabs.addTab(self.tree, tr("activity.management"))
        self.proto = ProtoPage(window.task_manager)
        self.proto.path.textChanged.connect(self.schema_changed)
        self.lab = ProtocolLab(self.center, self.history, self.proto)
        self.lab.offline_model = lambda: self.capture.offline_pairs
        self.lab.replay_running = lambda: bool(self.capture.stream)
        self.tabs.addTab(self.lab, tr("lab.lab"))
        self.tabs.addTab(self.proto, "Protobuf")
        from etools.ui.widgets.bench import BatchPage, PairPage

        self.pair_page = PairPage(self)
        self.batch = BatchPage(window.script_page.svc)
        self.tabs.addTab(self.pair_page, tr("bench.txns"))
        self.tabs.addTab(self.batch, tr("bench.batch"))
        self.lab_pause = QPushButton(self.pause.text())
        self.lab_pause.clicked.connect(self.pause.click)
        self.lab.layout().addWidget(self.lab_pause)
        self.capture.sync()
        self.table.doubleClicked.connect(self.inspect)
        self.capture.marks.toggled.connect(self.refresh)
        self.center.observed.connect(self.live)
        self.center.recording_changed.connect(self.record_status)
        self._signature = None
        self._snapshot = None
        self._last = -1
        self._version = None
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.refresh)
        self.tabs.currentChanged.connect(self.refresh)
        self.tabs.currentChanged.connect(self.enter_tab)
        self.source.currentIndexChanged.connect(self.refresh)
        self.direction.currentIndexChanged.connect(self.refresh)
        self.query.textChanged.connect(self.refresh)
        self.hex_mode.toggled.connect(self.refresh)
        self.pause.toggled.connect(self._pause)
        clear.clicked.connect(self._clear)
        save.clicked.connect(self._export)
        self.refresh()

    def workspace(self):
        layout, algo, skip, reverse = self.lab.settings
        src, way, pattern, label = self.center.timeline.trigger or ("", "", b"", "")
        return dict(
            signals=self.lab.chosen,
            request_timeout=self.center.pairs.timeout_ms,
            layout=layout,
            algo=algo,
            skip=skip,
            reverse=reverse,
            detex=self.proto.detex.isChecked(),
            schema=self.proto.path.text(),
            message=self.proto.message.text(),
            source=self.source.currentIndex(),
            way=self.direction.currentIndex(),
            query=self.query.text(),
            hex=self.hex_mode.isChecked(),
            follow=self.follow.isChecked(),
            trigger=pattern.hex(),
            src=src,
            direction=way,
            label=label,
        )

    def restore(self, ws):
        self.pause.setChecked(False)
        self.capture.marks.setChecked(False)
        self.source.setCurrentIndex(ws.get("source", 0))
        self.direction.setCurrentIndex(ws.get("way", 0))
        self.query.setText(ws.get("query", ""))
        self.hex_mode.setChecked(ws.get("hex", False))
        self.follow.setChecked(ws.get("follow", True))
        self.proto.text.clear()
        self.proto.hex.clear()
        self.proto.status.clear()
        self.proto.path.setText(ws.get("schema", ""))
        self.proto.detex.setChecked(ws.get("detex", False))
        self.proto.message.setText(ws.get("message", ""))
        self.center.pairs.timeout_ms = ws.get("request_timeout", 500)
        self.lab.restore(ws)
        self.capture.sync()

    def schema_changed(self, path):
        self.center.window.script_page.svc.host.protobuf_schema = path.strip()

    def history(self):
        return self.capture.offline or self.center.timeline

    def live(self, event):
        if self.capture.offline is None and self.isVisible() and self.tabs.currentIndex() == 2:
            self.lab.feed(event)

    def record_status(self, text):
        self.capture.status.setToolTip(text)
        self.capture.status.setText(text)
        self.capture.sync()

    def inspect(self, index):
        event = self.model.rows[index.row()]
        data = event.data
        if self.lab.template.text() == DETEX_LAYOUT and event.source == "serial":
            rows = self._snapshot if self._snapshot is not None else self.history().events
            data = detex_event_frame(rows, event)
        if len(data) > 1024 * 1024:
            QMessageBox.warning(self, "HEX", "Max 1 MiB")
            return
        text = data.hex(" ").upper()
        self.proto.hex.setPlainText(text)
        if (
            event.source == "serial"
            and data.startswith(b"\xa5\x5a\x01")
            and self.lab.template.text() == DETEX_LAYOUT
        ):
            self.proto.detex.setChecked(True)
            self.proto.message.setText(
                DETEX_PACKAGE
                + ("Request" if self.model.rows[index.row()].direction == "TX" else "DeviceMessage")
            )
        if len(text) > self.lab.sample.maxLength():
            self.tabs.setCurrentIndex(3)
            return
        self.lab.sample.setText(text)
        self.lab.inspect(tx=self.model.rows[index.row()].direction == "TX")
        self.tabs.setCurrentIndex(2)

    def enter_tab(self, index):
        if index == 2 and self.isVisible():
            self.lab.replot()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self.enter_tab(self.tabs.currentIndex())
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):  # noqa: N802
        self.timer.stop()
        super().hideEvent(event)

    def _pause(self, checked):
        self._snapshot = (
            list(self.history().events) if checked and self.capture.offline is None else None
        )
        self.pause.setText(tr("activity.resume" if checked else "activity.pause"))
        self.lab_pause.setText(self.pause.text())
        self._version = None
        self.refresh()

    def _clear(self):
        self.history().clear()
        self.pair_page.current().reset()
        self.lab.reset()
        self._snapshot = [] if self.pause.isChecked() else None
        self._version = None
        self.refresh()

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(
            self, tr("activity.export"), "timeline.csv", "CSV (*.csv)"
        )
        if path:
            try:
                with open(path, "w", encoding="utf-8-sig", newline="") as file:
                    export_csv(file, self.model.rows)
            except OSError as exc:
                QMessageBox.warning(self, tr("activity.export"), str(exc))

    def refresh(self, *_args):
        if self.tabs.currentIndex() == 4:
            self.pair_page.refresh()
            return
        if self.tabs.currentIndex() == 1:
            self._refresh_tree()
            return
        if self.tabs.currentIndex() in (3, 5):
            return
        timeline = self.history()
        rows = self._snapshot if self._snapshot is not None else timeline.events
        source = self.source.currentData()
        direction = self.direction.currentText() if self.direction.currentIndex() else ""
        query = self.query.text().strip().casefold()
        hex_mode = self.hex_mode.isChecked()
        marks = self.capture.marks.isChecked()
        version = (source, direction, query, hex_mode, marks)
        last = rows[-1].seq if rows else 0
        model = self.model
        if version == self._version and self._last == last:
            return
        reset = self._version != version or last < self._last
        self._version = version
        if reset:
            model.beginResetModel()
            model.rows.clear()
            model.hex_mode = hex_mode
            self._last = -1
        elif rows:
            first = rows[0].seq
            count = 0
            while count < len(model.rows) and model.rows[count].seq < first:
                count += 1
            if count:
                model.beginRemoveRows(QModelIndex(), 0, count - 1)
                del model.rows[:count]
                model.endRemoveRows()
        new = []
        for event in reversed(rows):
            if event.seq <= self._last:
                break
            if marks and not event.label:
                continue
            if source and source != event.source or direction and event.direction != direction:
                continue
            if query and query not in event.peer.casefold() and query not in event.label.casefold():
                body = event.data.hex(" ") if hex_mode else event.data.decode("utf-8", "replace")
                if query not in body.casefold():
                    continue
            new.append(event)
        if new and not reset:
            model.beginInsertRows(QModelIndex(), len(model.rows), len(model.rows) + len(new) - 1)
        model.rows.extend(reversed(new))
        if reset:
            model.endResetModel()
        elif new:
            model.endInsertRows()
        self._last = last
        self.summary.setText(
            tr("activity.summary", shown=len(model.rows), total=len(rows), dropped=timeline.dropped)
        )
        if self.follow.isChecked() and new:
            self.table.scrollToBottom()

    def _refresh_tree(self):
        groups = [self.center.connections(), self.center.tasks()]
        signature = [[(r.key, r.name, r.detail, bool(r.stop)) for r in rows] for rows in groups]
        if self._signature == signature:
            return
        self._signature = signature
        self.tree.clear()
        for name, rows in zip(("connections", "tasks"), groups, strict=True):
            group = QTreeWidgetItem(self.tree, [tr("activity." + name), str(len(rows))])
            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)
            for row in rows:
                item = QTreeWidgetItem(group, [row.name, row.detail])
                item.setToolTip(1, row.detail)
                if row.stop:
                    action = "stop"
                    if name == "connections" and self.center.state(row.key).value == "online":
                        action = "disconnect"
                    button = QPushButton(tr("activity." + action))
                    button.setObjectName("ghost")
                    button.clicked.connect(lambda _, k=row.key, g=name: self._stop(g, k))
                    self.tree.setItemWidget(item, 2, button)
            group.setExpanded(True)

    def _stop(self, group, key):
        rows = self.center.connections() if group == "connections" else self.center.tasks()
        for row in rows:
            if row.key == key and row.stop:
                row.stop()
                break
        self.refresh()
