"""Group serial sessions, observe in parallel and navigate to the first matching events."""

from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from etools.core.bench_plan import SLOTS, GroupWindow
from etools.core.mcp_server import ToolError
from etools.i18n import tr
from etools.ui.widgets.bench import label, tree
from etools.ui.widgets.suite_page import action, note, toolbar


class GroupPage(QWidget):
    def __init__(self, dialog):
        super().__init__()
        self.dialog = dialog
        self.center = dialog.center
        self.window = self.center.window
        self.active = False
        self.observation = None
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.tick)
        self.center.observed.connect(self.feed)
        self.center.serial_closed.connect(self.closed)
        layout = QVBoxLayout(self)
        self.status = note(label("group_empty"))
        self.status.setObjectName("benchSummary")
        self.group = QComboBox()
        self.group.setMinimumWidth(130)
        self.group.currentTextChanged.connect(self.show_members)
        self.expect = QLineEdit()
        self.expect.setPlaceholderText(label("group_expect"))
        self.expect.setMaxLength(768)
        self.duration = QSpinBox()
        self.duration.setRange(1, 60000)
        self.duration.setValue(2000)
        self.duration.setSuffix(" ms")
        self.watch = action("watch", self.start, accent=True)
        self.stop = action("stop", self.finish)
        self.stop.setEnabled(False)
        toolbar(
            layout,
            QLabel(label("group")),
            self.group,
            self.expect,
            self.duration,
            self.watch,
            self.stop,
        )
        self.payload = QLineEdit()
        self.payload.setMaxLength(12288)
        self.payload.setPlaceholderText(label("group_send_hint"))
        self.send = action("send_group", lambda: self.start(transmit=True))
        self.payload.textChanged.connect(self.update_actions)
        self.go = action("view_group", self.view_group)
        toolbar(layout, QLabel("TX · HEX"), self.payload, self.send, self.go)
        layout.addWidget(note(label("group_help")))
        self.table = tree(
            [
                label("slot"),
                tr("activity.peer"),
                label("group"),
                label("state"),
                "RX #",
                label("relative"),
                "TX",
            ]
        )
        self.table.header().setSectionResizeMode(1, QHeaderView.Stretch)
        for i, width in enumerate((100, 155, 155, 112, 85, 110, 105)):
            self.table.setColumnWidth(i, width)
        self.table.itemActivated.connect(self.jump)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self.items = {}
        self.inputs = {}
        self.futures = {}
        self.keys = {}

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self.populate()
        self.timer.start()

    def hideEvent(self, event):  # noqa: N802
        if not self.active:
            self.timer.stop()
        super().hideEvent(event)

    def populate(self):
        if self.active:
            return
        self.items.clear()
        self.inputs.clear()
        self.table.clear()
        for slot in SLOTS:
            if slot not in self.center.pages:
                continue
            item = QTreeWidgetItem(self.table, [slot])
            self.items[slot] = item
            edit = QLineEdit(self.center.groups.get(slot, ""))
            edit.setMaxLength(32)
            edit.setPlaceholderText(label("ungrouped"))
            edit.textChanged.connect(lambda text, s=slot: self.assign(s, text))
            self.inputs[slot] = edit
            self.table.setItemWidget(item, 2, edit)
        self.update_groups()
        self.tick()

    def assign(self, slot, name):
        if self.active or slot not in self.center.pages:
            return
        name = name.strip()
        if name and name.isprintable():
            self.center.groups[slot] = name
        else:
            self.center.groups.pop(slot, None)
        self.update_groups()

    def update_groups(self):
        current = self.group.currentText()
        self.group.blockSignals(True)
        self.group.clear()
        self.group.addItems(sorted(set(self.center.groups.values())))
        self.group.setCurrentText(current)
        self.group.blockSignals(False)
        self.go.setEnabled(bool(self.group.count()))
        self.show_members()

    def show_members(self):
        self.update_actions()
        if (
            not self.active
            and self.observation
            and (
                self.group.currentText() != self.observation.group
                or set(self.members()) != set(self.observation.slots)
            )
        ):
            self.observation = None
            self.futures.clear()
        if self.observation is None:
            self.status.setText(
                tr("bench.group_ready", group=self.group.currentText(), n=len(self.members()))
                if self.members()
                else label("group_empty")
            )

    def members(self):
        return [
            s
            for s in SLOTS
            if self.group.currentText() and self.center.groups.get(s) == self.group.currentText()
        ]

    def preflight(self, slots, transmit):
        if not slots or self.active or self.dialog.capture.offline is not None:
            raise ValueError(label("group_choose"))
        if transmit and (self.window.script_page.svc.running or self.window.workflow_active):
            raise ValueError(label("group_busy"))
        keys = {}
        for slot in slots:
            page = self.center.pages.get(slot)
            key = page.connection_key() if page else None
            if not key or (
                transmit
                and (
                    page._transferring
                    or page._script_running
                    or page._cyclic_timer.isActive()
                    or page.writer.pending
                )
            ):
                raise ValueError(f"{slot} · " + label("group_busy"))
            keys[slot] = key
        return keys

    def start(self, checked=False, *, transmit=False):
        sessions = self.window.mcp_service.sessions
        reserved = []
        try:
            slots = self.members()
            group = self.group.currentText()
            keys = self.preflight(slots, transmit)
            pattern = bytes.fromhex(self.expect.text())
            if len(pattern) > 256:
                raise ValueError(label("group_expect"))
            payload = bytes.fromhex(self.payload.text()) if transmit else b""
            if transmit:
                if not 1 <= len(payload) <= 4096:
                    raise ValueError(label("group_send_hint"))
                lines = [f"{s}   {k[0]}" for s, k in keys.items()]
                box = QMessageBox(self)
                box.setTextFormat(Qt.PlainText)
                box.setText(label("confirm_send") + "\n" + "\n".join(lines) + f"\n{len(payload)} B")
                box.setInformativeText(
                    payload[:48].hex(" ").upper() + ("…" if len(payload) > 48 else "")
                )
                box.setDetailedText(payload.hex(" ").upper())
                box.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
                box.setDefaultButton(QMessageBox.Cancel)
                if box.exec() != QMessageBox.Yes:
                    return
                if (
                    keys != self.preflight(slots, True)
                    or self.members() != slots
                    or group != self.group.currentText()
                ):
                    raise ValueError(label("group_changed"))
                for slot in slots:
                    sessions.reserve(slot)
                    reserved.append(slot)
            timeline = self.center.timeline
            timeline.add(
                "mark", "-", group, b"", label("send_group" if transmit else "watch"), group=group
            )
            self.keys = keys
            self.futures = {}
            self.observation = GroupWindow(
                group, slots, timeline.events[-1], pattern, self.duration.value()
            )
            self.active = True
            self.lock(True)
            if transmit:
                for slot in slots:
                    future = self.center.pages[slot].enqueue_write(payload)
                    if future is None:
                        self.observation.errors[slot] = label("fail")
                    else:
                        self.futures[slot] = future
                        sessions.track_write(slot, future)
            self.timer.start()
            self.tick()
        except (ValueError, ToolError, RuntimeError) as exc:
            self.status.setText(str(exc))
        finally:
            for slot in reserved:
                sessions.release(slot)

    def lock(self, active):
        for w in (*self.inputs.values(), self.expect, self.duration, self.group, self.payload):
            w.setEnabled(not active)
        self.stop.setEnabled(active)

    def feed(self, event):
        if self.active:
            if event.slot in self.keys and event.peer == self.keys[event.slot][0]:
                self.observation.feed(event)

    def closed(self, slot):
        if self.active and slot in self.keys:
            self.observation.errors[slot] = tr("activity.closed")

    def finish(self):
        self.active = False
        self.lock(False)
        for f in self.futures.values():
            if not f.done():
                f.cancel()
        self.tick(finishing=True)
        if not self.isVisible():
            self.timer.stop()

    def update_actions(self):
        enabled = not self.active and self.dialog.capture.offline is None and bool(self.members())
        self.watch.setEnabled(enabled)
        self.send.setEnabled(enabled and bool(self.payload.text().strip()))

    def tick(self, *, finishing=False):
        if not self.active and set(self.items) != set(SLOTS).intersection(self.center.pages):
            self.populate()
            return
        self.update_actions()
        obs = self.observation
        for slot, item in self.items.items():
            page = self.center.pages.get(slot)
            item.setText(1, page._selected_port() if page else "—")
            item.setText(3, tr("activity." + page.link.state.value) if page else "—")
            hit = obs.matches.get(slot) if obs else None
            item.setText(4, str(hit["seq"]) if hit else "—")
            item.setText(5, f"{hit['delay_ms']:.3f}" if hit else "—")
            f = self.futures.get(slot)
            state = "—"
            if f:
                if not f.done():
                    state = label("pending")
                elif f.cancelled() or f.exception() is not None:
                    obs.errors[slot] = label("fail")
                else:
                    state = label("sent_ok")
            item.setText(6, obs.errors.get(slot, state) if obs else state)
        # Keep a subsequent preflight error visible until the next observation.
        if not obs or not (self.active or finishing):
            return
        report = obs.result()
        if self.active:
            elapsed = (time.monotonic_ns() - self.center.timeline.origin) // 1000
            if (
                elapsed >= obs.deadline
                or all(s in obs.matches or s in obs.errors for s in obs.slots)
                and all(f.done() for f in self.futures.values())
            ):
                self.finish()
                return
        self.status.setText(
            tr(
                "bench.group_stats",
                group=obs.group,
                seq=obs.marker.seq,
                state=label("watch" if self.active else "plan_done"),
                n=len(obs.matches),
                total=len(obs.slots),
                skew=report["skew_ms"] if report["skew_ms"] is not None else "—",
                missing=", ".join(report["missing"]) or "—",
            )
        )

    def jump(self, item, column):
        if self.observation and self.dialog.capture.offline is None:
            hit = self.observation.matches.get(item.text(0))
            if hit:
                self.dialog.locate(hit["seq"])

    def view_group(self):
        self.dialog.filter_group(self.group.currentText())
