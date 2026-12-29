"""Network debug assistant page (socket TCP/UDP)."""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from etools.core.net_addr import local_ipv4, suggest_remote_ipv4
from etools.core.net_link import NetLink
from etools.i18n import tr
from etools.ui.runtime import OpRunner
from etools.ui.shell import ToolActionSpec
from etools.ui.tool_prefs import load_tool_prefs, save_tool_prefs
from etools.ui.tools.base import LinkToolPage
from etools.ui.tools.link_controller import LinkState
from etools.ui.widgets.ip_edit import IPv4Edit
from etools.ui.widgets.send_edit import SendEdit
from etools.ui.widgets.traffic_view import ENCODINGS, TrafficView

# 0 = TCP Client, 1 = TCP Server, 2 = UDP
_PROTO_KEYS = ("net.proto.client", "net.proto.server", "net.proto.udp")
_PROTO_CLIENT = 0
_PROTO_SERVER = 1
_PROTO_UDP = 2

_PRESET_COUNT = 6
_HISTORY_MAX = 30


def _local_ipv4() -> str:
    return local_ipv4()


class _RxRelay(QObject):
    received = Signal(bytes, str)
    failed = Signal(str)
    peer = Signal(str, str)  # kind, peer


class EthernetPage(LinkToolPage):
    tool_id = "ethernet"
    tool_title_key = "tool.ethernet"

    def _build(self) -> None:
        self._link = NetLink()
        self._runner = OpRunner(self)
        self._connect_cancel = threading.Event()
        self._relay = _RxRelay(self)
        self._relay.received.connect(self._on_rx)
        self._relay.failed.connect(self._on_error)
        self._relay.peer.connect(self._on_peer)
        self._link.set_handlers(
            on_rx=self._relay.received.emit,
            on_error=self._relay.failed.emit,
            on_peer=self._relay.peer.emit,
        )
        self._opened = False
        self._peer_connected = False
        self._history: list[str] = []
        self._history_idx = -1

        self.ctx_conn = self.ctx_group(tr("net.title"))

        self.proto = QComboBox()
        self.proto.addItems([tr(k) for k in _PROTO_KEYS])
        self.proto.setFixedHeight(28)
        self.lbl_proto = self.form_row(tr("net.proto"), self.proto)

        self.host = IPv4Edit(suggest_remote_ipv4())
        self.lbl_host = self.form_row(tr("net.remote_host"), self.host)

        self.port = QLineEdit("8080")
        self.port.setFixedHeight(28)
        self.lbl_port = self.form_row(tr("net.remote_port"), self.port)

        self.local_port = QLineEdit("8080")
        self.local_port.setFixedHeight(28)
        self.lbl_local_port = self.form_row(tr("net.local_port"), self.local_port)

        self.peer_combo = QComboBox()
        self.peer_combo.setFixedHeight(28)
        self.peer_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.lbl_peer = self.form_row(tr("net.peer"), self.peer_combo)
        self.expand_field(self.peer_combo)

        self.conn_btn = QPushButton()
        self.conn_btn.setObjectName("accent")
        self.conn_btn.setFixedHeight(32)
        self.ctx_action(self.conn_btn)

        sess_box = self.main_group(tr("net.session"))
        self.sess_box = sess_box
        sess_lay = sess_box.layout()
        self.traffic = TrafficView()
        self.view = self.traffic.view
        sess_lay.addWidget(self.traffic, 1)
        from etools.ui.widgets.section_tabs import SectionTabs
        from etools.ui.widgets.studio_plot import StudioPlotPanel

        self.studio = StudioPlotPanel()

        send_row = QHBoxLayout()
        send_row.setSpacing(8)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(tr("net.mode.ascii"), "ascii")
        self.mode_combo.addItem(tr("net.mode.hex"), "hex")
        self.mode_combo.setFixedHeight(28)
        self.lbl_mode = QLabel(tr("serial.send_mode"))
        self.rx_mode = QComboBox()
        self.rx_mode.addItem(tr("net.mode.ascii"), "ascii")
        self.rx_mode.addItem(tr("net.mode.hex"), "hex")
        self.rx_mode.setFixedHeight(28)
        self.lbl_rx_mode = QLabel(tr("serial.receive_mode"))
        self.ending = QComboBox()
        self.ending.addItem(tr("serial.ending.crlf"), "crlf")
        self.ending.addItem(tr("serial.ending.lf"), "lf")
        self.ending.addItem(tr("serial.ending.cr"), "cr")
        self.ending.addItem(tr("serial.ending.none"), "none")
        self.ending.setFixedHeight(28)
        self.lbl_ending = QLabel(tr("net.ending"))
        self.encoding = QComboBox()
        for value, label in ENCODINGS:
            self.encoding.addItem(label, value)
        self.encoding.setFixedHeight(28)
        self.lbl_encoding = QLabel(tr("mon.encoding"))
        self.send_edit = SendEdit()
        self.send_edit.setPlaceholderText(tr("net.send_ph"))
        self.send_btn = QPushButton()
        self.send_btn.setObjectName("ghost")
        self.send_btn.setEnabled(False)
        self.history_btn = QPushButton(tr("serial.history"))
        self.history_btn.setObjectName("ghost")
        self.history_btn.setFixedHeight(28)
        self.history_btn.setFixedWidth(80)
        for field in (self.mode_combo, self.ending, self.rx_mode, self.encoding):
            self.align_combo(field)
        self.send_btn.setFixedHeight(30)
        send_row.setSpacing(6)
        send_row.addWidget(self.send_edit, 1)
        send_row.addWidget(self.send_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.send_more_toggle = QCheckBox(tr("serial.send_options"))
        self.send_more_toggle.setChecked(False)
        self.send_more = QWidget()
        self.send_more.setVisible(False)
        self.send_more_toggle.toggled.connect(self.send_more.setVisible)
        more_row = QHBoxLayout(self.send_more)
        more_row.setContentsMargins(0, 0, 0, 0)
        more_row.setSpacing(8)
        more_row.addWidget(self.lbl_mode)
        more_row.addWidget(self.mode_combo)
        more_row.addWidget(self.lbl_ending)
        more_row.addWidget(self.ending)
        more_row.addWidget(self.lbl_rx_mode)
        more_row.addWidget(self.rx_mode)
        more_row.addWidget(self.lbl_encoding)
        more_row.addWidget(self.encoding)
        more_row.addWidget(self.history_btn)
        more_row.addStretch(1)

        self.preset_content = QWidget()
        preset_lay = QVBoxLayout(self.preset_content)
        preset_lay.setContentsMargins(0, 4, 0, 0)
        preset_lay.setSpacing(4)
        self._preset_edits: list[QLineEdit] = []
        self._preset_btns: list[QPushButton] = []
        for i in range(_PRESET_COUNT):
            row = QHBoxLayout()
            row.setSpacing(6)
            edit = QLineEdit()
            edit.setFixedHeight(28)
            edit.setPlaceholderText(tr("serial.presets_ph", n=i + 1))
            btn = QPushButton(tr("net.send"))
            btn.setObjectName("ghost")
            btn.setFixedHeight(28)
            btn.setFixedWidth(56)
            btn.setEnabled(False)
            row.addWidget(edit, 1)
            row.addWidget(btn)
            preset_lay.addLayout(row)
            self._preset_edits.append(edit)
            self._preset_btns.append(btn)
            btn.clicked.connect(lambda _c=False, idx=i: self._on_preset_send(idx))
            edit.editingFinished.connect(self.persist_prefs)
        self.section_tabs = SectionTabs()
        self.section_tabs.add_page(tr("serial.plot"), self.studio, tr("serial.plot_tip"))
        self.section_tabs.add_page(
            tr("serial.presets"), self.preset_content, tr("serial.presets_toggle_tip")
        )
        sess_lay.addWidget(self.section_tabs)
        sess_lay.addLayout(send_row)
        sess_lay.addWidget(self.send_more_toggle)
        sess_lay.addWidget(self.send_more)
        self.install_send_preview(sess_lay)

        self.conn_btn.clicked.connect(self._on_toggle)
        self.send_btn.clicked.connect(self._on_send)
        self.send_edit.submitted.connect(self._on_send)
        self.history_btn.clicked.connect(self._show_history)
        self.send_edit.installEventFilter(self)
        self.proto.currentIndexChanged.connect(self._on_proto_changed)
        self.retranslate()
        self._load_prefs()
        self.traffic.remember(self.tool_id)
        self.autosave_prefs()
        self._on_proto_changed()
        self.proto.currentIndexChanged.connect(lambda _i: self.persist_prefs())
        self.port.editingFinished.connect(self.persist_prefs)
        self.local_port.editingFinished.connect(self.persist_prefs)
        self.host.editingFinished.connect(self.persist_prefs)
        self.ending.currentIndexChanged.connect(lambda _i: self.persist_prefs())
        self.mode_combo.currentIndexChanged.connect(lambda _i: self.persist_prefs())
        self.encoding.currentIndexChanged.connect(self._on_encoding_changed)
        self.rx_mode.currentIndexChanged.connect(self._on_rx_mode_changed)
        self.rx_mode.currentIndexChanged.connect(lambda _i: self.persist_prefs())

    def _on_proto_changed(self) -> None:
        mode = self.proto.currentIndex()
        is_server = mode == _PROTO_SERVER
        is_udp = mode == _PROTO_UDP
        # Save the host that belonged to the *previous* mode, then restore the new one.
        prev = getattr(self, "_last_mode", self._mode_key())
        prev_host = self.host.text().strip()
        if prev_host:
            by_mode = self._host_by_mode()
            by_mode[prev] = prev_host
            save_tool_prefs(self.tool_id, {"host_by_mode": by_mode})
        self._last_mode = self._mode_key()
        self.lbl_host.setText(tr("net.host") if is_server else tr("net.remote_host"))
        self.lbl_port.setText(tr("net.port") if is_server else tr("net.remote_port"))
        self.local_port.setVisible(is_udp)
        self.lbl_local_port.setVisible(is_udp)
        self.peer_combo.setVisible(is_server)
        self.lbl_peer.setVisible(is_server)
        self._restore_host_for_mode()
        if is_server:
            self.conn_btn.setText(tr("net.listen"))
        elif is_udp:
            self.lbl_host.setText(tr("net.remote_host"))
            self.lbl_port.setText(tr("net.remote_port"))
            self.conn_btn.setText(tr("net.connect"))
        else:
            self.conn_btn.setText(tr("net.connect"))
        if not self._opened:
            self.conn_btn.setText(tr("net.listen") if is_server else tr("net.connect"))
        self._refresh_peers()

    def retranslate(self) -> None:
        self.ctx_conn.setTitle(tr("net.title"))
        self.lbl_proto.setText(tr("net.proto"))
        for index, key in enumerate(_PROTO_KEYS):
            self.proto.setItemText(index, tr(key))
        mode = self.proto.currentIndex()
        self.lbl_host.setText(tr("net.host") if mode == _PROTO_SERVER else tr("net.remote_host"))
        self.lbl_port.setText(tr("net.port") if mode == _PROTO_SERVER else tr("net.remote_port"))
        self.lbl_local_port.setText(tr("net.local_port"))
        self.lbl_peer.setText(tr("net.peer"))
        self.history_btn.setText(tr("serial.history"))
        self.send_more_toggle.setText(tr("serial.send_options"))
        for i, edit in enumerate(self._preset_edits):
            edit.setPlaceholderText(tr("serial.presets_ph", n=i + 1))
        for btn in self._preset_btns:
            btn.setText(tr("net.send"))
        if self._opened:
            self.conn_btn.setText(tr("net.disconnect"))
        else:
            self.conn_btn.setText(tr("net.listen") if mode == _PROTO_SERVER else tr("net.connect"))
        self.sess_box.setTitle(tr("net.session"))
        self.section_tabs.set_title(0, tr("serial.plot"), tr("serial.plot_tip"))
        self.section_tabs.set_title(1, tr("serial.presets"), tr("serial.presets_toggle_tip"))
        self.traffic.retranslate()
        self.studio.retranslate()
        self.traffic.set_placeholder(tr("net.placeholder"))
        self.send_edit.setPlaceholderText(tr("net.send_ph"))
        self.send_btn.setText(tr("net.send"))
        self.lbl_mode.setText(tr("serial.send_mode"))
        self.lbl_rx_mode.setText(tr("serial.receive_mode"))
        self.mode_combo.setItemText(0, tr("net.mode.ascii"))
        self.mode_combo.setItemText(1, tr("net.mode.hex"))
        self.lbl_ending.setText(tr("net.ending"))
        self.ending.setItemText(0, tr("serial.ending.crlf"))
        self.ending.setItemText(1, tr("serial.ending.lf"))
        self.ending.setItemText(2, tr("serial.ending.cr"))
        self.ending.setItemText(3, tr("serial.ending.none"))
        self.lbl_encoding.setText(tr("mon.encoding"))

    def toolbar_actions(self) -> list[ToolActionSpec]:
        return [
            ToolActionSpec("toggle", "net.connect", "connect", self.toggle_connection),
            ToolActionSpec("send", "net.send", "program", self.send),
            ToolActionSpec("run_script", "script.run_menu", "hex", self._run_script_menu),
            ToolActionSpec("diag", "diag.title", "compare", self._open_diag),
            ToolActionSpec("modbus", "modbus.title", "hex", self._open_modbus),
            ToolActionSpec("clear", "mon.clear", "clear", self.clear_view, separator_before=True),
        ]

    def _open_diag(self) -> None:
        from etools.ui.widgets.net_diag_dialog import NetDiagDialog

        NetDiagDialog(self, host=self.host.text().strip() or "127.0.0.1").exec()

    def _open_modbus(self) -> None:
        from etools.core import modbus
        from etools.ui.widgets.modbus_dialog import ModbusDialog

        def send(frame: bytes) -> None:
            if not self._opened:
                self.traffic.append_status(tr("net.closed"))
                return
            try:
                self._link.send(frame, peer=self._selected_peer())
            except Exception as exc:  # noqa: BLE001
                self.traffic.append_status(tr("net.err", err=str(exc)))
                return
            self.traffic.append_tx(frame, peer=self._tx_peer())

        ModbusDialog(send, self, mode=modbus.MODE_TCP).exec()

    def _run_script_menu(self) -> None:
        from etools.ui.tools.script_menu import exec_script_menu

        exec_script_menu(self)

    @property
    def is_open(self) -> bool:
        return self._opened

    def link_status(self) -> tuple[str, str]:
        if not self._opened:
            return tr("status.link_idle"), "warn"
        host = self.host.text().strip() or "0.0.0.0"
        port = self.port.text().strip() or "?"
        return tr("status.link_net", host=host, port=port), "ok"

    def toggle_connection(self) -> None:
        self._on_toggle()

    def send(self) -> None:
        self._on_send()

    def clear_view(self) -> None:
        self.traffic.clear()

    # -- Lua bridge helpers --------------------------------------------

    def lua_opened(self) -> bool:
        return bool(self._opened)

    def lua_send_text(self, text: str) -> bool:
        if not self._opened:
            return False
        try:
            data = self.link.encode_payload(
                text,
                mode="hex" if self.mode_combo.currentData() == "hex" else "ascii",
                encoding=self._encoding_name(),
                ending=str(self.ending.currentData() or "crlf"),
            )
        except ValueError:
            self.traffic.append_status(tr("net.err", err="bad hex"))
            return False
        try:
            self._link.send(data, peer=self._selected_peer())
        except Exception as exc:  # noqa: BLE001
            self.traffic.append_status(tr("net.err", err=str(exc)))
            return False
        self.traffic.append_tx(data, peer=self._tx_peer())
        return True

    def _reveal_plot(self) -> None:
        """Open the plot the first time a script draws. Later frames stay put."""
        tabs = getattr(self, "section_tabs", None)
        if tabs is not None and tabs._buttons and tabs._buttons[0].isChecked():
            return
        if tabs is not None:
            tabs.show_page(0)
        parent = self.parent()
        while parent is not None:
            show = getattr(parent, "set_current_tool", None)
            if callable(show):
                show(self.tool_id)
                break
            parent = parent.parent()

    def lua_plot(self, kind: str, payload) -> int:
        if not hasattr(self, "studio"):
            return 0
        self._reveal_plot()
        frames = self.studio.accept_script(kind, payload)
        if frames:
            from etools.core.frame_hub import frame_hub

            frame_hub.publish_frames("ethernet", frames)
        return len(frames)

    def lua_take_rx(self, max_bytes: int = 4096) -> bytes:
        buf = getattr(self, "_lua_rx", None)
        if buf is None:
            self._lua_rx = bytearray()
            buf = self._lua_rx
        n = max(0, int(max_bytes))
        data = bytes(buf[:n])
        del buf[:n]
        return data

    def _mode_key(self) -> str:
        return {0: "client", 1: "server", 2: "udp"}.get(self.proto.currentIndex(), "client")

    def _host_by_mode(self) -> dict[str, str]:
        raw = load_tool_prefs(self.tool_id).get("host_by_mode")
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items() if v}
        return {}

    def _restore_host_for_mode(self) -> None:
        """Fill host from this mode's last value, else subnet guess / 0.0.0.0."""
        mode = self._mode_key()
        saved = self._host_by_mode().get(mode) or load_tool_prefs(self.tool_id).get("host")
        if mode == "server":
            self.host.setText(str(saved or "0.0.0.0"))
            return
        self.host.setText(str(saved or suggest_remote_ipv4()))

    def _load_prefs(self) -> None:
        prefs = load_tool_prefs(self.tool_id)
        if prefs.get("proto_index") is not None:
            idx = int(prefs["proto_index"])
            if 0 <= idx < self.proto.count():
                self.proto.blockSignals(True)
                self.proto.setCurrentIndex(idx)
                self.proto.blockSignals(False)
        self._last_mode = self._mode_key()
        self._restore_host_for_mode()
        if prefs.get("port"):
            self.port.setText(str(prefs["port"]))
        if prefs.get("local_port"):
            self.local_port.setText(str(prefs["local_port"]))
        if prefs.get("ending"):
            idx = self.ending.findData(str(prefs["ending"]))
            if idx >= 0:
                self.ending.setCurrentIndex(idx)
        if prefs.get("send_mode"):
            idx = self.mode_combo.findData(str(prefs["send_mode"]))
            if idx >= 0:
                self.mode_combo.setCurrentIndex(idx)
        if prefs.get("receive_mode"):
            idx = self.rx_mode.findData(str(prefs["receive_mode"]))
            if idx >= 0:
                self.rx_mode.setCurrentIndex(idx)
        if prefs.get("encoding"):
            idx = self.encoding.findData(str(prefs["encoding"]))
            if idx >= 0:
                self.encoding.setCurrentIndex(idx)
        self.traffic.set_encoding(self._encoding_name())
        presets = prefs.get("presets")
        if isinstance(presets, list):
            for i, edit in enumerate(self._preset_edits):
                if i < len(presets) and isinstance(presets[i], str):
                    edit.setText(presets[i])

    def persist_prefs(self) -> None:
        host = self.host.text().strip()
        by_mode = self._host_by_mode()
        if host:
            by_mode[self._mode_key()] = host
        save_tool_prefs(
            self.tool_id,
            {
                "proto_index": self.proto.currentIndex(),
                "host": host,
                "host_by_mode": by_mode,
                "port": self.port.text().strip(),
                "local_port": self.local_port.text().strip(),
                "ending": self.ending.currentData(),
                "send_mode": self.mode_combo.currentData(),
                "receive_mode": self.rx_mode.currentData(),
                "encoding": self._encoding_name(),
                "presets": [e.text() for e in self._preset_edits],
            },
        )

    def _repaint_btn(self) -> None:
        self.conn_btn.setObjectName("danger" if self._opened else "accent")
        st = self.conn_btn.style()
        st.unpolish(self.conn_btn)
        st.polish(self.conn_btn)

    def _on_toggle(self) -> None:
        if self._runner.busy:
            self._connect_cancel.set()
            self.conn_btn.setEnabled(False)
            return
        if self._opened:
            self._link.close()
            self._opened = False
            self._peer_connected = False
            self._set_params_locked(False)
            self._set_send_enabled(False)
            self._refresh_peers()
            self._on_proto_changed()
            self._repaint_btn()
            self.traffic.append_status(tr("net.closed"))
            return
        host = self.host.text().strip() or "0.0.0.0"
        try:
            port = int(self.port.text().strip() or "0")
        except ValueError:
            self.traffic.append_status(tr("net.err", err="bad port"))
            return
        mode = self.proto.currentIndex()
        if not 0 <= port <= 65535 or (mode == _PROTO_CLIENT and port == 0):
            self.port.setToolTip(tr("connection.bad_port"))
            self.port.setFocus()
            self.traffic.append_status(tr("connection.bad_port"))
            return
        link = self._link
        if mode == _PROTO_CLIENT:
            opened = tr("net.opened", host=host, port=port)

            def work():
                link.connect_tcp_client(host, port)

        elif mode == _PROTO_SERVER:
            opened = tr("net.listening", host=host, port=port)

            def work():
                link.listen_tcp_server(host, port)

        else:
            try:
                local_port = int(self.local_port.text().strip() or "0") or port
            except ValueError:
                self.traffic.append_status(tr("net.err", err="bad local port"))
                return
            opened = tr("net.opened", host=f"{host}:{port}", port=local_port)

            def work():
                link.open_udp(host, port, local_port=local_port)

        self._connect_cancel = threading.Event()
        self.link.transition(LinkState.OPENING)
        self.conn_btn.setText(tr("connection.cancel"))
        self._set_params_locked(True)

        def done(_result=None):
            if self._connect_cancel.is_set() or self.link.state == LinkState.FAILED:
                if self._connect_cancel.is_set():
                    self._opened = False
                self._link.close()
                self._connect_finished()
                return
            self._opened = True
            self._peer_connected = mode != _PROTO_SERVER
            self._set_send_enabled(self._peer_connected)
            self._connect_finished()
            self._refresh_peers()
            self.traffic.append_status(opened)
            self.persist_prefs()

        def fail(message):
            if self._connect_cancel.is_set():
                self._opened = False
            else:
                self.link.transition(LinkState.FAILED, message)
            self._connect_finished()
            self.traffic.append_status(tr("net.err", err=message))

        self._runner.start(work, done, fail)

    def _connect_finished(self) -> None:
        self.conn_btn.setEnabled(True)
        self._set_params_locked(self._opened)
        self.conn_btn.setText(tr("net.disconnect") if self._opened else tr("net.connect"))
        self._repaint_btn()
        self._refresh_peers()

    def _set_params_locked(self, locked: bool) -> None:
        """Connection fields cannot change while a link is being opened or is open."""
        for field in (self.proto, self.host, self.port, self.local_port):
            field.setEnabled(not locked)

    def _set_send_enabled(self, enabled: bool) -> None:
        self.send_btn.setEnabled(enabled)
        for btn in self._preset_btns:
            btn.setEnabled(enabled)

    def _tx_peer(self) -> str:
        if self.proto.currentIndex() == _PROTO_SERVER:
            return self._selected_peer() or tr("net.peer_all")
        return f"{self.host.text().strip()}:{self.port.text().strip()}"

    def _selected_peer(self) -> str | None:
        data = self.peer_combo.currentData()
        if data in (None, "", "*"):
            return None
        return str(data)

    def _refresh_peers(self) -> None:
        peers = self._link.peers() if self._opened else []
        current = self.peer_combo.currentData()
        self.peer_combo.blockSignals(True)
        self.peer_combo.clear()
        if self.proto.currentIndex() == _PROTO_SERVER:
            self.peer_combo.addItem(tr("net.peer_all"), "*")
            for p in peers:
                self.peer_combo.addItem(p, p)
        else:
            self.peer_combo.addItem(tr("net.peer_auto"), "")
        if current is not None:
            idx = self.peer_combo.findData(current)
            if idx >= 0:
                self.peer_combo.setCurrentIndex(idx)
        self.peer_combo.blockSignals(False)

    def _on_send(self) -> None:
        if not self._opened or not self._peer_connected:
            return
        text = self.send_edit.text()
        if not text:
            return
        try:
            data = self.link.encode_payload(
                text,
                mode="hex" if self.mode_combo.currentData() == "hex" else "ascii",
                encoding=self._encoding_name(),
                ending=str(self.ending.currentData() or "crlf"),
            )
        except ValueError:
            self.traffic.append_status(tr("net.err", err="bad hex"))
            return
        try:
            self._link.send(data, peer=self._selected_peer())
        except Exception as exc:  # noqa: BLE001
            self.traffic.append_status(tr("net.err", err=str(exc)))
            return
        self.traffic.append_tx(data, peer=self._tx_peer())
        if text not in self._history:
            self._history.append(text)
            del self._history[:-_HISTORY_MAX]
        self._history_idx = -1
        self.send_edit.clear()

    def _on_preset_send(self, index: int) -> None:
        if not (0 <= index < len(self._preset_edits)):
            return
        text = self._preset_edits[index].text().strip()
        if not text:
            return
        try:
            data = self.link.encode_payload(
                text,
                mode="hex" if self.mode_combo.currentData() == "hex" else "ascii",
                encoding=self._encoding_name(),
                ending=str(self.ending.currentData() or "crlf"),
            )
        except ValueError:
            self.traffic.append_status(tr("net.err", err="bad hex"))
            return
        try:
            self._link.send(data, peer=self._selected_peer())
        except Exception as exc:  # noqa: BLE001
            self.traffic.append_status(tr("net.err", err=str(exc)))
            return
        self.traffic.append_tx(data, peer=self._tx_peer())

    def eventFilter(self, obj, event):  # noqa: N802
        from PySide6.QtCore import QEvent, Qt

        if obj is self.send_edit and event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                self._browse_history(event.key() == Qt.Key.Key_Up)
                return True
        return super().eventFilter(obj, event)

    def _browse_history(self, up: bool) -> None:
        if not self._history:
            return
        if up:
            self._history_idx = min(self._history_idx + 1, len(self._history) - 1)
        else:
            self._history_idx = max(self._history_idx - 1, -1)
        if self._history_idx < 0:
            self.send_edit.clear()
        else:
            self.send_edit.setText(self._history[-(self._history_idx + 1)])

    def _show_history(self) -> None:
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        if not self._history:
            menu.addAction("—")
        else:
            for item in reversed(self._history[-_HISTORY_MAX:]):
                menu.addAction(item, lambda t=item: self.send_edit.setText(t))
        menu.exec(self.history_btn.mapToGlobal(self.history_btn.rect().bottomLeft()))

    def _on_rx(self, data: bytes, peer: str) -> None:
        if not hasattr(self, "_lua_rx"):
            self._lua_rx = bytearray()
        self._lua_rx.extend(data)
        if len(self._lua_rx) > 65536:
            del self._lua_rx[:-65536]
        self.traffic.append_rx(data, peer=peer)
        if hasattr(self, "studio"):
            frames = self.studio.feed(data)
            from etools.core.frame_hub import frame_hub

            frame_hub.configure(
                "ethernet",
                self.studio.parse_mode_name(),
                self.studio.names.text(),
                self.studio.hex_template_text(),
            )
            if frames:
                frame_hub.publish_frames("ethernet", frames)

    def _on_rx_mode_changed(self, _index: int = 0) -> None:
        self.traffic.set_display_mode(str(self.rx_mode.currentData() or "ascii"))

    def _encoding_name(self) -> str:
        return str(self.encoding.currentData() or "utf-8")

    def _on_encoding_changed(self) -> None:
        self.traffic.set_encoding(self._encoding_name())
        self.persist_prefs()

    def _on_peer(self, kind: str, peer: str) -> None:
        if kind == "on":
            self._peer_connected = True
            self._set_send_enabled(True)
            self._refresh_peers()
            if self.proto.currentIndex() == _PROTO_SERVER and self.peer_combo.currentData() in (
                None,
                "",
                "*",
            ):
                idx = self.peer_combo.findData(peer)
                if idx >= 0:
                    self.peer_combo.setCurrentIndex(idx)
            self.traffic.append_status(tr("net.peer_on", peer=peer))
        else:
            self._refresh_peers()
            if self.proto.currentIndex() == _PROTO_SERVER:
                self._peer_connected = bool(self._link.peers())
                self._set_send_enabled(self._peer_connected)
            else:
                self._peer_connected = False
                self._set_send_enabled(False)
            self.traffic.append_status(tr("net.peer_off", peer=peer))

    def _on_error(self, message: str) -> None:
        self.traffic.append_status(tr("net.err", err=message))
        self.link.transition(LinkState.FAILED, message)
        self._peer_connected = False
        self._set_params_locked(False)
        self._set_send_enabled(False)
        self._refresh_peers()
        self._on_proto_changed()
        self._repaint_btn()

    def shutdown(self) -> None:
        self.persist_prefs()
        self._connect_cancel.set()
        self._runner.shutdown()
        self.traffic.shutdown()
        self._link.close()

    # -- MCP / agent control (call on the GUI thread) ------------------

    def mcp_status(self) -> dict:
        """State snapshot for agents. Reads widgets, so GUI thread only."""
        rx, tx, rxp, txp = self.traffic.stats()
        peers: list[str] = []
        if self._opened:
            try:
                peers = [str(p) for p in self._link.peers()]
            except Exception:  # noqa: BLE001
                peers = []
        return {
            "open": bool(self._opened),
            "connecting": bool(self._runner.busy),
            "mode": self._mode_key(),
            "host": self.host.text().strip(),
            "port": self.port.text().strip(),
            "local_port": self.local_port.text().strip(),
            "peers": peers,
            "rx_bytes": rx,
            "tx_bytes": tx,
            "rx_chunks": rxp,
            "tx_chunks": txp,
        }

    def mcp_open(self, mode: str, host: str, port: int, local_port: int = 0) -> str:
        """Fill the widgets and start the connection. Returns an error or ``""``."""
        if self._opened:
            return "network link is already open; close it first"
        if self._runner.busy:
            return "network link is still connecting"
        index = {"client": _PROTO_CLIENT, "server": _PROTO_SERVER, "udp": _PROTO_UDP}[mode]
        self.proto.setCurrentIndex(index)
        self.host.setText(host)
        self.port.setText(str(int(port)))
        if index == _PROTO_UDP:
            self.local_port.setText(str(int(local_port or port)))
        self._on_toggle()
        return ""

    def mcp_close(self) -> bool:
        """Close the link (or cancel a pending connect). False if nothing was open."""
        if not self._opened and not self._runner.busy:
            return False
        self._on_toggle()
        return True

    def mcp_send(self, data: bytes, peer: str | None = None) -> str:
        """Send raw bytes. Returns an error message or ``""``."""
        if not self._opened:
            return "network link is not open"
        try:
            self._link.send(data, peer=peer or self._selected_peer())
        except Exception as exc:  # noqa: BLE001
            self.traffic.append_status(tr("net.err", err=str(exc)))
            return str(exc)
        self.traffic.append_tx(data, peer=peer or self._tx_peer())
        return ""
