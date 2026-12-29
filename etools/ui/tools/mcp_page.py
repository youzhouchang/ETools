"""MCP server page: switch the server on, copy the agent config, watch the calls."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from etools.core.mcp_config import CLIENT_FORMATS, client_snippet
from etools.core.mcp_server import ACCESS_CONTROL, ACCESS_DANGEROUS, CallRecord
from etools.core.mcp_settings import McpSettings
from etools.i18n import tr
from etools.ui.kit import toast
from etools.ui.persist import bind_state
from etools.ui.shell import ToolActionSpec
from etools.ui.tools.base import ToolPage

if TYPE_CHECKING:
    from etools.ui.mcp_service import McpService

#: Activity rows kept on screen.
_MAX_ROWS = 500


class McpPage(ToolPage):
    tool_id = "mcp"
    tool_title_key = "tool.mcp"

    def _build(self) -> None:
        self._service: McpService | None = None
        self._token_visible = False

        self.ctx_box = self.ctx_group(tr("mcp.title"))
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setFixedHeight(28)
        self.lbl_port = self.form_row(tr("mcp.port"), self.port)

        self.autostart = QCheckBox(tr("mcp.autostart"))
        self.allow_control = QCheckBox(tr("mcp.allow_control"))
        self.allow_dangerous = QCheckBox(tr("mcp.allow_dangerous"))
        self.require_token = QCheckBox(tr("mcp.require_token"))
        for box in (self.autostart, self.allow_control, self.allow_dangerous, self.require_token):
            self.ctx_checkbox(box)

        self.lbl_dirs = QLabel()
        self.lbl_dirs.setObjectName("hint")
        self.lbl_dirs.setWordWrap(True)
        self.dirs_edit = QPlainTextEdit()
        self.dirs_edit.setFixedHeight(64)
        self.dirs_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.dirs_add = QPushButton()
        self.dirs_add.setObjectName("ghost")
        self.dirs_add.setFixedHeight(28)
        for widget in (self.lbl_dirs, self.dirs_edit, self.dirs_add):
            self.ctx_checkbox(widget)

        self.toggle_btn = QPushButton()
        self.toggle_btn.setObjectName("accent")
        self.toggle_btn.setFixedHeight(32)
        self.ctx_action(self.toggle_btn)

        self.status = QLabel()
        self.status.setObjectName("statusWarn")
        self.status.setWordWrap(True)
        self._active_group_layout.insertWidget(self._active_group_layout.count() - 1, self.status)
        self.warn = QLabel()
        self.warn.setObjectName("hint")
        self.warn.setWordWrap(True)
        self._active_group_layout.insertWidget(self._active_group_layout.count() - 1, self.warn)
        self.local_hint = QLabel()
        self.local_hint.setObjectName("hint")
        self.local_hint.setWordWrap(True)
        self._active_group_layout.insertWidget(
            self._active_group_layout.count() - 1, self.local_hint
        )

        box = self.main_group("")
        self.main_box = box
        lay = box.layout()
        self.tabs = QTabWidget()
        lay.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_connect_tab(), "")
        self.tabs.addTab(self._build_tools_tab(), "")
        self.tabs.addTab(self._build_activity_tab(), "")

        self.toggle_btn.clicked.connect(self._on_toggle)
        self.port.valueChanged.connect(lambda _v: self._settings_changed(restart=True))
        self.autostart.toggled.connect(lambda _c: self._settings_changed())
        self.allow_control.toggled.connect(lambda _c: self._settings_changed())
        self.allow_dangerous.toggled.connect(lambda _c: self._settings_changed())
        self.dirs_edit.textChanged.connect(self._settings_changed)
        self.dirs_add.clicked.connect(self._add_folder)
        self.require_token.toggled.connect(lambda _c: self._settings_changed(restart=True))
        self.client_combo.currentIndexChanged.connect(lambda _i: self._refresh_snippet())
        self.show_btn.clicked.connect(self._toggle_token_visible)
        self.copy_token_btn.clicked.connect(self._copy_token)
        self.new_token_btn.clicked.connect(self._regenerate_token)
        self.copy_btn.clicked.connect(self._copy_snippet)
        self.clear_btn.clicked.connect(self._clear_activity)
        self.retranslate()
        bind_state("mcp", client=self.client_combo, tab=self.tabs)

    def ctx_checkbox(self, box: QWidget) -> None:
        """Widget that spans the whole left group (no label column)."""
        lay = getattr(self, "_active_group_layout", None)
        if lay is not None:
            lay.addWidget(box)

    # -- tab construction ---------------------------------------------------

    def _build_connect_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(8)

        row = QHBoxLayout()
        self.agent_combo = QComboBox()
        self.agent_combo.addItem("", None)
        self.add_agent = QPushButton()
        self.revoke_agent = QPushButton()
        row.addWidget(self.agent_combo, 1)
        row.addWidget(self.add_agent)
        row.addWidget(self.revoke_agent)
        lay.addLayout(row)
        self.agent_combo.currentIndexChanged.connect(self._agent_changed)
        self.add_agent.clicked.connect(self._add_agent)
        self.revoke_agent.clicked.connect(self._revoke_agent)
        self.connect_hint = QLabel()
        self.connect_hint.setObjectName("hint")
        self.connect_hint.setWordWrap(True)
        lay.addWidget(self.connect_hint)

        row = QHBoxLayout()
        self.lbl_url = QLabel()
        self.url_edit = QLineEdit()
        self.url_edit.setReadOnly(True)
        self.url_edit.setFixedHeight(28)
        row.addWidget(self.lbl_url)
        row.addWidget(self.url_edit, 1)
        lay.addLayout(row)

        row = QHBoxLayout()
        self.lbl_token = QLabel()
        self.token_edit = QLineEdit()
        self.token_edit.setReadOnly(True)
        self.token_edit.setFixedHeight(28)
        self.show_btn = QPushButton()
        self.copy_token_btn = QPushButton()
        self.new_token_btn = QPushButton()
        for btn in (self.show_btn, self.copy_token_btn, self.new_token_btn):
            btn.setObjectName("ghost")
            btn.setFixedHeight(28)
        row.addWidget(self.lbl_token)
        row.addWidget(self.token_edit, 1)
        row.addWidget(self.show_btn)
        row.addWidget(self.copy_token_btn)
        row.addWidget(self.new_token_btn)
        lay.addLayout(row)

        row = QHBoxLayout()
        self.lbl_client = QLabel()
        self.client_combo = QComboBox()
        self.client_combo.setFixedHeight(28)
        for key, label in CLIENT_FORMATS:
            self.client_combo.addItem(label, key)
        self.copy_btn = QPushButton()
        self.copy_btn.setObjectName("accent")
        self.copy_btn.setFixedHeight(28)
        row.addWidget(self.lbl_client)
        row.addWidget(self.client_combo, 1)
        row.addWidget(self.copy_btn)
        lay.addLayout(row)

        self.snippet = QPlainTextEdit()
        self.snippet.setReadOnly(True)
        self.snippet.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.snippet.setObjectName("monoView")
        lay.addWidget(self.snippet, 1)

        self.client_note = QLabel()
        self.client_note.setObjectName("hint")
        self.client_note.setWordWrap(True)
        lay.addWidget(self.client_note)
        return page

    def _build_tools_tab(self) -> QWidget:
        self.tools_table = QTableWidget(0, 3)
        self._style_table(self.tools_table)
        return self.tools_table

    def _build_activity_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        self.activity_table = QTableWidget(0, 6)
        self._style_table(self.activity_table)
        lay.addWidget(self.activity_table, 1)
        row = QHBoxLayout()
        self.activity_empty = QLabel()
        self.activity_empty.setObjectName("hint")
        self.clear_btn = QPushButton()
        self.clear_btn.setObjectName("ghost")
        self.clear_btn.setFixedHeight(28)
        row.addWidget(self.activity_empty, 1)
        row.addWidget(self.clear_btn)
        lay.addLayout(row)
        return page

    @staticmethod
    def _style_table(table: QTableWidget) -> None:
        table.horizontalHeader().setStretchLastSection(True)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setWordWrap(False)

    # -- wiring to the service ----------------------------------------------

    def bind_service(self, service: McpService) -> None:
        self._service = service
        service.state_changed.connect(self._refresh)
        service.activity.connect(self._on_activity)
        settings = service.settings
        for widget, value in (
            (self.port, settings.port),
            (self.autostart, settings.autostart),
            (self.allow_control, settings.allow_control),
            (self.allow_dangerous, settings.allow_dangerous),
            (self.require_token, settings.require_token),
        ):
            widget.blockSignals(True)
            if isinstance(widget, QSpinBox):
                widget.setValue(int(value))
            else:
                widget.setChecked(bool(value))
            widget.blockSignals(False)
        self.dirs_edit.blockSignals(True)
        self.dirs_edit.setPlainText("\n".join(settings.extra_dirs))
        self.dirs_edit.blockSignals(False)
        self._fill_tools()
        self._refresh()
        if settings.autostart:
            service.start()

    def _read_settings(self) -> McpSettings:
        return McpSettings(
            port=int(self.port.value()),
            autostart=self.autostart.isChecked(),
            allow_control=self.allow_control.isChecked(),
            allow_dangerous=self.allow_dangerous.isChecked(),
            extra_dirs=[
                line.strip() for line in self.dirs_edit.toPlainText().splitlines() if line.strip()
            ],
            require_token=self.require_token.isChecked(),
        )

    def _add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("mcp.extra_dirs"))
        if not folder:
            return
        current = self.dirs_edit.toPlainText().rstrip("\n")
        self.dirs_edit.setPlainText(f"{current}\n{folder}" if current else folder)

    def _settings_changed(self, restart: bool = False) -> None:
        service = self._service
        if service is None:
            return
        service.apply_settings(self._read_settings())
        if restart:
            service.restart_if_running()
        self._refresh()

    def _on_toggle(self) -> None:
        service = self._service
        if service is None:
            return
        service.apply_settings(self._read_settings())
        if service.running:
            service.stop()
        else:
            service.start()

    # -- refresh ------------------------------------------------------------

    def _refresh(self) -> None:
        service = self._service
        running = bool(service and service.running)
        self.toggle_btn.setText(tr("mcp.stop") if running else tr("mcp.start"))
        self.toggle_btn.setObjectName("danger" if running else "accent")
        style = self.toggle_btn.style()
        style.unpolish(self.toggle_btn)
        style.polish(self.toggle_btn)
        if service is not None and service.last_error and not running:
            text, kind = tr("mcp.status_err", err=service.last_error), "statusErr"
        elif running:
            text, kind = tr("mcp.status_on", url=service.url), "statusOk"
        else:
            text, kind = tr("mcp.status_off"), "statusWarn"
        self.status.setText(text)
        self.status.setObjectName(kind)
        style = self.status.style()
        style.unpolish(self.status)
        style.polish(self.status)
        control = self.allow_control.isChecked()
        dangerous = control and self.allow_dangerous.isChecked()
        self.allow_dangerous.setEnabled(control)
        if dangerous:
            warning = tr("mcp.dangerous_on_warn")
        elif control:
            warning = tr("mcp.control_on_warn")
        else:
            warning = ""
        self.warn.setText(warning)
        self.warn.setVisible(control)
        if service:
            for index in range(self.agent_combo.count() - 1, 0, -1):
                if self.agent_combo.itemData(index) not in service.sessions.agents:
                    self.agent_combo.removeItem(index)
        active = self._selected_agent() is not None
        self.add_agent.setEnabled(bool(service and service.settings.require_token))
        self.revoke_agent.setEnabled(active)
        self.new_token_btn.setEnabled(not active)
        self.url_edit.setText(service.url if service else "")
        self._refresh_token()
        self._refresh_snippet()
        self.notify_state()

    def _selected_agent(self):
        if self._service:
            return self._service.sessions.agents.get(self.agent_combo.currentData())
        return None

    def _agent_changed(self):
        self._token_visible = False
        self._refresh()
        self._fill_tools()

    def _add_agent(self):
        from etools.core.mcp_server import ToolError
        from etools.core.mcp_sessions import PROFILES
        from etools.ui.mcp_common import SERIAL_SOURCES

        service = self._service
        name, ok = QInputDialog.getText(self, tr("mcp.agent_add"), tr("mcp.agent_name"))
        if not ok:
            return
        profiles = list(PROFILES)
        choices = [tr("mcp.profile_" + key) for key in profiles]
        choice, ok = QInputDialog.getItem(
            self, tr("mcp.agent_add"), tr("mcp.agent_profile"), choices, 0, False
        )
        if not ok:
            return
        profile = profiles[choices.index(choice)]
        source = port = ""
        if profile == "serial":
            pages = service.context.window.activity.pages
            options = {
                f"{s} · {pages[s].mcp_status()['port']}": s
                for s in SERIAL_SOURCES
                if s in pages and pages[s].is_open
            }
            if not options:
                toast(tr("mcp.agent_no_port"))
                return
            selected, ok = QInputDialog.getItem(
                self, tr("mcp.agent_add"), tr("mcp.agent_port"), list(options), 0, False
            )
            if not ok:
                return
            source = options[selected]
            if source not in pages or not pages[source].is_open:
                toast(tr("mcp.agent_no_port"))
                return
            port = pages[source].mcp_status()["port"]
            if selected != f"{source} · {port}":
                toast(tr("mcp.agent_no_port"))
                return
        try:
            agent = service.sessions.issue(name.strip(), profile, source, port, service)
        except ToolError as exc:
            toast(str(exc))
            return
        label = f"{agent.name} · {choice}"
        if source:
            label += f" · {selected}"
        self.agent_combo.addItem(label, agent.name)
        self.agent_combo.setCurrentIndex(self.agent_combo.count() - 1)

    def _revoke_agent(self):
        agent = self._selected_agent()
        if agent:
            self._service.sessions.revoke(agent.name)
            self._refresh()

    def _token_text(self) -> str:
        agent = self._selected_agent()
        if agent:
            return agent.token
        return self._service.token if self._service else ""

    def _refresh_token(self) -> None:
        token = self._token_text()
        if not token:
            self.token_edit.setText(tr("mcp.token_none"))
            self.token_edit.setEchoMode(QLineEdit.EchoMode.Normal)
        else:
            self.token_edit.setText(token)
            self.token_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if self._token_visible else QLineEdit.EchoMode.Password
            )
        self.show_btn.setText(tr("mcp.token_hide") if self._token_visible else tr("mcp.token_show"))
        for btn in (self.show_btn, self.copy_token_btn):
            btn.setEnabled(bool(token))

    def _refresh_snippet(self) -> None:
        service = self._service
        if service is None:
            return
        kind = str(self.client_combo.currentData())
        token = self._token_text()
        self.snippet.setPlainText(
            client_snippet(kind, service.url, "***" if token and not self._token_visible else token)
        )
        notes = []
        if kind == "stdio":
            notes.append(tr("mcp.stdio_note"))
        if token:
            notes.append(tr("mcp.codex_note" if kind == "codex" else "mcp.copy_note"))
        self.client_note.setText(" ".join(notes))
        self.client_note.setVisible(bool(notes))

    def _fill_tools(self) -> None:
        service = self._service
        if service is None:
            return
        agent = self._selected_agent()
        tools = agent.protocol.registry.all() if agent else service.tools()
        self.tools_table.setRowCount(len(tools))
        for row, tool in enumerate(tools):
            access = {
                ACCESS_CONTROL: tr("mcp.access.control"),
                ACCESS_DANGEROUS: tr("mcp.access.dangerous"),
            }.get(tool.access, tr("mcp.access.read"))
            cells = (tool.name, access, tool.description)
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(tool.description)
                self.tools_table.setItem(row, col, item)
        self.tools_table.resizeColumnToContents(0)
        self.tools_table.resizeColumnToContents(1)

    # -- token / clipboard --------------------------------------------------

    def _toggle_token_visible(self) -> None:
        self._token_visible = not self._token_visible
        self._refresh_token()
        self._refresh_snippet()

    @staticmethod
    def _copy(text: str) -> None:
        QGuiApplication.clipboard().setText(text)
        toast(tr("mcp.copied"))

    def _copy_token(self) -> None:
        token = self._token_text()
        if token:
            self._copy(token)

    def _copy_snippet(self) -> None:
        service = self._service
        if service is not None:
            self._copy(
                client_snippet(
                    str(self.client_combo.currentData()), service.url, self._token_text()
                )
            )

    def _regenerate_token(self) -> None:
        service = self._service
        if service is None:
            return
        ret = QMessageBox.question(self, tr("mcp.token"), tr("mcp.token_new_confirm"))
        if ret == QMessageBox.StandardButton.Yes:
            service.regenerate_token()

    # -- activity -----------------------------------------------------------

    def _on_activity(self, record: CallRecord) -> None:
        table = self.activity_table
        table.insertRow(0)
        stamp = time.strftime("%H:%M:%S", time.localtime(record.time))
        result = tr("mcp.result.ok") if record.ok else tr("mcp.result.fail")
        for col, text in enumerate(
            (stamp, record.tool, result, str(record.ms), record.agent, record.arguments)
        ):
            item = QTableWidgetItem(text)
            if col == 2 and not record.ok:
                item.setForeground(Qt.GlobalColor.red)
            item.setToolTip(record.summary)
            table.setItem(0, col, item)
        while table.rowCount() > _MAX_ROWS:
            table.removeRow(table.rowCount() - 1)
        self.activity_empty.setText("")

    def _clear_activity(self) -> None:
        self.activity_table.setRowCount(0)
        self.activity_empty.setText(tr("mcp.activity_empty"))

    # -- shell hooks --------------------------------------------------------

    def toolbar_actions(self) -> list[ToolActionSpec]:
        return [
            ToolActionSpec("toggle", "mcp.start", "connect", self._on_toggle),
            ToolActionSpec("clear", "mcp.activity_clear", "clear", self._clear_activity),
        ]

    @property
    def is_open(self) -> bool:
        return bool(self._service and self._service.running)

    def link_status(self) -> tuple[str, str]:
        if self.is_open:
            return tr("mcp.status_on", url=self._service.url), "ok"
        return tr("mcp.status_off"), "warn"

    def retranslate(self) -> None:
        self.ctx_box.setTitle(tr("mcp.title"))
        self.main_box.setTitle(tr("tool.mcp"))
        self.lbl_port.setText(tr("mcp.port"))
        self.autostart.setText(tr("mcp.autostart"))
        self.allow_control.setText(tr("mcp.allow_control"))
        self.allow_control.setToolTip(tr("mcp.allow_control_tip"))
        self.allow_dangerous.setText(tr("mcp.allow_dangerous"))
        self.allow_dangerous.setToolTip(tr("mcp.allow_dangerous_tip"))
        self.lbl_dirs.setText(tr("mcp.extra_dirs_hint"))
        self.dirs_add.setText(tr("mcp.extra_dirs_add"))
        self.require_token.setText(tr("mcp.require_token"))
        self.require_token.setToolTip(tr("mcp.require_token_tip"))
        self.local_hint.setText(tr("mcp.local_only"))
        for index, key in enumerate(("mcp.tab.connect", "mcp.tab.tools", "mcp.tab.activity")):
            self.tabs.setTabText(index, tr(key))
        self.agent_combo.setItemText(0, tr("mcp.agent_main"))
        self.add_agent.setText(tr("mcp.agent_add"))
        self.revoke_agent.setText(tr("mcp.agent_revoke"))
        self.connect_hint.setText(tr("mcp.connect_hint"))
        self.lbl_url.setText(tr("mcp.url"))
        self.lbl_token.setText(tr("mcp.token"))
        self.copy_token_btn.setText(tr("mcp.token_copy"))
        self.new_token_btn.setText(tr("mcp.token_new"))
        self.lbl_client.setText(tr("mcp.client"))
        self.copy_btn.setText(tr("mcp.copy"))
        self.clear_btn.setText(tr("mcp.activity_clear"))
        if not self.activity_table.rowCount():
            self.activity_empty.setText(tr("mcp.activity_empty"))
        self.tools_table.setHorizontalHeaderLabels(
            [tr("mcp.col.name"), tr("mcp.col.access"), tr("mcp.col.desc")]
        )
        self.activity_table.setHorizontalHeaderLabels(
            [
                tr("mcp.col.time"),
                tr("mcp.col.tool"),
                tr("mcp.col.result"),
                tr("mcp.col.ms"),
                "Agent",
                tr("mcp.col.args"),
            ]
        )
        self._fill_tools()
        self._refresh()

    def shutdown(self) -> None:
        if self._service is not None:
            self._service.shutdown()
