"""Program (MCU flash) workspace — same ToolPage shell language as other tools."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QFrame,
    QGroupBox,
    QLabel,
    QProgressBar,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from etools.i18n import tr
from etools.ui.icons import set_tab_icon
from etools.ui.persist import bind_state
from etools.ui.shell import ToolActionSpec
from etools.ui.tools.base import ToolPage
from etools.ui.widgets.device_manager import DeviceManagerPanel
from etools.ui.widgets.diag_panel import DiagPanel
from etools.ui.widgets.ext_flash_box import ExtFlashBox
from etools.ui.widgets.flash_panel import FlashPanel
from etools.ui.widgets.flash_tools_panel import FlashToolsPanel
from etools.ui.widgets.hex_preview import HexPreviewPanel
from etools.ui.widgets.log_panel import LogPanel
from etools.ui.widgets.probe_panel import ProbePanel
from etools.ui.widgets.rtt_panel import RttPanel
from etools.ui.widgets.swo_panel import SwvPanel
from etools.ui.widgets.target_info_panel import TargetInfoPanel
from etools.ui.widgets.variable_monitor import VariableMonitorPanel


class _ShrinkPane(QWidget):
    """Right column that may be narrowed so the left splitter handle can move."""

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), 240), hint.height())


# object name, tab icon key, i18n key — widget order must follow this list
_TAB_SPEC = (
    ("tabHex", "hex", "tab.hex"),
    ("tabFlash", "program", "tab.flash"),
    ("tabTools", "chip", "tab.tools"),
    ("tabDevices", "devices", "tab.devices"),
    ("tabRtt", "rtt", "tab.rtt"),
    ("tabSwo", "swv", "tab.swo"),
    ("tabMonitor", "monitor", "tab.monitor"),
    ("tabDiag", "warning", "tab.diag"),
)


class ProgramPage(ToolPage):
    """Left probe rail + right flash tabs + bottom progress/log."""

    tool_id = "program"
    tool_title_key = "tool.program"

    def _build(self) -> None:
        self._handlers: dict[str, Callable[[], Any]] = {}

        self.probe_panel = ProbePanel()
        self.flash_panel = FlashPanel()
        self.target_info_panel = TargetInfoPanel()
        self.hex_preview = HexPreviewPanel()
        self.device_manager = DeviceManagerPanel()
        self.probe_panel.missing_pack.clicked.connect(self._install_missing)
        self.device_manager.busy_changed.connect(self.probe_panel.missing_pack.setDisabled)
        self.probe_panel.missing_pack.setDisabled(self.device_manager.busy)
        self.device_manager.target_selected.connect(self._select_device)
        self.rtt_panel = RttPanel()
        self.swo_panel = SwvPanel()
        self.variable_monitor = VariableMonitorPanel()
        self.diag_panel = DiagPanel()
        self.flash_tools = FlashToolsPanel()
        self.ext_flash_box = ExtFlashBox()
        self.diag_panel.set_firmware_getter(self.flash_panel.firmware_path)
        self.rtt_panel.data_received.connect(self.variable_monitor.feed_rtt_data)
        self.swo_panel.data_received.connect(self.variable_monitor.feed_swo_data)
        self.log_panel = LogPanel()

        # Left context: one GroupBox wrapping probe + target info.
        scroll = self.splitter.widget(0)
        left_box = QGroupBox(tr("probe.group"))
        left_box.setObjectName("ctxGroup")
        self.left_box = left_box
        left_lay = QVBoxLayout(left_box)
        left_lay.setContentsMargins(8, 8, 8, 8)
        left_lay.setSpacing(6)
        left_lay.addWidget(self.probe_panel, 0)
        sep = QFrame()
        sep.setObjectName("leftGroupSep")
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        sep.setFixedHeight(1)
        left_lay.addWidget(sep)
        left_lay.addWidget(self.target_info_panel, 1)
        for panel in (self.probe_panel, self.target_info_panel):
            title = panel._form.findChild(QLabel, "panelTitle")
            if title is not None:
                title.hide()
            panel._form.setStyleSheet("QWidget#panel { border: none; background: transparent; }")
        if isinstance(scroll, QScrollArea):
            scroll.setWidget(left_box)
        else:
            self.splitter.insertWidget(0, left_box)
        self.set_left_width(260)

        # Right: tabs + progress/log
        self.main_tabs = QTabWidget()
        self.main_tabs.setObjectName("mainTabs")
        tab_widgets = {
            "tabHex": self.hex_preview,
            "tabFlash": self.flash_panel,
            "tabTools": self.flash_tools,
            "tabDevices": self.device_manager,
            "tabRtt": self.rtt_panel,
            "tabSwo": self.swo_panel,
            "tabMonitor": self.variable_monitor,
            "tabDiag": self.diag_panel,
        }
        for obj_name, _icon, _key in _TAB_SPEC:
            page = QWidget()
            page.setObjectName(obj_name)
            lay = QVBoxLayout(page)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(tab_widgets[obj_name], 1)
            if obj_name == "tabFlash":
                lay.setStretch(0, 0)
                lay.addWidget(self.ext_flash_box, 0)
                lay.addStretch(1)
            self.main_tabs.addTab(page, "")

        bottom = QWidget()
        bottom.setObjectName("programBottom")
        bottom_lay = QVBoxLayout(bottom)
        bottom_lay.setContentsMargins(0, 6, 0, 0)
        bottom_lay.setSpacing(6)
        self.progress_label = QLabel("")
        self.progress_label.setObjectName("progressLabel")
        self.progress_label.hide()
        self.progress = QProgressBar()
        self.progress.setObjectName("progressBar")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(10)
        self.progress.show()
        bottom_lay.addWidget(self.progress_label)
        bottom_lay.addWidget(self.progress)
        bottom_lay.addWidget(self.log_panel, 1)
        bottom.setMinimumHeight(150)
        bottom.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        right_split = QSplitter(Qt.Orientation.Vertical)
        right_split.setObjectName("programRightSplit")
        right_split.setChildrenCollapsible(False)
        right_split.addWidget(self.main_tabs)
        right_split.addWidget(bottom)
        right_split.setStretchFactor(0, 2)
        right_split.setStretchFactor(1, 1)
        right_split.setSizes([400, 280])

        self.main_layout.addWidget(right_split, 1)
        bind_state("program", main_tab=self.main_tabs, right_split=right_split)
        # Hex and device tables report a minimum wider than the window, which
        # freezes the splitter. Cap the pane so the handle can move.
        pane = _ShrinkPane()
        pane_lay = QVBoxLayout(pane)
        pane_lay.setContentsMargins(0, 0, 0, 0)
        pane_lay.setSpacing(0)
        host = self.splitter.replaceWidget(1, pane)
        pane_lay.addWidget(host)
        # Keep a Python reference so the pane is not deleted with the splitter.
        self._right_pane = pane
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self._compact_form_layout(self.flash_panel)
        self._compact_form_layout(self.target_info_panel)
        # Target info should sit right under the separator.
        left_lay.setSpacing(2)
        t_form = self.target_info_panel._form.layout()
        if t_form is not None:
            t_form.setContentsMargins(10, 0, 10, 8)
        self.retranslate()
        self.flash_panel.availability_changed.connect(self.notify_state)

    @staticmethod
    def _compact_form_layout(panel) -> None:
        form = getattr(panel, "_form", None)
        if form is None:
            return
        lay = form.layout()
        if lay is None:
            return
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)
        for i in range(lay.count() - 1, -1, -1):
            item = lay.itemAt(i)
            if item is not None and item.spacerItem() is not None:
                lay.takeAt(i)
        form.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        host_lay = form.parentWidget().layout() if form.parentWidget() else None
        if host_lay is not None:
            host_lay.setAlignment(form, Qt.AlignmentFlag.AlignTop)

    def set_handlers(self, mapping: dict[str, Callable[[], Any]]) -> None:
        self._handlers.update(mapping)

    @property
    def is_open(self) -> bool:
        return self.probe_panel._connected

    def toolbar_actions(self) -> list[ToolActionSpec]:
        h = self._handlers
        return [
            ToolActionSpec("open", "act.open", "open", h.get("open", lambda: None)),
            ToolActionSpec(
                "program",
                "act.program",
                "program",
                h.get("program", lambda: None),
                separator_before=True,
            ),
            ToolActionSpec("erase", "act.erase", "erase", h.get("erase", lambda: None)),
            ToolActionSpec("verify", "act.verify", "verify", h.get("verify", lambda: None)),
            ToolActionSpec("reset", "act.reset", "reset", h.get("reset", lambda: None)),
            ToolActionSpec(
                "read",
                "act.read_chip",
                "read",
                h.get("read", lambda: None),
                separator_before=True,
            ),
            ToolActionSpec("hex", "act.hex", "hex", h.get("hex", lambda: None)),
            ToolActionSpec("run_script", "script.run_menu", "hex", self._run_script_menu),
        ]

    def _run_script_menu(self) -> None:
        from etools.ui.tools.script_menu import exec_script_menu

        exec_script_menu(self)

    def retranslate(self) -> None:
        self.left_box.setTitle(tr("probe.group"))
        for i, (_obj_name, icon, key) in enumerate(_TAB_SPEC):
            if i < self.main_tabs.count():
                self.main_tabs.setTabText(i, tr(key))
                set_tab_icon(self.main_tabs, i, icon)
        for panel in (
            self.probe_panel,
            self.log_panel,
            self.flash_panel,
            self.target_info_panel,
            self.hex_preview,
            self.device_manager,
            self.rtt_panel,
            self.swo_panel,
            self.variable_monitor,
            self.diag_panel,
            self.flash_tools,
            self.ext_flash_box,
        ):
            if hasattr(panel, "retranslate"):
                panel.retranslate()

    def _select_device(self, name):
        if self.probe_panel.target_combo.isEnabled():
            self.probe_panel.restore_target(name)
        else:
            self.device_manager.hint.setText(tr("project.disconnect"))

    def _install_missing(self):
        self.goto_tab("devices")
        name = self.probe_panel.build_target_info().target_override
        self.device_manager.pack_edit.setText(name)
        self.device_manager.install_pack_btn.click()

    def goto_tab(self, keyword: str) -> None:
        """Switch to a tab by id (``hex``, ``flash``, ``rtt``…), independent of UI language."""
        aliases = {
            "hex": "tabHex",
            "flash": "tabFlash",
            "tools": "tabTools",
            "ob": "tabTools",
            "option_bytes": "tabTools",
            "production": "tabTools",
            "image": "tabTools",
            "uart_boot": "tabTools",
            "devices": "tabDevices",
            "rtt": "tabRtt",
            "swv": "tabSwo",
            "swo": "tabSwo",
            "monitor": "tabMonitor",
            "diag": "tabDiag",
        }
        target = aliases.get(keyword.lower(), keyword)
        sub = {
            "ob": "option_bytes",
            "option_bytes": "option_bytes",
            "production": "production",
            "image": "image_tools",
            "uart_boot": "uart_boot",
        }.get(keyword.lower())
        if sub:
            self.flash_tools.goto(sub)
        for i in range(self.main_tabs.count()):
            if self.main_tabs.widget(i).objectName() == target:
                self.main_tabs.setCurrentIndex(i)
                return

    def session_getter(self) -> Callable[[], Any]:
        # Wired by MainWindow after driver creation.
        return getattr(self, "_sess", lambda: None)

    def set_session_getter(self, fn: Callable[[], Any]) -> None:
        self._sess = fn
        self.rtt_panel.set_session_getter(fn)
        self.swo_panel.set_session_getter(fn)
        self.variable_monitor.set_session_getter(fn)
        self.diag_panel.set_session_getter(fn)

    def shutdown(self) -> None:
        for panel in (
            self.rtt_panel,
            self.swo_panel,
            self.variable_monitor,
            self.diag_panel,
            self.device_manager,
        ):
            panel.shutdown()

    def set_connected(self, connected: bool) -> None:
        """Propagate target connection state to monitor-capable panels."""
        self.rtt_panel.set_connected(connected)
        self.swo_panel.set_connected(connected)
        self.variable_monitor.set_connected(connected)
        self.diag_panel.set_connected(connected)
        self.flash_tools.set_connected(connected)

    def bind_tools_host(self, host: Any) -> None:
        """Give the flash tool panels access to the flash service and runner."""
        self.flash_tools.bind(host)
        self.ext_flash_box.bind(host)
