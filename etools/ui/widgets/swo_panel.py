"""SWV (Serial Wire Viewer) — multi ITM port tabs."""

from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from etools.core.probe_io import PROBE_LOCK
from etools.i18n import tr as _tr
from etools.logger import get_logger
from etools.ui.widgets.text_style import TextStyler

log = get_logger("ui.swv")

MAX_VIEW_LINES = 5000


# Common ITM ports people use; user can type any 0–31
DEFAULT_PORTS = [0]


class _Bridge(QObject):
    text_received = Signal(int, str)  # port, text
    raw_received = Signal(int, bytes)
    status = Signal(str)


class _MultiPortSink:
    """Decode TraceITMEvent for selected ports only."""

    def __init__(self, bridge: _Bridge, ports: set[int]) -> None:
        self._bridge = bridge
        self._ports = ports

    def receive(self, event: Any) -> None:
        try:
            from pyocd.trace.events import TraceITMEvent

            if not isinstance(event, TraceITMEvent):
                return
            port = int(getattr(event, "port", -1))
            if port not in self._ports:
                return
            width = int(getattr(event, "width", 1))
            data = int(getattr(event, "data", 0))
            if width == 1:
                raw = bytes((data & 0xFF,))
            elif width == 2:
                raw = bytes((data & 0xFF, (data >> 8) & 0xFF))
            elif width == 4:
                raw = bytes((data >> (8 * i)) & 0xFF for i in range(4))
            else:
                return
            self._bridge.raw_received.emit(port, raw)
            text = raw.decode("utf-8", errors="replace")
            if text:
                self._bridge.text_received.emit(port, text)
        except Exception:
            log.exception("SWV sink error")


class _SwvReader:
    """Minimal SWV reader: TPIU + ITM + probe SWO + SWOParser."""

    def __init__(self, bridge: _Bridge) -> None:
        self._bridge = bridge
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._session: Any = None
        self._sys_clock = 0
        self._swo_clock = 0
        self._ports: set[int] = set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(
        self,
        session: Any,
        sys_clock: int,
        swo_clock: int,
        ports: set[int],
    ) -> bool:
        self.stop()
        if session is None:
            self._bridge.status.emit("—")
            return False
        probe = getattr(session, "probe", None)
        if probe is None:
            self._bridge.status.emit(_tr("swv.no_probe"))
            return False
        try:
            from pyocd.probe.debug_probe import DebugProbe

            caps = getattr(probe, "capabilities", set())
            if DebugProbe.Capability.SWO not in caps:
                self._bridge.status.emit(_tr("swv.no_swo"))
                return False
        except Exception:
            pass

        target = session.target
        try:
            from pyocd.coresight.itm import ITM
            from pyocd.coresight.tpiu import TPIU

            tpiu = target.get_first_child_of_type(TPIU, "has_swo_uart")
            itm = target.get_first_child_of_type(ITM)
            if tpiu is None or itm is None:
                self._bridge.status.emit(_tr("swv.no_itm"))
                return False
            if not tpiu.set_swo_clock(swo_clock, sys_clock):
                self._bridge.status.emit(_tr("swv.clock_fail"))
                return False
            itm.enable()
        except Exception as exc:
            log.exception("SWV init failed")
            self._bridge.status.emit(_tr("swv.init_fail", err=exc))
            return False

        from pyocd.trace.swo import SWOParser

        sink = _MultiPortSink(self._bridge, set(ports))
        parser = SWOParser(target, sink)
        # connect(sink) is optional if sink passed in constructor
        try:
            if hasattr(parser, "connect"):
                parser.connect(sink)
        except Exception as exc:
            self._bridge.status.emit(_tr("swv.parser_fail", err=exc))
            return False

        self._session = session
        self._sys_clock = sys_clock
        self._swo_clock = swo_clock
        self._ports = set(ports)
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="SWVReader",
            daemon=True,
            args=(probe, parser),
        )
        self._thread.start()
        self._bridge.status.emit(
            _tr(
                "swv.running",
                sys=sys_clock,
                swo=swo_clock,
                ports=", ".join(str(port) for port in sorted(ports)),
            )
        )
        return True

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=1.5)
        self._thread = None
        try:
            probe = getattr(self._session, "probe", None)
            if probe is not None:
                with PROBE_LOCK:
                    probe.swo_stop()
        except Exception:
            pass

    def _run(self, probe: Any, parser: Any) -> None:
        try:
            try:
                with PROBE_LOCK:
                    probe.swo_stop()
            except Exception:
                pass
            with PROBE_LOCK:
                probe.swo_start(self._swo_clock)
            while not self._stop.is_set():
                try:
                    with PROBE_LOCK:
                        data = probe.swo_read()
                except Exception as exc:
                    self._bridge.status.emit(_tr("swv.read_error", err=exc))
                    break
                if data:
                    try:
                        parser.parse(data)
                    except Exception:
                        log.debug("SWO parse error", exc_info=True)
                else:
                    # avoid busy spin
                    self._stop.wait(0.01)
        finally:
            try:
                with PROBE_LOCK:
                    probe.swo_stop()
            except Exception:
                pass


class SwvPanel(QWidget):
    """SWV console with multi ITM port tabs (renamed from SWO)."""

    data_received = Signal(int, bytes)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._bridge = _Bridge(self)
        self._reader = _SwvReader(self._bridge)
        self._session_getter = None
        self._views: dict[int, QPlainTextEdit] = {}
        self._build_ui()
        self._wire()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        title = QLabel("SWV")
        title.setObjectName("panelTitle")
        bar.addWidget(title)
        bar.addStretch(1)

        self.sys_label = QLabel(_tr("swv.sysclk"))
        bar.addWidget(self.sys_label)
        from etools.ui.widgets.spin_boxes import int_spin

        spin_w = 110
        self.sys_spin = int_spin(
            72_000_000, minimum=1_000, maximum=400_000_000, step=1_000_000, width=spin_w
        )
        self.sys_spin.setFixedWidth(spin_w)
        self.sys_edit = self.sys_spin
        bar.addWidget(self.sys_spin)

        self.swo_label = QLabel(_tr("swv.swoclk"))
        bar.addWidget(self.swo_label)
        self.swo_spin = int_spin(
            2_000_000, minimum=1_000, maximum=50_000_000, step=100_000, width=spin_w
        )
        self.swo_spin.setFixedWidth(spin_w)
        self.swo_edit = self.swo_spin
        bar.addWidget(self.swo_spin)

        self.port_label = QLabel(_tr("swv.itm_port"))
        bar.addWidget(self.port_label)
        self.port_spin = int_spin(0, minimum=0, maximum=31, step=1, width=spin_w)
        self.port_spin.setFixedWidth(spin_w)
        self.port_edit = self.port_spin
        bar.addWidget(self.port_spin)

        self.start_btn = QPushButton(_tr("swv.start"))
        self.start_btn.setObjectName("accent")
        self.start_btn.setEnabled(False)
        bar.addWidget(self.start_btn)

        self.clear_btn = QPushButton(_tr("swv.clear"))
        self.clear_btn.setObjectName("ghost")
        bar.addWidget(self.clear_btn)
        root.addLayout(bar)

        self.status_label = QLabel(_tr("swv.status_off"))
        self.status_label.setObjectName("hint")
        root.addWidget(self.status_label)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("hexTabs")
        self.tabs.setDocumentMode(True)
        root.addWidget(self.tabs, 1)
        self._ensure_placeholder()

    def _ensure_placeholder(self) -> None:
        self.tabs.clear()
        self._views.clear()
        ph = QPlainTextEdit()
        ph.setObjectName("logView")
        ph.setProperty("ioPane", True)
        ph.setReadOnly(True)
        ph.setPlaceholderText(_tr("swv.placeholder"))
        self.tabs.addTab(ph, _tr("swv.port_tab_none"))

    def _wire(self) -> None:
        self.start_btn.clicked.connect(self._toggle)
        self.clear_btn.clicked.connect(self._clear_current)
        self._bridge.text_received.connect(self._on_text)
        self._bridge.raw_received.connect(self.data_received)
        self._bridge.status.connect(lambda m: self.status_label.setText(m))

    def retranslate(self) -> None:
        self.clear_btn.setText(_tr("swv.clear"))
        running = self._reader.running
        self.start_btn.setText(_tr("swv.stop_swv") if running else _tr("swv.start"))
        self.sys_label.setText(_tr("swv.sysclk"))
        self.swo_label.setText(_tr("swv.swoclk"))
        self.port_label.setText(_tr("swv.itm_port"))
        if not running:
            self.status_label.setText(_tr("swv.status_off"))
        if self._views:
            for index, port in enumerate(sorted(self._views)):
                self.tabs.setTabText(index, _tr("swv.port_tab", port=port))
        elif self.tabs.count():
            self.tabs.setTabText(0, _tr("swv.port_tab_none"))

    def set_connected(self, connected: bool) -> None:
        self.start_btn.setEnabled(connected)
        if not connected and self._reader.running:
            self._stop()

    def set_session_getter(self, fn) -> None:
        self._session_getter = fn

    def _parse_ports(self) -> set[int]:
        return {int(self.port_spin.value())}

    def _toggle(self) -> None:
        if self._reader.running:
            self._stop()
            return
        sess = self._session_getter() if callable(self._session_getter) else None
        sys_clk = int(self.sys_spin.value())
        swo_clk = int(self.swo_spin.value())
        ports = self._parse_ports()
        self._build_channel_tabs(ports)
        if self._reader.start(sess, sys_clk, swo_clk, ports):
            self.start_btn.setText(_tr("swv.stop_swv"))
        else:
            self._ensure_placeholder()

    def _stop(self) -> None:
        self._reader.stop()
        self.start_btn.setText(_tr("swv.start"))
        self.status_label.setText(_tr("swv.stopped"))

    def _build_channel_tabs(self, ports: set[int]) -> None:
        self.tabs.clear()
        self._views.clear()
        for p in sorted(ports):
            view = QPlainTextEdit()
            view.setObjectName("logView")
            view.setProperty("ioPane", True)
            view.setReadOnly(True)
            view.setMaximumBlockCount(MAX_VIEW_LINES)
            TextStyler(view).bind("swo.view")
            self._views[p] = view
            self.tabs.addTab(view, _tr("swv.port_tab", port=p))

    def _on_text(self, port: int, text: str) -> None:
        view = self._views.get(port)
        if view is None:
            return
        view.moveCursor(view.textCursor().MoveOperation.End)
        view.insertPlainText(text)
        view.moveCursor(view.textCursor().MoveOperation.End)

    def _clear_current(self) -> None:
        w = self.tabs.currentWidget()
        if isinstance(w, QPlainTextEdit):
            w.clear()

    # -- MCP helpers ----------------------------------------------------

    def mcp_status(self) -> dict:
        return {
            "running": bool(self._reader.running),
            "system_clock_hz": int(self.sys_spin.value()),
            "swo_clock_hz": int(self.swo_spin.value()),
            "itm_port": int(self.port_spin.value()),
            "status": self.status_label.text(),
        }

    def mcp_start(
        self,
        system_clock_hz: int | None = None,
        swo_clock_hz: int | None = None,
        port: int | None = None,
    ) -> str:
        """Start SWV as the Start button does. Returns an error text, or ``""``."""
        if self._reader.running:
            self._stop()
        if not self.start_btn.isEnabled():
            return "no probe session"
        if system_clock_hz is not None:
            self.sys_spin.setValue(int(system_clock_hz))
        if swo_clock_hz is not None:
            self.swo_spin.setValue(int(swo_clock_hz))
        if port is not None:
            self.port_spin.setValue(int(port))
        self._toggle()
        return "" if self._reader.running else self.status_label.text() or "SWV did not start"

    def mcp_stop(self) -> bool:
        was = bool(self._reader.running)
        if was:
            self._stop()
        return was

    def shutdown(self) -> None:
        self._stop()

    # alias for older callers
    def set_connected_alias(self, connected: bool) -> None:
        self.set_connected(connected)


# back-compat
SwoPanel = SwvPanel
