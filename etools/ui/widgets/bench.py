"""Read-only analysis of capture events and Lua case reports."""

from __future__ import annotations

import csv
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from etools.core import script_store
from etools.i18n import tr


def label(key):
    return tr("bench." + key)


def tree(headers):
    widget = QTreeWidget()
    widget.setHeaderLabels(headers)
    widget.setRootIsDecorated(False)
    widget.setAlternatingRowColors(True)
    widget.setUniformRowHeights(True)
    widget.setSortingEnabled(False)
    return widget


def export(parent, headers, rows):
    path, _ = QFileDialog.getSaveFileName(parent, label("export"), "report.csv", "CSV (*.csv)")
    if not path:
        return
    try:
        with Path(path).open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.writer(file)
            writer.writerow(headers)
            for row in rows:
                writer.writerow(
                    ["'" + s if s.lstrip().startswith(("=", "+", "-", "@")) else s for s in row]
                )
    except OSError as exc:
        QMessageBox.warning(parent, label("export"), str(exc))


class PairPage(QWidget):
    def __init__(self, dialog):
        super().__init__()
        self.dialog = dialog
        self.center = dialog.center
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 60000)
        self.timeout.setSuffix(" ms")
        self.timeout.setValue(self.center.pairs.timeout_ms)
        self.timeout.valueChanged.connect(self.on_timeout)
        self.port = QComboBox()
        self.port.addItem(label("all"), "")
        self.port.currentIndexChanged.connect(self.invalidate)
        start = QPushButton(label("start"))
        start.setObjectName("accent")
        start.clicked.connect(self.enable)
        reset = QPushButton(label("reset"))
        reset.clicked.connect(self.reset)
        save = QPushButton(label("export"))
        save.clicked.connect(self.save)
        for w in (start, self.port, QLabel(label("timeout")), self.timeout, reset, save):
            top.addWidget(w)
        layout.addLayout(top)
        self.note = QLabel(label("tip"))
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.PlainText)
        layout.addWidget(self.note)
        self.summary = tree(
            [
                tr("activity.peer"),
                label("sent"),
                label("matched"),
                label("timeout"),
                label("loss"),
                "CRC %",
                label("avg"),
                "P95 ms",
                label("failed"),
                label("unmatched"),
                label("malformed"),
            ]
        )
        self.summary.setMaximumHeight(140)
        for i in range(11):
            self.summary.setColumnWidth(i, 152 if i == 0 else 83)
        layout.addWidget(self.summary)
        self.headers = [
            tr("activity.peer"),
            "seq",
            "TX #",
            "RX #",
            label("latency"),
            tr("activity.state"),
            "Error",
        ]
        self.log = tree(self.headers)
        self.log.itemActivated.connect(self.open_event)
        self.log.setToolTip(label("pair_hint"))
        self.log.setColumnWidth(0, 180)
        self.log.setColumnWidth(5, 145)
        layout.addWidget(self.log)
        self.last = None
        self.rows = []

    def open_event(self, item, column):
        number = item.text(2 if column == 2 or not item.text(3).isdigit() else 3)
        if number.isdigit():
            self.dialog.locate(int(number))

    def current(self):
        return self.dialog.capture.offline_pairs or self.center.pairs

    def invalidate(self):
        self.last = None

    def on_timeout(self, value):
        self.current().timeout_ms = value
        self.invalidate()

    def enable(self):
        path = self.dialog.proto.path.text()
        if not path:
            self.dialog.proto.choose()
            path = self.dialog.proto.path.text()
        try:
            self.current().configure(path)
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        self.reset(replay=True)

    def reset(self, checked=False, *, replay=False):
        model = self.current()
        model.reset()
        if replay:
            for event in self.dialog.history().events:
                model.feed(event)
            if model is not self.center.pairs and not self.dialog.capture.stream:
                model.advance(0, finish=True)
        self.invalidate()
        self.refresh()

    def refresh(self):
        model = self.current()
        self.timeout.blockSignals(True)
        self.timeout.setValue(model.timeout_ms)
        self.timeout.blockSignals(False)
        if model is self.center.pairs:
            model.advance((time.monotonic_ns() - self.center.timeline.origin) // 1000)
        selected = self.port.currentData()
        sig = id(model), model.version, selected, model.schema
        if self.last == sig:
            return
        self.last = sig
        self.note.setText(
            (Path(model.schema).name + "  ·  " if model.schema else "") + label("tip")
        )
        if list(model.stats) != [self.port.itemData(i) for i in range(1, self.port.count())]:
            self.port.blockSignals(True)
            self.port.clear()
            self.port.addItem(label("all"), "")
            for key in model.stats:
                self.port.addItem(key, key)
            self.port.setCurrentIndex(max(0, self.port.findData(selected)))
            self.port.blockSignals(False)
            selected = self.port.currentData()
        self.summary.clear()
        for key, s in model.stats.items():
            if selected and selected != key:
                continue
            data = [
                key,
                s.sent,
                s.matched,
                s.timeout,
                f"{s.loss:.2f}%",
                f"{100 * s.crc / max(1, s.received):.2f}%",
                f"{sum(s.times) / len(s.times):.3f}" if s.times else "—",
                f"{s.p95:.3f}" if s.times else "—",
                s.failed,
                s.unmatched,
                s.malformed,
            ]
            item = QTreeWidgetItem(self.summary, list(map(str, data)))
            item.setToolTip(5, f"{s.crc} / {s.received}")
        self.rows = [
            [
                r.port,
                str(r.seq),
                str(r.tx),
                str(r.rx or "—"),
                f"{r.latency:.3f}" if r.latency is not None else "—",
                label(r.state),
                str(r.error),
            ]
            for r in reversed(model.rows)
            if not selected or r.port == selected
        ]
        self.log.clear()
        self.log.addTopLevelItems([QTreeWidgetItem(r) for r in self.rows[:200]])

    def save(self):
        self.refresh()
        export(self, self.headers, self.rows)


class BatchPage(QWidget):
    def __init__(self, service):
        super().__init__()
        self.service = service
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.script = QComboBox()
        self.run = QPushButton(label("run"))
        self.run.setObjectName("accent")
        self.run.clicked.connect(self.start)
        stop = QPushButton(label("stop"))
        stop.clicked.connect(service.stop)
        save = QPushButton(label("export"))
        save.clicked.connect(self.save)
        for w in (self.script, self.run, stop, save):
            bar.addWidget(w)
        layout.addLayout(bar)
        layout.addWidget(QLabel(label("batch_tip")))
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.PlainText)
        layout.addWidget(self.summary)
        self.headers = ["#", label("case"), tr("activity.state"), label("elapsed"), label("detail")]
        self.log = tree(self.headers)
        self.log.setColumnWidth(1, 275)
        layout.addWidget(self.log)
        self.rows = []
        self.count = 0
        self.passed = 0
        service.case.connect(self.result)
        service.done.connect(self.finish)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_state)
        self.timer.start(250)

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        name = self.script.currentText() or "DeteXLight_batch"
        self.script.clear()
        self.script.addItems(script_store.list_scripts())
        self.script.setCurrentText(name)
        self.update_state()

    def update_state(self):
        self.run.setEnabled(not self.service.running and bool(self.script.currentText()))

    def start(self):
        if self.service.running:
            return
        try:
            source = script_store.load_script(self.script.currentText())
            self.rows.clear()
            self.count = self.passed = 0
            self.summary.clear()
            self.log.clear()
            self.service.run_source(source, flash_writes=False)
            self.run.setEnabled(False)
        except (RuntimeError, OSError, ValueError) as exc:
            self.summary.setText(str(exc))

    def result(self, n, name, ok, ms, detail):
        if self.service.plan is not None:
            return
        if n == 1:
            self.rows.clear()
            self.log.clear()
            self.passed = 0
        self.count = n
        self.passed += int(ok)
        row = [str(n), name, label("pass" if ok else "fail"), f"{ms:.2f}", detail]
        self.rows.append(row)
        if len(self.rows) > 10000:
            del self.rows[0]
        self.log.addTopLevelItem(QTreeWidgetItem(row))
        if self.log.topLevelItemCount() > 500:
            self.log.takeTopLevelItem(0)
        self.log.scrollToBottom()
        self.summary.setText(f"{label('pass')} {self.passed}    {label('fail')} {n - self.passed}")

    def finish(self, ok, message):
        if self.service.plan is not None:
            return
        if not ok:
            self.summary.setText(self.summary.text() + "  ·  " + message[:256])
        self.update_state()

    def save(self):
        export(self, self.headers, self.rows)
