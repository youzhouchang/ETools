"""Timeline controls. Replay never calls a transport or a live automation hook."""

from __future__ import annotations

import time

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from etools.core.timeline import Timeline
from etools.core.timeline_capture import read_capture
from etools.i18n import tr
from etools.ui.activity import SOURCES, source_name
from etools.ui.widgets.protocol_lab import button, row


class CaptureBar(QWidget):
    def __init__(self, dialog):
        super().__init__()
        self.dialog = dialog
        self.center = dialog.center
        self.offline_pairs = None
        self.offline = None
        self.stream = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        bar = QHBoxLayout(self)
        bar.setContentsMargins(0, 0, 0, 0)
        self.trigger = button("trigger", self.configure)
        self.mark = button("mark", self.annotate)
        self.marks = QCheckBox(tr("lab.marks"))
        self.record = button("capture", self.toggle)
        self.play = button("replay", self.start)
        self.speed = QComboBox()
        for speed in (0.25, 0.5, 1, 2, 4, 10):
            self.speed.addItem(f"{speed}×", speed)
        self.speed.setCurrentIndex(2)
        self.status = QLabel()
        self.status.setMaximumWidth(175)
        for w in (
            self.trigger,
            self.mark,
            self.marks,
            self.record,
            self.speed,
            self.play,
            self.status,
        ):
            bar.addWidget(w)
        bar.addStretch()
        self.sync()

    def sync(self):
        active = self.center.recorder is not None
        self.record.setText(tr("lab.finish" if active else "lab.capture"))
        self.play.setEnabled(not active)
        offline = self.offline is not None
        self.play.setText(tr("lab.live" if offline else "lab.replay"))
        for w in (self.trigger, self.mark, self.record):
            w.setEnabled(not offline)
        if active and self.center.recorder.done.is_set():
            self.record.setEnabled(False)
            self.record.setText(tr("lab.flushing"))
        self.trigger.setText(tr("lab.armed" if self.center.timeline.trigger else "lab.trigger"))
        self.dialog.pause.setEnabled(not offline or self.stream is not None)
        if hasattr(self.dialog, "lab_pause"):
            self.dialog.lab_pause.setVisible(offline)
            self.dialog.lab_pause.setEnabled(self.stream is not None)
            self.dialog.tabs.setTabText(
                2, tr("lab.lab") + (" · " + tr("lab.replay") if offline else "")
            )

    def configure(self):
        d = QDialog(self)
        d.setWindowTitle(tr("lab.trigger"))
        layout = QVBoxLayout(d)
        source = QComboBox()
        source.addItem(tr("activity.all"), "")
        for key in SOURCES:
            source.addItem(source_name(key), key)
        direction = QComboBox()
        direction.addItems(["RX + TX", "RX", "TX"])
        hex_mode = QCheckBox("HEX")
        row(layout, source, direction, hex_mode)
        pattern = QLineEdit()
        label = QLineEdit()
        label.setPlaceholderText(tr("lab.note"))
        for w in (pattern, label):
            w.setMaxLength(256)
            layout.addWidget(w)
        pattern.setMaxLength(768)
        old = self.center.timeline.trigger
        if old:
            src, way, data, name = old
            source.setCurrentIndex(source.findData(src))
            if way:
                direction.setCurrentText(way)
            hex_mode.setChecked(True)
            pattern.setText(data.hex(" "))
            label.setText(name)
        layout.addWidget(QLabel(tr("lab.trigger_hint")))
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(d.accept)
        buttons.rejected.connect(d.reject)
        layout.addWidget(buttons)
        while d.exec():
            try:
                data = (
                    bytes.fromhex(pattern.text())
                    if hex_mode.isChecked()
                    else pattern.text().encode()
                )
                if len(data) > 256:
                    raise ValueError("Max 256 B")
            except ValueError as exc:
                QMessageBox.warning(self, tr("lab.trigger"), str(exc))
                continue
            self.center.timeline.trigger = (
                (
                    source.currentData(),
                    direction.currentText() if direction.currentIndex() else "",
                    data,
                    label.text() or tr("lab.trigger"),
                )
                if data
                else None
            )
            self.sync()
            break

    def annotate(self):
        name, ok = QInputDialog.getText(self, tr("lab.stamp"), tr("lab.note"))
        if ok and name.strip():
            self.center.timeline.add("mark", "-", "", b"", name.strip()[:256])
            self.dialog.refresh()

    def toggle(self):
        if self.center.recorder:
            self.center.stop_recording()
        else:
            path, _ = QFileDialog.getSaveFileName(
                self, tr("lab.capture"), "session.etlog", "ETools (*.etlog)"
            )
            if path:
                try:
                    self.center.start_recording(path)
                except OSError as exc:
                    QMessageBox.warning(self, tr("lab.capture"), str(exc))
        self.sync()

    def start(self):
        if self.offline is not None:
            self.leave()
            return
        path, _ = QFileDialog.getOpenFileName(self, tr("lab.replay"), "", "ETools (*.etlog)")
        if path:
            self.open_file(path)

    def open_file(self, path):
        try:
            stream = read_capture(path)
            first = next(stream, None)
            if first is None:
                raise ValueError("Empty capture")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr("lab.replay"), str(exc))
            return
        self.dialog.pause.setChecked(False)
        from etools.core.transactions import Transactions

        self.offline_pairs = Transactions(self.center.pairs.timeout_ms)
        self.offline_pairs.types = self.center.pairs.types
        self.offline_pairs.schema = self.center.pairs.schema
        self.offline = Timeline()
        self.dialog.lab.reset()
        self.dialog._version = None
        self.stream = stream
        self.event = first
        self.origin = first.elapsed_us
        self.last = time.monotonic_ns()
        self.position = 0
        self.timer.start(15)
        self.sync()
        self.tick()

    def tick(self):
        now = time.monotonic_ns()
        if not self.dialog.pause.isChecked():
            self.position += (now - self.last) / 1000 * self.speed.currentData()
        self.last = now
        if self.dialog.pause.isChecked():
            return
        self.status.setText(f"▶ {self.position / 1e6:.2f} s")
        try:
            for _ in range(256):
                if self.event.elapsed_us - self.origin > self.position:
                    break
                self.offline.append(self.event)
                self.offline_pairs.feed(self.event)
                self.dialog.lab.feed(self.event)
                self.event = next(self.stream, None)
                if self.event is None:
                    self.finish(tr("lab.done"))
                    break
                if time.monotonic_ns() - now > 6_000_000:
                    break
        except (OSError, ValueError) as exc:
            self.finish("!")
            QMessageBox.warning(self, tr("lab.replay"), str(exc))

    def finish(self, text):
        self.timer.stop()
        if self.stream:
            self.stream.close()
            self.stream = None
        if self.offline_pairs:
            self.offline_pairs.advance(0, finish=True)
        self.status.setText(text)
        self.sync()
        self.dialog.refresh()

    def leave(self):
        self.finish("")
        self.offline_pairs = None
        self.offline = None
        self.dialog.pause.setChecked(False)
        self.dialog._version = None
        self.dialog.lab.reset()
        self.sync()
        self.dialog.refresh()
