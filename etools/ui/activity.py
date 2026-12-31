"""One GUI-thread snapshot of connections, cancellable work and observed traffic."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal

from etools.core.models import ConnectionState
from etools.core.timeline import Timeline
from etools.core.timeline_capture import Recorder
from etools.core.transactions import Transactions
from etools.i18n import tr
from etools.ui.tools.link_controller import LinkState

SOURCES = ("serial", "can", "rtt", "ethernet")


def source_name(key: str) -> str:
    if key.startswith("serial") and key != "serial":
        return tr("tool.serial") + " " + key[6:]
    if key == "mark":
        return tr("lab.mark")
    return "RTT" if key == "rtt" else tr("tool." + key)


@dataclass
class Activity:
    key: str
    name: str
    detail: str
    stop: Callable | None = None


class ActivityCenter(QObject):
    """Read the owners' live state; never duplicate worker or connection flags."""

    serial_closed = Signal(str)
    recording_changed = Signal(str)
    observed = Signal(object)

    def start_recording(self, path, *, exclusive=False):
        if self.recorder is None:
            self.recorder = Recorder(path, exclusive=exclusive)
            self.check_disk.start(500)
            self.recording_changed.emit("●")

    def stop_recording(self):
        writer = self.recorder
        if writer and not writer.done.is_set():
            writer.request_stop()
            self.recording_changed.emit(tr("lab.flushing"))
        if writer:
            self.check_disk.start(50)
            self._check_disk()
        return writer

    def _check_disk(self):
        writer = self.recorder
        if not writer or writer.thread.is_alive():
            return
        self.check_disk.stop()
        self.recorder = None
        result = writer.error or tr("lab.saved", n=writer.count)
        self.window.statusBar().showMessage(result, 10000)
        self.recording_changed.emit(result)

    def _observe(self, event):
        if self.recorder:
            self.recorder.push(event, origin_ns=self.timeline.origin)
        for frame in self.pairs.feed(event):
            self.dashboard_values(frame)
        if event.direction == "RX" and event.source in ("serial", "can"):
            self.route_signal(event)
        self.observed.emit(event)

    def set_layout(self, options=None, cls=None):
        self.layout_options = options
        self.layout_proto = cls
        self.layout_decoders = {}

    def route_signal(self, event):
        from etools.core.proto_codec import DETEX_LAYOUT
        from etools.core.protocol_lab import WireDecoder

        dash = self.window.dashboard_page
        if not dash._items or dash.source.currentData() not in ("any", "protocol"):
            return
        prefix = event.peer + "."
        if not any(s.bind.startswith(prefix) for s in dash._items):
            return
        if event.source == "can":
            db = self.window.can_page.dbc_database
            if db and event.data:
                try:
                    arb = int(event.peer, 16)
                except ValueError:
                    return
                self.dashboard_values(
                    {
                        f"{prefix}{s.message}.{s.name} {s.unit}".strip(): s.value
                        for s in db.decode(arb, event.data, is_extended=len(event.peer) == 8)
                    }
                )
            return
        if not self.layout_options or (self.layout_options[0] == DETEX_LAYOUT and self.pairs.types):
            return
        if len(event.data) > 65536:
            self.layout_decoders.pop(event.peer, None)
            return
        if event.peer not in self.layout_decoders:
            if len(self.layout_decoders) >= 32:
                return
            self.layout_decoders[event.peer] = WireDecoder(
                *self.layout_options, proto=self.layout_proto
            )
        for values in self.layout_decoders[event.peer].feed(event.data):
            self.dashboard_values({prefix + k: v for k, v in values.items()})

    def dashboard_values(self, frame):
        if not frame:
            return
        if len(self._values) > 4096:
            self._values.clear()
        self._values.update(frame)
        if not self._refresh.isActive():
            self._refresh.start()

    def flush_dashboard(self):
        frame, self._values = self._values, {}
        if frame:
            self.window.dashboard_page.protocol_frame(frame)

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.pairs = Transactions()
        self.set_layout()
        self._values = {}
        self._refresh = QTimer(self)
        self._refresh.setSingleShot(True)
        self._refresh.setInterval(40)
        self._refresh.timeout.connect(self.flush_dashboard)
        self.groups = {}
        self.suites = {}
        self._sessions = {}
        self.last_close_seq = {}
        self.serial_closed.connect(self._end_session)
        self.timeline = Timeline()
        self.expiry = QTimer(self)
        self.expiry.setInterval(100)
        self.expiry.timeout.connect(self.expire_transactions)
        self.expiry.start()
        self.timeline.observer = self._observe
        self.recorder = None
        self.check_disk = QTimer(self)
        self.check_disk.timeout.connect(self._check_disk)
        self.pages = {
            name: getattr(window, name + "_page")
            for name in ("serial", "can", "ethernet", "mqtt", "terminal")
        }
        window.serial_page.connection_closed.connect(self.serial_closed)
        window.serial_page.link.state_changed.connect(self._serial_state)
        window.serial_page.traffic.packet.connect(self._serial)
        window.can_page.traffic.packet.connect(self._can)
        window.ethernet_page.traffic.packet.connect(self._net)
        window.rtt_panel.data_received.connect(self._rtt_rx)
        window.rtt_panel._reader.written.connect(self._rtt_tx)

    def expire_transactions(self):
        import time

        if self.pairs.pending or self.pairs.early:
            self.pairs.advance((time.monotonic_ns() - self.timeline.origin) // 1000)

    def _serial_state(self):
        if not self.window.serial_page.is_open:
            self.reset_serial(self.window.serial_page._selected_port())

    def reset_serial(self, port):
        self.pairs.disconnect(port)
        self.layout_decoders.pop(port, None)
        for direction in ("RX", "TX"):
            self.timeline._serial_tail.pop((direction, port), None)

    def _serial(self, direction, peer, data):
        port = peer or self.window.serial_page._selected_port()
        self.serial_packet("serial", direction, port, data)

    def _end_session(self, slot):
        self._sessions[slot] = self._sessions.get(slot, 0) + 1
        self.last_close_seq[slot] = self.timeline.seq

    def session_id(self, slot):
        return self._sessions.get(slot, 0)

    def serial_packet(self, slot, direction, port, data):
        self.timeline.add(
            "serial",
            direction,
            port,
            data,
            slot=slot,
            group=self.groups.get(slot, ""),
            session=self.session_id(slot),
        )

    def _can(self, direction, peer, data):
        self.timeline.add("can", direction, peer, data)

    def _net(self, direction, peer, data):
        self.timeline.add("ethernet", direction, peer, data)

    def _rtt_rx(self, channel, data):
        self.timeline.add("rtt", "RX", str(channel), data)

    def _rtt_tx(self, channel, data):
        self.timeline.add("rtt", "TX", str(channel), data)

    def state(self, key: str) -> LinkState:
        if key == "probe":
            return {
                ConnectionState.DISCONNECTED: LinkState.CLOSED,
                ConnectionState.CONNECTING: LinkState.OPENING,
                ConnectionState.CONNECTED: LinkState.ONLINE,
                ConnectionState.ERROR: LinkState.FAILED,
            }[self.window.driver.state]
        if key == "rtt":
            return LinkState.ONLINE if self.window.rtt_panel._reader.running else LinkState.CLOSED
        return self.pages[key].link.state

    def badge(self, key: str) -> tuple[str, str]:
        state = self.state(key)
        if state == LinkState.ONLINE:
            return self.pages[key].link_status()
        return tr("activity." + state.value), "err" if state == LinkState.FAILED else "warn"

    def connections(self) -> list[Activity]:
        rows = []
        for key, page in self.pages.items():
            state = self.state(key)
            text = tr("activity." + state.value)
            stop = None
            if state == LinkState.ONLINE:
                text = f"{text} · {page.link_status()[0]}"
                stop = (
                    page._on_toggle
                    if not (page.runner and page.runner.busy and key == "terminal")
                    else None
                )
            elif state == LinkState.RETRY:
                text += f" · {page._retry_port}"
                stop = page.stop_retry
            elif state == LinkState.FAILED:
                text += f" · {page.link.error}"
            rows.append(Activity(key, source_name(key), text, stop))
        panel = self.window.probe_panel
        probe = self.window.driver.probe_info
        uid = getattr(probe, "unique_id", "") or panel.bound_uid
        status = tr("activity." + self.state("probe").value)
        rows.append(Activity("probe", tr("probe.probe"), f"{status} {uid}".strip()))
        rtt = self.window.rtt_panel
        rows.append(
            Activity(
                "rtt",
                "RTT",
                tr("activity." + self.state("rtt").value),
                rtt.mcp_stop if rtt._reader.running else None,
            )
        )
        return rows

    def tasks(self) -> list[Activity]:
        w = self.window
        serial = w.serial_page
        can = w.can_page
        rows = []
        if self.recorder:
            rows.append(
                Activity(
                    "capture", tr("lab.capture"), str(self.recorder.count), self.stop_recording
                )
            )
        mcp = getattr(w, "mcp_service", None)
        if mcp:
            for job in mcp.jobs.running():
                detail = f"{job.percent}%" if job.percent >= 0 else tr("activity.running")
                rows.append(Activity("mcp:" + job.id, job.label, detail, job.cancel_event.set))
        dialog = getattr(w, "_activity_dialog", None)
        if dialog and dialog.groups.active:
            group = dialog.groups
            rows.append(Activity("group", tr("bench.watch"), group.observation.group, group.finish))
        for key in w.task_manager.running_ids():
            rows.append(
                Activity(
                    "job:" + key,
                    key,
                    tr("activity.running"),
                    lambda k=key: w.task_manager.cancel(k),
                )
            )
        for key, runner in self.runners().items():
            if not runner.busy:
                continue
            stop = None
            if key == "transfer":
                stop = serial._cancel_transfer
            elif key.endswith(":transfer"):
                stop = self.pages[key.split(":")[0]]._cancel_transfer
            elif key == "ethernet":
                stop = w.ethernet_page._connect_cancel.set
            name = (
                source_name(key.split(":")[0])
                if key.split(":")[0] in self.pages
                else tr("activity." + key)
            )
            detail = tr("activity.running")
            if key in self.pages and self.state(key) == LinkState.OPENING:
                detail = tr("activity.opening")
            rows.append(Activity(key, name, detail, stop))
        if serial._retry_port and not serial._open_runner.busy:
            rows.append(
                Activity("retry", tr("activity.retry"), serial._retry_port, serial.stop_retry)
            )
        for k, page in self.pages.items():
            if not k.startswith("serial") or k == "serial":
                continue
            for task, active, stop in (
                ("cyclic", page._cyclic_timer.isActive(), page._stop_cyclic),
                ("automation", page._script_running, page._on_script_stop),
                ("tx", page.writer.pending, None),
                ("retry", page._retry_port, page.stop_retry),
            ):
                if active:
                    rows.append(
                        Activity(k + ":" + task, source_name(k), tr("activity." + task), stop)
                    )
        if serial.writer.pending:
            rows.append(Activity("tx", tr("activity.tx"), f"{serial.writer.size} B"))
        for key, active, stop in (
            ("cyclic", serial._cyclic_timer.isActive(), serial._stop_cyclic),
            ("automation", serial._script_running, serial._on_script_stop),
            (
                "lua",
                w.script_page.svc.running and w.script_page.svc.plan is None,
                w.script_page.svc.stop,
            ),
            ("play", can._play_timer is not None, can._stop_play),
            ("record", can._trace_writer is not None, can._stop_record),
        ):
            if active:
                rows.append(Activity(key, tr("activity." + key), tr("activity.running"), stop))
        return rows

    def runners(self) -> dict:
        w = self.window
        result = {
            "program": w._runner,
            "serial": w.serial_page._open_runner,
            "scan": w.serial_page._scan_runner,
            "ethernet": w.ethernet_page._runner,
            "can": w.can_page._runner,
            "mqtt": w.mqtt_page._runner,
            "terminal": w.terminal_page._runner,
            "sftp": w.sftp_panel._runner,
        }
        for k, page in self.pages.items():
            if k.startswith("serial") and k != "serial":
                result[k] = page._open_runner
                result[k + ":scan"] = page._scan_runner
                if page.runner is not None:
                    result[k + ":transfer"] = page.runner
        if w.serial_page.runner is not None:
            result["transfer"] = w.serial_page.runner
        return result
