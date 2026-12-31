"""Non-modal connection/task inspector and cross-link timeline."""

from __future__ import annotations

import time

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QKeySequence, QShortcut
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
from etools.core.protocol_lab import WireDecoder, scan_frames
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
            peer = " · ".join(filter(None, (e.group, e.slot, e.peer)))
            return f"{e.utc}\n{peer}\n{e.preview(True)}"
        if role == Qt.DisplayRole:
            if col == 6:
                return ("⚑ " + e.label + "   " if e.label else "") + e.preview(self.hex_mode)
            return (
                e.seq,
                f"{e.elapsed_us / 1000:.3f}",
                source_name(e.source),
                e.direction,
                " · ".join(filter(None, (e.group, e.slot, e.peer))),
                len(e.data),
            )[col]


class ActivityDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName("activityDialog")
        self.center = window.activity
        self._search = None
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(5)
        self._search_timer.timeout.connect(self._advance_search)
        self.resize(1020, 648)
        self.setWindowTitle(tr("activity.title"))
        self.tabs = QTabWidget()
        self.tabs.setObjectName("benchTabs")
        self.tabs.setUsesScrollButtons(True)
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
        self.group_filter = QComboBox()
        self.group_filter.setMaximumWidth(180)
        self.group_filter.addItem(tr("bench.all_groups"), "")
        self.capture.layout().insertWidget(0, self.group_filter)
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
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        for col, width in enumerate([70, 120, 103, 70, 165, 70]):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table)
        self.empty = QLabel(tr("bench.timeline_empty"), self.table.viewport())
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setObjectName("hint")
        self.empty.setAttribute(Qt.WA_TransparentForMouseEvents)
        empty_layout = QVBoxLayout(self.table.viewport())
        empty_layout.addWidget(self.empty)
        self.summary = QLabel()
        self.summary.setObjectName("benchSummary")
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
        self.lab = ProtocolLab(self.center, self.plot_history, self.proto)
        self.lab.locate.connect(self.locate)
        self.lab.frame_selected.connect(lambda pair: self.fill_proto(*pair))
        self.lab.offline_model = lambda: self.capture.offline_pairs
        self.lab.replay_running = lambda: bool(self.capture.stream)
        self.tabs.addTab(self.lab, tr("lab.lab"))
        self.tabs.addTab(self.proto, "Protobuf")
        from etools.ui.widgets.bench import BatchPage, PairPage

        self.pair_page = PairPage(self)
        self.batch = BatchPage(window.script_page.svc)
        self.tabs.addTab(self.pair_page, tr("bench.txns"))
        self.tabs.addTab(self.batch, tr("bench.batch"))
        from etools.ui.widgets.group_page import GroupPage
        from etools.ui.widgets.suite_page import SuitePage

        self.suites = SuitePage(self)
        self.groups = GroupPage(self)
        self.tabs.addTab(self.suites, tr("bench.suites"))
        self.tabs.addTab(self.groups, tr("bench.groups"))
        self.lab_pause = QPushButton(self.pause.text())
        self.lab_pause.clicked.connect(self.pause.click)
        self.lab.layout().addWidget(self.lab_pause)
        self.capture.sync()
        self.table.activated.connect(self.inspect)
        self.table.setToolTip(tr("bench.inspect_hint"))
        self.group_filter.currentIndexChanged.connect(self.refresh)
        self.find_shortcut = QShortcut(QKeySequence.Find, self)
        self.find_shortcut.activated.connect(self.focus_search)
        self.back_shortcut = QShortcut(QKeySequence("Alt+Left"), self)
        self.back_shortcut.activated.connect(self.return_to_event)
        for key, tab in (("T", 0), ("J", 6), ("G", 7)):
            shortcut = QShortcut(QKeySequence("Ctrl+Shift+" + key), self)
            shortcut.activated.connect(lambda index=tab: self.tabs.setCurrentIndex(index))
        self.capture.marks.toggled.connect(self.refresh)
        self.center.observed.connect(self.live)
        self.center.recording_changed.connect(self.record_status)
        self._signature = None
        self._snapshot = None
        self._snapshot_groups = set()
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
        self.group_filter.setCurrentIndex(0)
        self.suites.reset()
        if self.groups.active:
            self.groups.finish()
        self.groups.observation = None
        self.groups.futures.clear()
        self.groups.populate()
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

    def plot_history(self):
        if self._snapshot is not None:
            from types import SimpleNamespace

            return SimpleNamespace(events=self._snapshot, frame_index=self._snapshot_index)
        return self.history()

    def live(self, event):
        if (
            self._snapshot is None
            and self.capture.offline is None
            and self.isVisible()
            and self.tabs.currentIndex() == 2
        ):
            self.lab.feed(event)

    def record_status(self, text):
        self.capture.status.setToolTip(text)
        self.capture.status.setText(text)
        self.capture.sync()

    def focus_search(self):
        self.tabs.setCurrentIndex(0)
        self.query.setFocus()
        self.query.selectAll()

    def return_to_event(self):
        if self.tabs.currentIndex() == 2 and self.lab.origin_seq:
            self.locate(self.lab.origin_seq)

    def filter_group(self, group):
        self.tabs.setCurrentIndex(0)
        self.source.setCurrentIndex(0)
        self.direction.setCurrentIndex(0)
        self.query.clear()
        self.capture.marks.setChecked(False)
        self.refresh()
        self.group_filter.setCurrentIndex(max(0, self.group_filter.findData(group)))

    def locate(self, seq):
        rows = self.plot_history().events
        if not any(e.seq == seq for e in rows):
            if self._snapshot is not None and any(e.seq == seq for e in self.history().events):
                self.center.window.statusBar().showMessage(tr("bench.paused_event"), 5000)
                self.summary.setText(tr("bench.paused_event"))
                return False
            self.center.window.statusBar().showMessage(tr("bench.evicted"), 5000)
            self.lab.result.setText(tr("bench.evicted"))
            self.summary.setText(tr("bench.evicted"))
            return False
        self.follow.setChecked(False)
        self.tabs.setCurrentIndex(0)
        self.refresh()
        if not any(e.seq == seq for e in self.model.rows):
            self.filter_group("")
        for row, e in enumerate(self.model.rows):
            if e.seq == seq:
                self.table.selectRow(row)
                self.table.scrollTo(self.model.index(row, 0), QAbstractItemView.PositionAtCenter)
                self.table.setFocus()
                return True
        return False

    def fill_proto(self, event, data):
        self.proto.hex.setPlainText(data.hex(" ").upper())
        if (
            event.source == "serial"
            and data.startswith(b"\xa5\x5a\x01")
            and self.lab.template.text().strip() == DETEX_LAYOUT
        ):
            self.proto.detex.setChecked(True)
            self.proto.message.setText(
                DETEX_PACKAGE + ("Request" if event.direction == "TX" else "DeviceMessage")
            )

    def inspect(self, index):
        self._stop_search()
        if not index.isValid() or index.row() >= len(self.model.rows):
            return
        event = self.model.rows[index.row()]
        data = event.data
        ref = (event.seq, len(data), len(data)) if event.source == "can" else None
        if event.source == "serial":
            history = self.plot_history()
            rows = tuple(history.events)
            try:
                decoder = WireDecoder(
                    *self.lab.options(), proto=self.lab.proto_type(event.direction == "TX")
                )
            except ValueError:
                if self.lab.template.text().strip() == DETEX_LAYOUT:
                    data = detex_event_frame(rows, event)
            else:
                self._search = (
                    event,
                    history.frame_index,
                    self.lab.options(),
                    scan_frames(rows, event, decoder, history.frame_index),
                )
                self._advance_search()
                return
        self._display_frame(event, data, ref)

    def _stop_search(self):
        self._search_timer.stop()
        self._search = None

    def _advance_search(self):
        if self._search is None:
            return
        event, index, options, batches = self._search
        if self.plot_history().frame_index is not index or self.lab.options() != options:
            self._stop_search()
            return
        deadline = time.monotonic() + 0.004
        for result in batches:
            if result is not None:
                self._stop_search()
                self._display_frame(event, *result)
                return
            if time.monotonic() >= deadline:
                self._search_timer.start()
                return

    def _display_frame(self, event, data, ref):
        if len(data) > 1024 * 1024:
            QMessageBox.warning(self, "HEX", "Max 1 MiB")
            return
        self.fill_proto(event, data)
        if 3 * len(data) - 1 > self.lab.sample.maxLength():
            self.tabs.setCurrentIndex(3)
            return
        self.tabs.setCurrentIndex(2)
        self.lab.inspect_event(event, data, ref)

    def enter_tab(self, index):
        self._stop_search()
        if index == 2 and self.isVisible():
            self.lab.replot()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self.enter_tab(self.tabs.currentIndex())
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):  # noqa: N802
        self._stop_search()
        self.timer.stop()
        super().hideEvent(event)

    def _pause(self, checked):
        self._stop_search()
        self._snapshot_index = self.history().frame_index
        self._snapshot = (
            list(self.history().events) if checked and self.capture.offline is None else None
        )
        self._snapshot_groups = set(self.history().group_counts) if self._snapshot else set()
        self.pause.setText(tr("activity.resume" if checked else "activity.pause"))
        self.lab_pause.setText(self.pause.text())
        self._version = None
        if self.tabs.currentIndex() == 2 and self.capture.offline is None:
            self.lab.replot()
        self.refresh()

    def _clear(self):
        self._stop_search()
        if self.groups.active and self.capture.offline is None:
            self.groups.finish()
        self.history().clear()
        self._snapshot_index = self.history().frame_index
        self.pair_page.current().reset()
        self.lab.reset()
        self._snapshot = [] if self.pause.isChecked() else None
        self._snapshot_groups.clear()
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
        if self.tabs.currentIndex() not in (0, 2):
            return
        timeline = self.history()
        rows = self._snapshot if self._snapshot is not None else timeline.events
        source = self.source.currentData()
        direction = self.direction.currentText() if self.direction.currentIndex() else ""
        query = self.query.text().strip().casefold()
        hex_mode = self.hex_mode.isChecked()
        marks = self.capture.marks.isChecked()
        group = self.group_filter.currentData()
        groups = set(self._snapshot_groups if self._snapshot is not None else timeline.group_counts)
        if self.capture.offline is None:
            groups.update(self.center.groups.values())
        if getattr(self, "_group_version", None) != groups:
            self._group_version = groups
            self.group_filter.blockSignals(True)
            self.group_filter.clear()
            self.group_filter.addItem(tr("bench.all_groups"), "")
            for item in sorted(groups):
                self.group_filter.addItem(item, item)
            self.group_filter.setCurrentIndex(max(0, self.group_filter.findData(group)))
            self.group_filter.blockSignals(False)
            group = self.group_filter.currentData()
        version = (source, direction, query, hex_mode, marks, group)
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
            if group and event.group != group:
                continue
            if marks and not event.label:
                continue
            if source and source != event.source or direction and event.direction != direction:
                continue
            if query and not any(
                query in s.casefold() for s in (event.peer, event.label, event.group, event.slot)
            ):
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
        self.empty.setVisible(not model.rows)
        if not model.rows:
            self.empty.setText(tr("bench.filtered_empty" if rows else "bench.timeline_empty"))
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
