"""Additional serial sessions use the same page, transport and hotplug logic as the primary."""

from __future__ import annotations

import os

from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QTabWidget, QVBoxLayout

from etools.i18n import tr
from etools.ui.tools.script_bridges import SerialLuaBridge
from etools.ui.tools.serial_page import SerialPage


class SerialFleet(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.resize(1090, 720)
        self.setWindowTitle(tr("bench.fleet"))
        root = QVBoxLayout(self)
        row = QHBoxLayout()
        self.add_btn = QPushButton(tr("bench.add"))
        self.add_btn.setObjectName("accent")
        self.add_btn.clicked.connect(self.add_port)
        row.addWidget(self.add_btn)
        self.hint = QLabel(tr("bench.keep"))
        row.addWidget(self.hint, 1)
        timeline = QPushButton(tr("activity.timeline"))
        timeline.clicked.connect(lambda: window._show_activity())
        self.timeline_btn = timeline
        self.group_btn = QPushButton(tr("bench.groups"))
        self.group_btn.clicked.connect(lambda: window._show_activity(7))
        row.addWidget(self.group_btn)
        row.addWidget(timeline)
        root.addLayout(row)
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self.remove)
        root.addWidget(self.tabs)
        self.info = QLabel()
        self.info.setWordWrap(True)
        root.addWidget(self.info)
        window.serial_page.port_claimed = self.claimed

    def retranslate(self):
        self.setWindowTitle(tr("bench.fleet"))
        self.add_btn.setText(tr("bench.add"))
        self.hint.setText(tr("bench.keep"))
        self.group_btn.setText(tr("bench.groups"))
        self.timeline_btn.setText(tr("activity.timeline"))
        for page in self.sessions():
            page.retranslate()
            self.update_page(page)

    def sessions(self):
        return [self.tabs.widget(i) for i in range(self.tabs.count())]

    def claimed(self, page, port):
        return any(
            other is not page
            and (other.is_open or other._open_runner.busy or other._retry_port)
            and os.path.realpath(other._retry_port or other._selected_port())
            == os.path.realpath(port)
            for other in [self.window.serial_page, *self.sessions()]
        )

    def reveal(self):
        if not self.tabs.count():
            self.add_port()
        self.show()
        self.raise_()
        self.activateWindow()

    def add_port(self, *, slot=None):
        used = {page.tool_id for page in self.sessions()}
        if len(used) >= 7:
            return
        slot = slot or next(i for i in range(2, 9) if f"serial{i}" not in used)
        page = SerialPage(session=f"serial{slot}")
        page.port_claimed = self.claimed
        key = page.tool_id
        center = self.window.activity
        center.pages[key] = page
        page.connection_closed.connect(center.serial_closed)
        page.traffic.packet.connect(
            lambda direction, peer, data: center.serial_packet(
                key, direction, peer or page._selected_port(), data
            )
        )
        page.link.state_changed.connect(lambda: self.update_page(page))
        page.port_combo.currentIndexChanged.connect(lambda: self.update_page(page))
        script = self.window.script_page
        script.svc.set_bridge(key, SerialLuaBridge(page, script._ensure_pump()))
        self.tabs.addTab(page, key)
        self.tabs.setCurrentWidget(page)
        self.update_page(page)
        self.add_btn.setEnabled(len(used) < 6)
        self.info.clear()
        return page

    def update_page(self, page):
        i = self.tabs.indexOf(page)
        if i < 0:
            return
        port = page._selected_port()
        self.tabs.setTabText(
            i, f"{page.tool_id}   {port}   ·   {tr('activity.' + page.link.state.value)}"
        )
        if not page.is_open and getattr(page, "last_device", None):
            self.window.activity.reset_serial(page.last_device)
            page.last_device = None
        if page.is_open:
            page.last_device = port

    def remove(self, index):
        page = self.tabs.widget(index)
        if not page:
            return
        if (
            page.is_open
            or page._retry_port
            or page._open_runner.busy
            or page._scan_runner.busy
            or page._transferring
            or self.window.script_page.svc.running
        ):
            self.info.setText(tr("project.disconnect"))
            return
        self.tabs.removeTab(index)
        self.window.activity.pages.pop(page.tool_id, None)
        self.window.activity.groups.pop(page.tool_id, None)
        self.window.script_page.svc.host.clear_bridge(page.tool_id)
        page.shutdown()
        page.deleteLater()
        self.add_btn.setEnabled(True)
        self.info.clear()

    def snapshot(self):
        for page in self.sessions():
            page.persist_prefs()
        return {p.tool_id: p.work_tabs.currentIndex() for p in self.sessions()}

    def restore(self, slots):
        for i in range(self.tabs.count() - 1, -1, -1):
            self.remove(i)
        for key, tab in slots.items():
            page = self.add_port(slot=int(key[-1]))
            page.work_tabs.setCurrentIndex(tab)

    def shutdown(self):
        for page in self.sessions():
            self.window.script_page.svc.host.clear_bridge(page.tool_id)
            page.shutdown()
        self.close()
