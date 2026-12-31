"""MCP tools against a real (offscreen) main window."""

from __future__ import annotations

import json
import os
import socket
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def _window(tmp_path_factory):
    """One main window for the module: building it costs seconds."""
    from etools import config

    tmp_path = tmp_path_factory.mktemp("mcp")
    patch = pytest.MonkeyPatch()
    patch.setattr(config, "get_config_dir", lambda: tmp_path)
    patch.setattr(config, "get_log_dir", lambda: tmp_path / "logs")
    patch.setattr(config, "_config", config.AppConfig(auto_probe_scan=False))
    app = QApplication.instance() or QApplication([])
    from etools.core.pyocd_driver import PyOCDDriver
    from etools.ui.main_window import MainWindow

    patch.setattr(PyOCDDriver, "discover", lambda self: [])
    patch.setattr(MainWindow, "_start_scan", lambda self, silent=False: None)
    patch.setattr(MainWindow, "_schedule_startup_update_check", lambda self: None)
    window = MainWindow()
    window._tmp_path = tmp_path
    yield window
    window.mcp_service.shutdown()
    window.close()
    app.processEvents()
    patch.undo()


@pytest.fixture
def win(_window):
    """The shared window, reset to a known state for each test."""
    _window.mcp_page.allow_dangerous.setChecked(False)
    _window.mcp_page.allow_control.setChecked(False)
    _window.mcp_service.context.confirm_hook = None
    _window.serial_page._mark_closed()
    yield _window


def call(win, name: str, args: dict | None = None, *, timeout: float = 20.0, protocol=None) -> dict:
    """Invoke a tool the way the HTTP server does: from a worker thread.

    The GUI thread keeps pumping events so ``McpContext.gui`` can run.
    """
    proto = protocol or win.mcp_service._protocol
    box: dict = {}

    def work() -> None:
        box["reply"] = proto.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": args or {}},
            }
        )

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    deadline = time.monotonic() + timeout
    app = QApplication.instance()
    while thread.is_alive() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert not thread.is_alive(), f"{name} did not finish"
    reply = box["reply"]
    assert "error" not in reply, reply
    return reply["result"]


def data(result: dict):
    text = result["content"][0]["text"]
    return json.loads(text) if not result["isError"] and text.startswith(("{", "[")) else text


def test_registry_flags_every_state_changing_tool_as_control(win):
    tools = {t.name: t for t in win.mcp_service.tools()}
    control = {n for n, t in tools.items() if t.access == "control"}
    assert {
        "serial_open",
        "serial_send",
        "net_open",
        "net_send",
        "can_send",
        "probe_connect",
        "probe_disconnect",
        "probe_reset",
        "probe_halt",
        "probe_resume",
        "serial_close",
        "serial_set_lines",
        "net_close",
    } <= control
    read_only = set(tools) - control
    assert {
        "get_overview",
        "traffic_read",
        "traffic_wait_for",
        "probe_read_memory",
        "probe_diagnose_fault",
        "serial_list_ports",
        "get_app_log",
    } <= read_only


def test_get_overview_reports_disconnected_state_and_all_links(win):
    result = data(call(win, "get_overview"))
    assert result["probe"]["connected"] is False
    assert set(result["links"]) >= {"serial", "ethernet", "mqtt", "can", "terminal", "rtt", "swo"}
    assert result["links"]["serial"]["open"] is False
    assert result["app"]["name"] == "ETools"


def test_traffic_read_returns_new_records_after_cursor(win):
    view = win.serial_page.traffic
    view.append_rx(b"hello\n", peer="")
    first = data(call(win, "traffic_read", {"source": "serial"}))
    assert "RX: hello" in first["log"]
    cursor = first["next_seq"]
    view.append_rx(b"world\n")
    second = data(call(win, "traffic_read", {"source": "serial", "after_seq": cursor}))
    assert second["count"] == 1 and "world" in second["log"] and "hello" not in second["log"]
    hexed = data(call(win, "traffic_read", {"source": "serial", "format": "hex"}))
    assert "68 65 6C 6C 6F 0A" in hexed["log"]


def test_traffic_wait_for_sees_data_that_arrives_later(win):
    view = win.serial_page.traffic
    QTimer.singleShot(150, lambda: view.append_rx(b"boot ok\r\nREADY>"))
    hit = data(
        call(win, "traffic_wait_for", {"source": "serial", "pattern": "READY", "timeout_ms": 5000})
    )
    assert hit["matched"] is True
    assert "READY" in hit["log"]
    miss = data(
        call(win, "traffic_wait_for", {"source": "serial", "pattern": "never", "timeout_ms": 100})
    )
    assert miss["matched"] is False


def test_control_tools_are_refused_until_the_user_allows_them(win):
    refused = call(win, "serial_send", {"data": "x"})
    assert refused["isError"] is True
    assert "Allow control" in refused["content"][0]["text"]
    win.mcp_page.allow_control.setChecked(True)
    assert win.mcp_service.settings.allow_control is True
    still = call(win, "serial_send", {"data": "x"})
    assert "not open" in still["content"][0]["text"]


def test_control_tools_need_the_token_switched_on(win):
    win.mcp_page.allow_control.setChecked(True)
    win.mcp_page.require_token.setChecked(False)
    try:
        refused = call(win, "serial_send", {"data": "x"})
        assert refused["isError"] is True and "token" in refused["content"][0]["text"]
        assert data(call(win, "get_overview"))  # reading still works
    finally:
        win.mcp_page.require_token.setChecked(True)
    again = call(win, "serial_send", {"data": "x"})
    assert "not open" in again["content"][0]["text"]


def test_control_permission_is_not_saved_across_restarts(win):
    from etools.core.mcp_settings import McpSettings

    win.mcp_page.allow_control.setChecked(True)
    win.mcp_page.allow_dangerous.setChecked(True)
    reloaded = McpSettings.load()
    assert reloaded.allow_control is False and reloaded.allow_dangerous is False


def test_probe_tools_fail_clearly_without_a_session(win):
    for name, args in (
        ("probe_read_memory", {"address": 0x20000000}),
        ("probe_core_state", {}),
        ("probe_diagnose_fault", {}),
    ):
        out = call(win, name, args)
        assert out["isError"] and "probe_connect" in out["content"][0]["text"]
    win.mcp_page.allow_control.setChecked(True)
    no_probe = call(win, "probe_connect")
    assert no_probe["isError"] and "no debug probe" in no_probe["content"][0]["text"]
    listed = data(call(win, "probe_list"))
    assert listed == {"connected": False, "probes": []}


def test_rtt_stream_is_captured_for_agents(win):
    win.rtt_panel.data_received.emit(0, b"rtt line\n")
    out = data(call(win, "traffic_read", {"source": "rtt"}))
    assert "rtt line" in out["log"] and "[ch0]" in out["log"]


def test_app_log_tool_reads_the_log_file(win):
    log_dir = win._tmp_path / "logs"
    log_dir.mkdir()
    (log_dir / "etools.log").write_text(
        "2026-11-30 08:00:00,100 [ERROR] etools.pyocd: connect failed\n", encoding="utf-8"
    )
    out = data(call(win, "get_app_log", {"min_level": "ERROR"}))
    assert out["count"] == 1 and "connect failed" in out["log"]


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="needs a POSIX pty")
def test_serial_open_send_and_read_over_a_pty(win):
    import tty

    master, slave = os.openpty()
    tty.setraw(master)
    tty.setraw(slave)
    win.mcp_page.allow_control.setChecked(True)
    port = os.ttyname(slave)
    try:
        opened = data(call(win, "serial_open", {"port": port, "baudrate": 115200}))
        assert opened["open"] is True and opened["port"] == port

        sent = data(call(win, "serial_send", {"data": "AT", "line_ending": "crlf"}))
        assert sent["sent_bytes"] == 4
        deadline = time.monotonic() + 3
        got = b""
        while b"AT\r\n" not in got and time.monotonic() < deadline:
            QApplication.instance().processEvents()
            try:
                got += os.read(master, 64)
            except BlockingIOError:
                pass
            time.sleep(0.01)
        assert got == b"AT\r\n"

        QTimer.singleShot(100, lambda: os.write(master, b"OK\r\n"))
        hit = data(
            call(win, "traffic_wait_for", {"source": "serial", "pattern": "OK", "timeout_ms": 4000})
        )
        assert hit["matched"] is True

        closed = data(call(win, "serial_close"))
        assert closed["open"] is False and closed["was_open"] is True
    finally:
        win.serial_page._link.close()
        os.close(master)
        os.close(slave)


def test_serial_open_on_a_missing_port_reports_the_reason(win):
    win.mcp_page.allow_control.setChecked(True)
    out = call(win, "serial_open", {"port": "/dev/does-not-exist-etools"})
    assert out["isError"] is True
    assert "failed" in out["content"][0]["text"]


def test_net_tcp_client_round_trip(win):
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    received: list[bytes] = []

    def serve() -> None:
        conn, _ = server.accept()
        conn.sendall(b"welcome\n")
        received.append(conn.recv(64))
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    win.mcp_page.allow_control.setChecked(True)
    try:
        opened = data(call(win, "net_open", {"mode": "client", "host": "127.0.0.1", "port": port}))
        assert opened["open"] is True
        hit = data(
            call(
                win,
                "traffic_wait_for",
                {"source": "ethernet", "pattern": "welcome", "timeout_ms": 4000, "after_seq": 0},
            )
        )
        assert hit["matched"] is True
        sent = data(call(win, "net_send", {"data": "ping", "line_ending": "lf"}))
        assert sent["sent_bytes"] == 5
        deadline = time.monotonic() + 3
        while not received and time.monotonic() < deadline:
            QApplication.instance().processEvents()
            time.sleep(0.01)
        assert received == [b"ping\n"]
        assert data(call(win, "net_close"))["open"] is False
    finally:
        server.close()


def test_net_open_validates_host(win):
    win.mcp_page.allow_control.setChecked(True)
    out = call(win, "net_open", {"mode": "client", "host": "not-an-ip", "port": 80})
    assert out["isError"] and "IPv4" in out["content"][0]["text"]


def test_mcp_page_starts_the_server_and_agents_can_call_tools_over_http(win):
    import urllib.request

    from etools.i18n import tr

    page, service = win.mcp_page, win.mcp_service
    assert page.status.text() == tr("mcp.status_off")
    assert "mcpServers" in page.snippet.toPlainText()
    assert win.shell.tool_keys[-1] == "mcp"
    assert page.tools_table.rowCount() == len(service.registry)

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]
    page.port.setValue(free_port)
    page.toggle_btn.click()
    try:
        assert service.running
        assert str(free_port) in page.status.text()
        assert f":{free_port}/mcp" in page.snippet.toPlainText()

        box: dict = {}

        def request() -> None:
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "get_overview", "arguments": {}},
                }
            ).encode()
            req = urllib.request.Request(service.url, data=body, method="POST")
            req.add_header("Authorization", f"Bearer {service.token}")
            req.add_header("Content-Type", "application/json")
            with urllib.request.urlopen(req, timeout=10) as resp:
                box["reply"] = json.loads(resp.read())

        worker = threading.Thread(target=request, daemon=True)
        worker.start()
        deadline = time.monotonic() + 10
        while worker.is_alive() and time.monotonic() < deadline:
            QApplication.instance().processEvents()
            time.sleep(0.005)
        overview = json.loads(box["reply"]["result"]["content"][0]["text"])
        assert overview["probe"]["connected"] is False
        QApplication.instance().processEvents()
        assert page.activity_table.rowCount() >= 1
        assert page.activity_table.item(0, 1).text() == "get_overview"
    finally:
        page.toggle_btn.click()
    assert not service.running
    assert page.status.text() == tr("mcp.status_off")


# ---- probe connect behaviour that agents and users share ----------------------


def test_probe_connect_requires_one_match_and_shows_exact_probe(win, monkeypatch):
    from etools.core.models import ProbeInfo, ProbeType

    win.mcp_page.allow_control.setChecked(True)
    probes = [ProbeInfo(ProbeType.STLINK, uid) for uid in ("ABC1234", "ABC123")]
    chosen = []

    def connect(probe, target, on_done):
        chosen.append(probe.unique_id)
        on_done(False, "simulated")

    monkeypatch.setattr(win.service, "scan_probes", lambda: probes)
    monkeypatch.setattr(win.program, "_start_connect", connect)
    panel = win.probe_panel
    for args in ({}, {"probe_id": "abc"}, {"probe_id": "ABC123", "frequency_khz": -1}):
        result = call(win, "probe_connect", args)
        assert result["isError"]
        assert ("frequency_khz" if "frequency_khz" in args else "ambiguous") in data(result)
    assert not chosen
    assert "simulated" in data(call(win, "probe_connect", {"probe_id": "abc123"}))
    assert panel.probe_combo.currentData().unique_id == "ABC123"
    monkeypatch.setattr(panel, "bound_uid", "ABC1234")
    assert "conflicts" in data(call(win, "probe_connect", {"probe_id": "ABC123"}))
    assert "simulated" in data(call(win, "probe_connect"))
    assert chosen == ["ABC123", "ABC1234"]
    panel.set_probes([])


def test_hotplug_scan_is_skipped_while_a_probe_session_is_open(win, monkeypatch):
    from etools.core.models import ConnectionState

    scans: list[bool] = []
    monkeypatch.setattr(win, "_start_scan", lambda silent=False: scans.append(silent))
    win.program._hotplug_tick()
    assert scans == [True]
    win.driver._state = ConnectionState.CONNECTED
    try:
        win.program._hotplug_tick()
    finally:
        win.driver._state = ConnectionState.DISCONNECTED
    assert scans == [True]


def test_connect_click_waits_for_a_running_scan_instead_of_hanging(win, monkeypatch):
    from etools.core.models import OperationResult, ProbeInfo, ProbeType, TargetInfo

    win.mcp_page.allow_control.setChecked(True)
    release = threading.Event()
    assert win._runner.start(lambda: release.wait(5), lambda _r: None)
    monkeypatch.setattr(
        win.service, "connect", lambda p, t: OperationResult(ok=False, message="no chip")
    )
    outcome: list[tuple[bool, str]] = []
    probe = ProbeInfo(ProbeType.STLINK, "ID1")
    panel = win.probe_panel
    panel.set_probes([probe])
    win.program._start_connect(
        probe,
        TargetInfo(target_override="cortex_m"),
        on_done=lambda ok, msg: outcome.append((ok, msg)),
    )
    app = QApplication.instance()
    for _ in range(20):  # the scan still holds the runner: nothing may have happened yet
        app.processEvents()
        time.sleep(0.01)
    assert outcome == []
    panel.set_probes([ProbeInfo(ProbeType.STLINK, "ID2")])
    assert panel.connecting and panel.probe_combo.currentData().unique_id == "ID1"
    assert not panel.connect_btn.isEnabled() and not panel.target_combo.isEnabled()
    assert not panel.freq_spin.isEnabled() and not panel.mode_combo.isEnabled()
    assert "already in progress" in data(call(win, "probe_connect"))
    release.set()
    deadline = time.monotonic() + 5
    while not outcome and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert outcome == [(False, "no chip")]
    assert not win._runner.busy
    assert not panel.connecting and panel.target_combo.isEnabled() and panel.freq_spin.isEnabled()
    panel.set_probes([])


# ---- debugging tools (fake probe, no hardware) ----------------------------------


def _text(result: dict) -> str:
    return result["content"][0]["text"]


def _out_dir(win):
    path = win._tmp_path / "mcp_files"
    path.mkdir(exist_ok=True)
    return path


class _FakeMap:
    def __init__(self, start, length, *, flash=False, ram=False, name=""):
        self.start, self.length, self.name = start, length, name
        self.is_flash, self.is_ram = flash, ram


class _FakeTarget:
    """Enough of a pyOCD target for the memory tools."""

    def __init__(self):
        self.memory: dict[int, int] = {}
        self.memory_map = [
            _FakeMap(0x0800_0000, 0x10_0000, flash=True, name="flash"),
            _FakeMap(0x2000_0000, 0x2_0000, ram=True, name="sram"),
        ]

    def fill(self, address: int, raw: bytes) -> None:
        for offset, byte in enumerate(raw):
            self.memory[address + offset] = byte

    def read_memory_block8(self, address, size):
        return [self.memory.get(address + i, 0) for i in range(size)]

    def read32(self, address):
        return int.from_bytes(bytes(self.read_memory_block8(address, 4)), "little")

    def write_memory_block8(self, address, data):
        self.fill(address, bytes(data))

    def write16(self, address, value):
        self.fill(address, int(value).to_bytes(2, "little"))

    def write32(self, address, value):
        self.fill(address, int(value).to_bytes(4, "little"))


@pytest.fixture
def probe(win, monkeypatch):
    """The window's driver, "connected" to a fake STM32F4."""
    from types import SimpleNamespace

    from etools.core.models import ConnectionState

    target = _FakeTarget()
    win.driver._session = SimpleNamespace(target=target)
    win.driver._set_state(ConnectionState.CONNECTED)
    monkeypatch.setattr("etools.ui.mcp_tools_probe.target_name", lambda _w: "stm32f407vg")
    monkeypatch.setattr("etools.ui.mcp_common.target_name", lambda _w: "stm32f407vg")
    yield target
    win.driver._session = None
    win.driver._set_state(ConnectionState.DISCONNECTED)


def _intel_hex(address: int, raw: bytes) -> str:
    def record(addr: int, kind: int, payload: bytes) -> str:
        body = bytes([len(payload), addr >> 8, addr & 0xFF, kind]) + payload
        return ":" + (body + bytes([(-sum(body)) & 0xFF])).hex().upper()

    lines = [record(0, 4, (address >> 16).to_bytes(2, "big"))]
    for offset in range(0, len(raw), 16):
        lines.append(record((address + offset) & 0xFFFF, 0, raw[offset : offset + 16]))
    lines.append(record(0, 1, b""))
    return "\n".join(lines) + "\n"


def test_new_tools_are_registered_with_the_right_access_tier(win):
    tools = {t.name: t.access for t in win.mcp_service.tools()}
    dangerous = {n for n, a in tools.items() if a == "dangerous"}
    assert dangerous == {
        "flash_erase",
        "flash_program",
        "option_bytes_write",
        "serial_file_transfer",
        "sftp_put",
        "ssh_exec",
    }
    assert {
        "probe_write_memory",
        "probe_write_peripheral",
        "rtt_start",
        "swo_start",
        "modbus_read",
        "canopen_sdo_read",
        "job_cancel",
        "modbus_write",
        "canopen_sdo_write",
        "script_run",
        "script_save",
        "serial_transact",
        "sftp_get",
    } <= {n for n, a in tools.items() if a == "control"}
    for name in (
        "probe_read_flash",
        "probe_dump_memory",
        "probe_verify_image",
        "probe_read_peripheral",
        "probe_read_variable",
        "probe_symbolize",
        "probe_rtos_threads",
        "probe_diagnose_fault",
        "can_decode",
        "get_errors",
        "get_tasks",
        "diagnose_connection",
        "log_search",
        "get_file_roots",
        "job_status",
        "script_check",
    ):
        assert tools[name] == "read", name


def test_dangerous_tools_need_both_switches(win):
    refused = call(win, "flash_erase", {"chip": True})
    assert refused["isError"] and "Allow control" in _text(refused)
    win.mcp_page.allow_control.setChecked(True)
    refused = call(win, "flash_erase", {"chip": True})
    assert refused["isError"] and "dangerous" in _text(refused)
    assert win.mcp_page.allow_dangerous.isEnabled()
    win.mcp_page.allow_control.setChecked(False)
    assert not win.mcp_page.allow_dangerous.isEnabled()


def test_file_roots_report_the_output_folder(win):
    roots = data(call(win, "get_file_roots"))
    assert roots["output_dir"] == [str(win._tmp_path / "mcp_files")]


def test_read_flash_and_dump_memory(win, probe):
    probe.fill(0x0800_0000, bytes(range(32)))
    probe.fill(0x2000_0000, b"RAM!")
    flash = data(call(win, "probe_read_flash", {"address": 0x0800_0000, "size": 32}))
    assert flash["size"] == 32 and "00 01 02 03" in flash["dump"]
    ram = data(call(win, "probe_dump_memory", {"address": 0x2000_0000, "size": 4}))
    assert "52 41 4D 21" in ram["dump"]
    wrong = call(win, "probe_read_flash", {"address": 0x2000_0000, "size": 4})
    assert wrong["isError"] and "flash region" in _text(wrong)
    fresh = call(win, "probe_read_flash", {"address": 0x0800_0000, "size": 4, "fresh": True})
    assert fresh["isError"] and "control" in _text(fresh)


def test_large_reads_are_saved_to_a_file_and_can_run_as_a_job(win, probe):
    import hashlib

    blob = bytes(i % 251 for i in range(20_000))
    probe.fill(0x0800_0000, blob)
    direct = data(call(win, "probe_read_flash", {"address": 0x0800_0000, "size": 20_000}))
    assert (_out_dir(win) / direct["saved_to"].rsplit("/", 1)[-1]).read_bytes() == blob
    assert direct["sha256"] == hashlib.sha256(blob).hexdigest()

    out = data(
        call(win, "probe_read_flash", {"address": 0x0800_0000, "size": 20_000, "async": True})
    )
    job_id = out["job_id"]
    deadline = time.monotonic() + 10
    status = out
    while status["state"] == "running" and time.monotonic() < deadline:
        status = data(call(win, "job_status", {"job_id": job_id}))
    assert status["state"] == "done" and status["result"]["size"] == 20_000
    assert any(j["job_id"] == job_id for j in data(call(win, "job_list"))["jobs"])
    assert call(win, "job_status", {"job_id": "nope"})["isError"]
    assert call(win, "job_cancel", {"job_id": job_id})["isError"]
    win.mcp_page.allow_control.setChecked(True)
    cancelled = data(call(win, "job_cancel", {"job_id": job_id}))
    assert cancelled["job_id"] == job_id


def test_verify_image_compares_without_changing_anything(win, probe):
    firmware = bytes(range(64))
    probe.fill(0x0800_0000, firmware)
    (_out_dir(win) / "app.hex").write_text(_intel_hex(0x0800_0000, firmware))
    ok = data(call(win, "probe_verify_image", {"path": "app.hex"}))["result"]
    assert ok["match"] is True and ok["bytes_compared"] == 64
    probe.fill(0x0800_0010, b"\xaa\xbb")
    bad = data(call(win, "probe_verify_image", {"path": "app.hex"}))["result"]
    assert bad["match"] is False and bad["bytes_different"] == 2
    assert bad["mismatches"][0]["address"] == "0x08000010"
    outside = call(win, "probe_verify_image", {"path": "/etc/passwd"})
    assert outside["isError"]


def test_memory_writes_follow_the_policy(win, probe):
    refused = call(win, "probe_write_memory", {"address": 0x2000_0000, "data": "01"})
    assert refused["isError"] and "Allow control" in _text(refused)
    win.mcp_page.allow_control.setChecked(True)

    ok = data(call(win, "probe_write_memory", {"address": 0x2000_0000, "data": "DE AD BE EF"}))
    assert ok["readback_matches"] is True and bytes(
        probe.read_memory_block8(0x2000_0000, 4)
    ) == bytes.fromhex("DEADBEEF")
    words = data(
        call(win, "probe_write_memory", {"address": 0x2000_0010, "words": [1, 2], "width": 32})
    )
    assert words["written_bytes"] == 8
    assert probe.read32(0x2000_0014) == 2

    for address, needle in (
        (0x0800_0000, "flash"),
        (0x4002_3C00, "flash controller"),
        (0xE000_ED00, "system"),
    ):
        out = call(win, "probe_write_memory", {"address": address, "data": "00 00 00 00"})
        assert out["isError"] and needle in _text(out), (hex(address), _text(out))
    assert probe.memory.get(0x0800_0000) is None
    assert call(win, "probe_write_memory", {"address": 0x2000_0000})["isError"]
    wide = call(win, "probe_write_memory", {"address": 0x2000_0001, "data": "00", "width": 16})
    assert wide["isError"]


_PERIPHERAL_SVD = """<?xml version="1.0" encoding="utf-8"?>
<device schemaVersion="1.3" xmlns:xs="http://www.w3.org/2001/XMLSchema-instance">
  <name>TESTCHIP</name><version>1.0</version><addressUnitBits>8</addressUnitBits><width>32</width>
  <peripherals><peripheral><name>GPIOA</name><baseAddress>0x40020000</baseAddress>
    <registers><register><name>MODER</name><addressOffset>0x0</addressOffset><size>32</size>
      <access>read-write</access><resetValue>0x0</resetValue>
      <fields>
        <field><name>MODER0</name><bitOffset>0</bitOffset><bitWidth>2</bitWidth></field>
        <field><name>MODER1</name><bitOffset>2</bitOffset><bitWidth>2</bitWidth></field>
      </fields></register></registers>
  </peripheral></peripherals>
</device>
"""


def test_peripheral_registers_are_read_and_written_by_name(win, probe):
    (_out_dir(win) / "chip.svd").write_text(_PERIPHERAL_SVD)
    probe.fill(0x4002_0000, (0b0110).to_bytes(4, "little"))
    listing = data(call(win, "probe_read_peripheral", {"svd_path": "chip.svd"}))
    assert listing["peripherals"] == ["GPIOA"]
    regs = data(call(win, "probe_read_peripheral", {"svd_path": "chip.svd", "peripheral": "gpioa"}))
    assert regs["registers"][0]["name"] == "MODER"
    one = data(
        call(
            win,
            "probe_read_peripheral",
            {"svd_path": "chip.svd", "peripheral": "GPIOA", "register": "MODER"},
        )
    )
    fields = {f["name"]: f["value"] for f in one["fields"]}
    assert one["value"] == "0x00000006" and fields == {"MODER0": 2, "MODER1": 1}
    by_address = data(
        call(win, "probe_read_peripheral", {"svd_path": "chip.svd", "address": 0x4002_0000})
    )
    assert by_address["register"] == "GPIOA.MODER"

    args = {
        "svd_path": "chip.svd",
        "peripheral": "GPIOA",
        "register": "MODER",
        "fields": {"MODER0": 1},
    }
    assert call(win, "probe_write_peripheral", args)["isError"]  # control is off
    win.mcp_page.allow_control.setChecked(True)
    written = data(call(win, "probe_write_peripheral", args))
    assert written["written"] == "0x00000005" and probe.read32(0x4002_0000) == 5
    nothing = call(win, "probe_write_peripheral", {**args, "fields": {}})
    assert nothing["isError"]
    no_svd = call(win, "probe_read_peripheral", {"peripheral": "GPIOA"})
    assert no_svd["isError"] and "svd_path" in _text(no_svd)


@pytest.fixture(scope="module")
def built_elf(tmp_path_factory):
    import shutil
    import subprocess

    gcc = shutil.which("arm-none-eabi-gcc")
    if gcc is None:
        pytest.skip("arm-none-eabi-gcc not installed")
    work = tmp_path_factory.mktemp("elf")
    source = work / "demo.c"
    source.write_text(
        "struct pair { unsigned char a; short b; };\n"
        "struct config { unsigned int magic; struct pair p; char name[8]; float gain; };\n"
        'volatile struct config g_config = { 0xCAFEBABE, { 7, -2 }, "etools", 1.5f };\n'
        "volatile unsigned int g_counter = 5;\n"
        "int add(int x, int y) { return x + y; }\n"
        "int main(void) { return add(g_counter, 1); }\n"
    )
    out = work / "demo.elf"
    done = subprocess.run(
        [gcc, "-mcpu=cortex-m4", "-mthumb", "-g", "-O0", "-nostdlib", "-nostartfiles",
         "-Wl,-Ttext=0x08000000", "-Wl,-Tdata=0x20000000", "-Wl,-e,main",
         str(source), "-o", str(out)],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if done.returncode != 0:
        pytest.skip(done.stderr[:200])
    return out


def test_variables_and_symbols_use_the_elf(win, probe, built_elf):
    import struct

    from etools.core.elf_symbols import load_symbols

    elf = _out_dir(win) / "demo.elf"
    elf.write_bytes(built_elf.read_bytes())
    table = load_symbols(elf)
    config = table.variable("g_config")
    counter = table.variable("g_counter")
    probe.fill(counter.address, struct.pack("<I", 41))
    probe.fill(
        config.address,
        struct.pack("<I", 0xCAFEBABE) + bytes([7, 0]) + struct.pack("<h", -2)
        + b"etools\0\0" + struct.pack("<f", 1.5),
    )  # fmt: skip

    simple = data(call(win, "probe_read_variable", {"name": "g_counter", "elf_path": "demo.elf"}))
    assert simple["value"] == 41 and simple["address"] == f"0x{counter.address:08X}"
    whole = data(call(win, "probe_read_variable", {"name": "g_config", "elf_path": "demo.elf"}))
    assert whole["value"]["magic"] == 0xCAFEBABE and whole["value"]["name"] == "etools"
    assert whole["value"]["p"] == {"a": 7, "b": -2}
    member = data(
        call(
            win, "probe_read_variable", {"name": "g_config", "path": ".p.b", "elf_path": "demo.elf"}
        )
    )
    assert member["value"] == -2
    forced = data(
        call(
            win, "probe_read_variable", {"name": "g_counter", "type": "i16", "elf_path": "demo.elf"}
        )
    )
    assert forced["value"] == 41
    found = data(call(win, "probe_read_variable", {"search": "g_", "elf_path": "demo.elf"}))
    assert {m["name"] for m in found["matches"]} == {"g_config", "g_counter"}
    missing = call(win, "probe_read_variable", {"name": "g_cnt", "elf_path": "demo.elf"})
    assert missing["isError"] and "no variable" in _text(missing)
    assert call(
        win, "probe_read_variable", {"name": "g_config", "path": ".nope", "elf_path": "demo.elf"}
    )["isError"]

    add_address = next(s for s in table._symbols if s[2] == "add")[0]
    symbols = data(
        call(
            win,
            "probe_symbolize",
            {"addresses": [add_address + 4, "0x20000000"], "elf_path": "demo.elf"},
        )
    )
    first = symbols["symbols"][0]
    assert first["symbol"] == "add" and first["offset"] == 4 and first["file"].endswith("demo.c")
    outside = call(win, "probe_symbolize", {"addresses": [0], "elf_path": "/etc/hostname"})
    assert outside["isError"]
    no_elf = call(win, "probe_symbolize", {"addresses": [0]})
    assert no_elf["isError"] and "ELF" in _text(no_elf)


def test_fault_diagnosis_explains_and_symbolizes(win, probe, built_elf, monkeypatch):
    from etools.core.diagnosis import FaultSnapshot, RtosSnapshot, decode_flags
    from etools.core.elf_symbols import load_symbols

    elf = _out_dir(win) / "demo2.elf"
    elf.write_bytes(built_elf.read_bytes())
    add_address = next(s for s in load_symbols(elf)._symbols if s[2] == "add")[0]
    fault = FaultSnapshot(
        ok=True,
        cfsr=0x0000_0200,
        hfsr=0x4000_0000,
        bfar=0,
        bfar_valid=True,
        flags=decode_flags(0x200, 0x4000_0000, 0),
        pc=add_address + 2,
        lr=0xFFFF_FFF9,
        frame=(("pc", add_address + 4), ("lr", add_address + 1)),
    )
    monkeypatch.setattr(
        "etools.core.diagnosis.capture", lambda *_a, **_k: (fault, RtosSnapshot(error="running"))
    )
    out = data(call(win, "probe_diagnose_fault", {"elf_path": "demo2.elf"}))
    assert out["symbols"]["pc"].startswith("add+0x2")
    assert out["symbols"]["stacked_pc"].startswith("add+0x4")
    assert any("NULL pointer" in line for line in out["analysis"])
    rtos = data(call(win, "probe_rtos_threads", {"elf_path": "demo2.elf"}))
    assert rtos["status"] == "running" and "halt=true" in rtos["note"]
    halted = call(win, "probe_rtos_threads", {"halt": True})
    assert halted["isError"] and "control" in _text(halted)


def test_errors_tasks_and_log_search(win):
    import logging

    logging.getLogger("etools.probe").warning(
        "target not responding: no device detected on the SWD bus"
    )
    errors = data(call(win, "get_errors"))
    assert errors["count"] >= 1 and errors["errors"][-1]["category"]
    assert data(call(win, "get_errors", {"after_seq": errors["next_seq"]}))["count"] == 0
    tasks = data(call(win, "get_tasks"))
    assert tasks["probe_locked"] is False and tasks["script_running"] is False
    log_dir = win._tmp_path / "logs"
    log_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S") + ",100"
    (log_dir / "etools.log").write_text(
        f"{stamp} [ERROR] etools.serial: open COM9 failed\n{stamp} [INFO] etools.probe: ok\n",
        encoding="utf-8",
    )
    found = data(call(win, "log_search", {"query": "com9", "logger": "serial"}))
    assert found["count"] == 1 and "COM9" in found["log"]
    assert call(win, "log_search", {"query": "(", "regex": True})["isError"]


def test_connection_diagnosis_flags_serial_lines(win):
    page = win.serial_page
    page.dtr.setChecked(True)
    out = data(call(win, "diagnose_connection"))
    assert out["verdict"] and isinstance(out["findings"], list) and out["findings"]
    assert any(f["code"] == "no_probe" for f in out["findings"])


def _serial_reply(page, delay_ms: int, payload: bytes):
    # Driver writes now run on a Python worker without a Qt event dispatcher.
    threading.Timer(delay_ms / 1000, page._relay.received.emit, args=(payload,)).start()


def test_serial_transact_returns_the_reply(win, monkeypatch):
    page = win.serial_page
    closed = call(win, "serial_transact", {"data": "AT"})
    assert closed["isError"]
    win.mcp_page.allow_control.setChecked(True)
    assert "not open" in _text(call(win, "serial_transact", {"data": "AT"}))

    sent: list[bytes] = []

    def fake_write(raw: bytes, *, epoch: int) -> None:
        sent.append(raw)
        _serial_reply(page, 20, b"+CSQ: 21\r\n")
        _serial_reply(page, 60, b"OK\r\n")

    monkeypatch.setattr(page, "_opened", True)
    monkeypatch.setattr(page._link, "write", fake_write)
    out = data(
        call(win, "serial_transact", {"data": "AT+CSQ", "line_ending": "crlf", "until": "OK"})
    )
    assert sent == [b"AT+CSQ\r\n"] and out["stopped_because"] == "complete"
    assert "+CSQ: 21" in out["rx_text"] and out["rx_hex"].endswith("0D 0A")
    idle = data(call(win, "serial_transact", {"data": "AT", "idle_ms": 200}))
    assert idle["stopped_because"] == "idle" and "OK" in idle["rx_text"]


def test_modbus_read_decodes_the_reply(win, monkeypatch):
    from etools.core import modbus

    page = win.serial_page
    win.mcp_page.allow_control.setChecked(True)
    requests: list[bytes] = []

    def fake_write(raw: bytes, *, epoch: int) -> None:
        requests.append(raw)
        reply = modbus.frame_rtu(1, bytes([0x03, 0x04, 0x3F, 0x80, 0x00, 0x00]))
        _serial_reply(page, 20, reply[:3])
        _serial_reply(page, 50, reply[3:])

    monkeypatch.setattr(page, "_opened", True)
    monkeypatch.setattr(page._link, "write", fake_write)
    out = data(call(win, "modbus_read", {"address": 0, "count": 2, "decode": "f32"}))
    assert requests == [modbus.build_read_holding(1, 0, 2)]
    assert out["ok"] is True and out["values"] == [1.0] and out["registers"] == ["0x3F80", "0x0000"]

    def fake_exception(raw: bytes, *, epoch: int) -> None:
        _serial_reply(page, 20, modbus.frame_rtu(1, bytes([0x83, 0x02])))

    monkeypatch.setattr(page._link, "write", fake_exception)
    failed = data(call(win, "modbus_read", {"address": 9999, "count": 1}))
    assert failed["ok"] is False and "illegal data address" in failed["error"]
    assert call(win, "modbus_read", {"address": 0, "count": 500})["isError"]


def test_canopen_sdo_reads_expedited_and_segmented_objects(win, monkeypatch):
    win.mcp_page.allow_control.setChecked(True)
    page = win.can_page
    view = page.traffic

    def respond(cob: int, payload: bytes, ext: bool, rtr: bool) -> bool:
        if payload[:1] == b"\x40":
            if payload[1:3] == b"\x00\x10":
                reply = bytes([0x43, 0x00, 0x10, 0x00, 0x91, 0x01, 0x02, 0x00])
            else:
                reply = bytes([0x41, payload[1], payload[2], payload[3], 9, 0, 0, 0])
        elif payload[:1] == b"\x60":
            reply = bytes([0x00]) + b"ABCDEFG"
        else:
            reply = bytes([0x10 | (5 << 1) | 1]) + b"HI" + bytes(5)
        QTimer.singleShot(10, lambda: view.append_rx(reply, peer="585"))
        return True

    monkeypatch.setattr(page, "_opened", True)
    monkeypatch.setattr(
        page,
        "lua_send_frame",
        lambda arb, text, ext=False, rtr=False: respond(
            arb, bytes.fromhex(text.replace(" ", "")), ext, rtr
        ),
    )
    expedited = data(call(win, "canopen_sdo_read", {"node": 5, "index": 0x1000}))
    assert expedited["data_hex"] == "91 01 02 00" and expedited["value_u32_le"] == 0x00020191
    segmented = data(call(win, "canopen_sdo_read", {"node": 5, "index": "0x1008"}))
    assert segmented["segmented"] is True and segmented["data_text"] == "ABCDEFGHI"
    assert call(win, "canopen_sdo_read", {"node": 200, "index": 1})["isError"]

    win.mcp_page.allow_control.setChecked(False)
    assert call(win, "canopen_sdo_write", {"node": 5, "index": 0x6040, "value": 1})["isError"]


def test_can_decode_uses_a_dbc_file(win):
    (_out_dir(win) / "motor.dbc").write_text(
        'BO_ 256 Motor: 8 Vector__XXX\n SG_ Speed : 0|16@1+ (0.1,0) [0|6553.5] "rpm" Vector__XXX\n'
    )
    out = data(
        call(
            win,
            "can_decode",
            {"frames": [{"id": 256, "data": "E8 03 00 00 00 00 00 00"}, {"id": 5, "data": "00"}],
             "dbc_path": "motor.dbc"},
        )
    )  # fmt: skip
    assert out["decoded"][0]["message"] == "Motor"
    assert out["decoded"][0]["signals"]["Speed"] == {"value": 100.0, "unit": "rpm"}
    assert out["undecodable_ids"] == ["0x5"]
    none_loaded = call(win, "can_decode", {"frames": [{"id": 1, "data": "00"}]})
    assert none_loaded["isError"] and "no DBC" in _text(none_loaded)


def test_utility_tools(win):
    out = data(
        call(
            win,
            "util_checksum",
            {"data": "01 03 00 00 00 01", "mode": "hex", "algorithm": "crc16_modbus"},
        )
    )
    assert out["frame_with_checksum_hex"] == "01 03 00 00 00 01 84 0A"
    seen = data(call(win, "util_convert", {"hex": "00 00 80 3F"}))
    assert seen["float32_le"] == 1.0 and seen["u32_le"] == 0x3F800000
    packed = data(call(win, "util_convert", {"value": -2, "type": "i16"}))
    assert packed["little_endian_hex"] == "FE FF" and packed["big_endian_hex"] == "FF FE"
    assert call(win, "util_convert", {"value": 70000, "type": "u16"})["isError"]
    assert call(win, "util_checksum", {"data": "00", "algorithm": "none"})["isError"]


def test_sftp_and_ssh_need_an_open_session(win):
    assert "SSH" in _text(call(win, "sftp_list"))
    win.mcp_page.allow_control.setChecked(True)
    assert "SSH" in _text(call(win, "sftp_get", {"remote_path": "/etc/hostname"}))


def test_lua_script_tools(win):
    pytest.importorskip("lupa")
    ok = data(call(win, "script_check", {"source": "local x = 1"}))
    assert ok == {"ok": True, "error": ""}
    bad = data(call(win, "script_check", {"source": "if then"}))
    assert bad["ok"] is False and "script:1" in bad["error"]
    assert call(win, "script_run", {"source": "print(1)"})["isError"]  # control is off

    win.mcp_page.allow_control.setChecked(True)
    name = f"mcp_test_{int(time.time())}"
    saved = data(call(win, "script_save", {"name": name, "source": "print('hi', 1 + 1)"}))
    assert saved["saved"] == name
    again = call(win, "script_save", {"name": name, "source": "x"})
    assert again["isError"] and "overwrite" in _text(again)
    assert call(win, "script_save", {"name": "../evil", "source": "x"})["isError"]
    assert name in data(call(win, "script_list"))["scripts"]
    assert "print" in data(call(win, "script_read", {"name": name}))["source"]

    ran = data(call(win, "script_run", {"name": name}))
    assert ran["ok"] is True and ran["output"] == "hi\t2" and ran["flash_writes"] is False
    failing = data(call(win, "script_run", {"source": "error('boom')"}))
    assert failing["ok"] is False and "boom" in failing["message"]
    assert call(win, "script_run", {"source": "if then"})["isError"]
    slow = data(call(win, "script_run", {"source": "while true do end", "timeout_s": 1}))
    assert slow["timed_out"] is True and slow["ok"] is False
    status = data(call(win, "script_status"))
    assert status["running"] is False and status["available"] is True

    flash = call(win, "script_run", {"source": "print(1)", "allow_flash": True})
    assert flash["isError"] and "dangerous" in _text(flash)


# ---- dangerous tools --------------------------------------------------------------


@pytest.fixture
def danger(win):
    """Both switches on, and a recorder answering every confirmation."""
    win.mcp_page.allow_control.setChecked(True)
    win.mcp_page.allow_dangerous.setChecked(True)
    asked: list[tuple[str, list[str]]] = []
    answer = {"allow": True}

    def hook(title_key: str, details: list[str]) -> bool:
        asked.append((title_key, details))
        return answer["allow"]

    win.mcp_service.context.confirm_hook = hook
    yield asked, answer
    win.mcp_service.context.confirm_hook = None


def test_erase_asks_first_and_honours_a_refusal(win, probe, danger, monkeypatch):
    from etools.core.models import OperationResult

    asked, answer = danger
    erased: list[tuple] = []
    monkeypatch.setattr(
        win.service, "erase_all", lambda: erased.append(("all",)) or OperationResult(True, "erased")
    )
    monkeypatch.setattr(
        win.service,
        "erase_range",
        lambda a, n: erased.append((a, n)) or OperationResult(True, "range erased"),
    )
    answer["allow"] = False
    declined = call(win, "flash_erase", {"chip": True})
    assert declined["isError"] and "declined" in _text(declined) and erased == []

    answer["allow"] = True
    done = data(call(win, "flash_erase", {"chip": True}))
    assert done["state"] == "done" and erased == [("all",)]
    assert asked[-1][0] == "mcp.confirm.erase" and "WHOLE CHIP" in " ".join(asked[-1][1])
    data(call(win, "flash_erase", {"address": 0x0800_0000, "size": 4096}))
    assert erased[-1] == (0x0800_0000, 4096)
    outside = call(win, "flash_erase", {"address": 0x2000_0000, "size": 16})
    assert outside["isError"] and "flash region" in _text(outside)
    assert call(win, "flash_erase", {})["isError"]


def test_program_confirms_with_the_file_hash_and_reports_progress(win, probe, danger, monkeypatch):
    import hashlib

    from etools.core.models import OperationResult, ProgressInfo, ProgressStage

    asked, _answer = danger
    image = _intel_hex(0x0800_0000, bytes(range(32)))
    (_out_dir(win) / "fw.hex").write_text(image)
    calls: list[dict] = []

    def fake_program(path, verify=True, incremental=False):
        calls.append({"path": path.name, "verify": verify, "incremental": incremental})
        win.driver.emit_progress(
            ProgressInfo(stage=ProgressStage.PROGRAM, percent=50, message="halfway")
        )
        return OperationResult(True, "programmed", bytes_processed=32)

    monkeypatch.setattr(win.service, "program_file", fake_program)
    out = data(call(win, "flash_program", {"path": "fw.hex", "incremental": True}))
    assert out["state"] == "done" and out["result"]["ok"] is True
    assert calls == [{"path": "fw.hex", "verify": True, "incremental": True}]
    digest = hashlib.sha256(image.encode()).hexdigest()[:16]
    details = " ".join(asked[-1][1])
    assert asked[-1][0] == "mcp.confirm.program" and "fw.hex" in details and digest in details
    outside = call(win, "flash_program", {"path": "/etc/passwd"})
    assert outside["isError"] and calls == [calls[0]]
    failing = monkeypatch.setattr(
        win.service, "program_file", lambda *a, **k: OperationResult(False, "verify mismatch")
    )
    bad = call(win, "flash_program", {"path": "fw.hex"})
    assert bad["isError"] and "verify mismatch" in _text(bad)
    assert failing is None


def test_option_bytes_dialog_warns_about_unprotecting(win, probe, danger, monkeypatch):
    from types import SimpleNamespace

    from etools.core.models import OperationResult
    from etools.core.option_bytes import ObChange, ObWriteOutcome

    asked, _answer = danger
    family = SimpleNamespace(title="STM32F4", rdp_l0=0xAA, rdp_l1=0xBB)
    monkeypatch.setattr(
        win.service, "read_option_bytes", lambda: SimpleNamespace(family=family, regs={"OPTCR": 1})
    )
    plans: list[dict] = []

    class FakeOb:
        def plan(self, current, values):
            plans.append(values)
            return ObWriteOutcome([ObChange("RDP", 0xBB, 0xAA)], "unprotect", "reset", {})

    monkeypatch.setattr(win.driver, "option_bytes", lambda: FakeOb(), raising=False)
    written: list[dict] = []
    monkeypatch.setattr(
        win.service,
        "write_option_bytes",
        lambda values: written.append(values) or OperationResult(True, "ok"),
    )
    out = data(call(win, "option_bytes_write", {"rdp_level": 0}))
    assert out["state"] == "done" and plans == [{"RDP": 0xAA}] and written == [{"RDP": 0xAA}]
    details = " ".join(asked[-1][1])
    assert "WHOLE FLASH" in details and "RDP: 0xBB -> 0xAA" in details
    assert call(win, "option_bytes_write", {"rdp_level": 2})["isError"]
    assert call(win, "option_bytes_write", {})["isError"]


def test_confirmation_dialog_is_a_real_qt_dialog(win, probe, danger, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from etools.core.models import OperationResult

    win.mcp_service.context.confirm_hook = None
    monkeypatch.setattr(win.service, "erase_all", lambda: OperationResult(True, "erased"))

    def press(role) -> None:
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, QMessageBox) and widget.isVisible():
                for button in widget.buttons():
                    if widget.buttonRole(button) == role:
                        button.click()
                        return
        QTimer.singleShot(30, lambda: press(role))

    QTimer.singleShot(100, lambda: press(QMessageBox.ButtonRole.RejectRole))
    declined = call(win, "flash_erase", {"chip": True}, timeout=30)
    assert declined["isError"] and "declined" in _text(declined)

    QTimer.singleShot(100, lambda: press(QMessageBox.ButtonRole.AcceptRole))
    approved = data(call(win, "flash_erase", {"chip": True}, timeout=30))
    assert approved["state"] == "done"


def test_serial_transfer_and_remote_tools_are_gated(win, danger):
    asked, _answer = danger
    (_out_dir(win) / "boot.bin").write_bytes(b"\x00" * 16)
    closed = call(win, "serial_file_transfer", {"path": "boot.bin"})
    assert closed["isError"] and "not open" in _text(closed) and asked == []
    for name, args in (
        ("ssh_exec", {"command": "uname -a"}),
        ("sftp_put", {"local_path": "boot.bin", "remote_path": "/tmp/boot.bin"}),
    ):
        out = call(win, name, args)
        assert out["isError"] and "SSH" in _text(out), name
    assert asked == []


def test_extra_folders_extend_what_agents_may_read(win, tmp_path):
    extra = tmp_path / "projects"
    extra.mkdir()
    (extra / "board.dbc").write_text("")
    refused = call(
        win,
        "can_decode",
        {"frames": [{"id": 1, "data": "00"}], "dbc_path": str(extra / "board.dbc")},
    )
    assert refused["isError"] and "outside" in _text(refused)
    win.mcp_page.dirs_edit.setPlainText(str(extra))
    try:
        assert win.mcp_service.settings.extra_dirs == [str(extra)]
        allowed = call(
            win,
            "can_decode",
            {"frames": [{"id": 1, "data": "00"}], "dbc_path": str(extra / "board.dbc")},
        )
        assert "outside" not in _text(allowed)
        assert str(extra.resolve()) in data(call(win, "get_file_roots"))["readable_trees"]
    finally:
        win.mcp_page.dirs_edit.setPlainText("")


def test_mcp_config_token_preview(win, monkeypatch):
    page = win.mcp_page
    token = win.mcp_service.token
    copied = []
    monkeypatch.setattr(page, "_copy", copied.append)
    page.client_combo.setCurrentIndex(page.client_combo.findData("cursor"))
    assert token and token not in page.snippet.toPlainText()
    page._copy_snippet()
    assert token in copied[-1]
    page._toggle_token_visible()
    assert token in page.snippet.toPlainText()
    page._toggle_token_visible()
    page.client_combo.setCurrentIndex(page.client_combo.findData("codex"))
    page._copy_snippet()
    assert "ETOOLS_MCP_TOKEN" in copied[-1] and token not in copied[-1]


def test_read_timeline_and_dashboard(win):
    timeline = win.activity.timeline
    mark = data(call(win, "get_overview"))["timeline_seq"]
    timeline.add("serial", "RX", "demo", b"x" * 180)
    timeline.add("can", "TX", "123", b"y")
    first = data(call(win, "timeline_read", {"after_seq": mark, "limit": 1}))
    assert first["has_more"] and first["events"][0]["truncated"]
    last = data(call(win, "timeline_read", {"after_seq": first["next_seq"]}))
    assert last["events"][0]["hex"] == "79" and not last["has_more"]
    assert "cards" in data(call(win, "dashboard_read"))


def test_queue_timeout_does_not_run_delayed_write():
    from etools.ui.tools.script_bridges import _QueueBridge

    pump = _QueueBridge()
    pump._armed = True
    sent = []
    with pytest.raises(TimeoutError):
        pump.submit(lambda: sent.append(1), 0)
    pump._drain()
    assert not sent


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="needs a POSIX pty")
def test_mcp_second_serial(win):
    import tty

    master, slave = os.openpty()
    tty.setraw(slave)
    args = {"source": "serial2", "port": os.ttyname(slave)}
    try:
        assert call(win, "serial_open", args)["isError"]
        assert "serial2" not in win.activity.pages
        win.mcp_page.allow_control.setChecked(True)
        assert data(call(win, "serial_open", args))["open"]
        overview = data(call(win, "get_overview"))
        assert overview["permissions"]["control"]
        assert overview["links"]["serial2"]["open"] and not overview["links"]["serial"]["open"]
        QTimer.singleShot(150, lambda: os.write(master, b"OK"))
        result = data(
            call(win, "serial_transact", {"source": "serial2", "data": "AT", "until": "OK"})
        )
        assert result["rx_text"] == "OK"
        assert data(call(win, "traffic_read", {"source": "serial2"}))["count"] >= 2
        assert data(call(win, "serial_close", {"source": "serial2"}))["was_open"]
    finally:
        if "serial2" in win.activity.pages:
            page = win.activity.pages["serial2"]
            page._link.close()
            win.fleet.remove(win.fleet.tabs.indexOf(page))
        os.close(master)
        os.close(slave)


def test_large_traffic_pages_preserve_binary_and_cursor(win):
    buf = win.mcp_service.context.buffer("rtt")
    args = {"source": "rtt", "format": "records", "after_seq": buf.last_seq}
    payload = bytes(range(256)) * 350
    seq = buf.add("rx", payload)
    actual = bytearray()
    for _ in range(32):
        page = call(win, "traffic_read", args)["structuredContent"]
        actual.extend(bytes.fromhex(page["records"][0]["hex"]))
        if not page["has_more"]:
            assert page["next_seq"] == seq
            break
        args = page["continue_with"]
    assert actual == payload


def test_same_link_mcp_writes_are_exclusive(win, monkeypatch):
    win.mcp_page.allow_control.setChecked(True)
    entered = threading.Event()
    release = threading.Event()
    writes = []

    def write(page, raw):
        writes.append(raw)
        entered.set()
        release.wait(3)
        return 1

    monkeypatch.setattr(win.mcp_service.context, "serial_write", write)
    tool = win.mcp_service.registry.get("serial_send")
    worker = threading.Thread(target=tool.handler, args=({"data": "one"},))
    worker.start()
    try:
        assert entered.wait(1)
        reply = call(win, "serial_send", {"data": "two"})
        assert reply["isError"] and "busy" in data(reply)
        assert writes == [b"one"]
    finally:
        release.set()
        worker.join(3)


@pytest.fixture
def mcp_schema(win):
    root = win.mcp_service.context.path_policy().out_dir
    root.mkdir(exist_ok=True)
    schema = root / "sample.proto"
    schema.write_text("""syntax="proto3";package detex.light.v1;
    message Request {uint32 seq=1; enum Mode {OFF=0; ON=1;} Mode mode=2;}
    message Reply {uint32 seq=1;int32 error=2;}
    message DeviceMessage {Reply response=1;}""")
    return {"schema": str(schema), "message": "detex.light.v1.Request", "framing": "detex"}


def test_mcp_lab_tools(win, mcp_schema):
    params = mcp_schema
    fields = {"seq": 3, "mode": "ON"}
    info = data(call(win, "protobuf_schema", {k: params[k] for k in ("schema", "message")}))
    assert info["fields"][1]["enum"]["ON"] == 1
    encoded = data(call(win, "protobuf_encode", {**params, "fields": fields}))
    assert data(call(win, "protobuf_decode", {**params, "hex": encoded["hex"]}))["fields"] == fields
    assert call(win, "protobuf_decode", {**params, "hex": encoded["hex"][:-2] + "ff"})["isError"]
    assert call(win, "protobuf_schema", {"schema": "/outside/proto.proto"})["isError"]
    assert call(win, "capture_record", {"action": "start"})["isError"]
    win.mcp_page.allow_control.setChecked(True)
    assert data(call(win, "capture_record", {"action": "start"}))["recording"]
    from etools.core.proto_codec import wrap_detex

    timeline = win.activity.timeline
    timeline.add("serial", "TX", "dev-test", bytes.fromhex(encoded["hex"]))
    timeline.add("can", "RX", "123", b"abc")
    timeline.add("serial", "RX", "dev-test", wrap_detex(b"\x0a\x02\x08\x03"))
    end = data(call(win, "capture_record", {"action": "stop"}))
    assert end["events"] == 3
    replay = data(
        call(win, "capture_replay", {"path": end["path"], "limit": 1, "schema": params["schema"]})
    )
    assert replay["whole_capture"]["ports"]["dev-test"]["matched"] == 1
    assert replay["has_more"]
    page = data(call(win, "capture_replay", {"path": end["path"], "after_seq": replay["next_seq"]}))
    assert page["events"][0]["source"] == "can"
    live = data(call(win, "transactions_read", {"schema": params["schema"], "peer": "dev-test"}))
    assert live["ports"]["dev-test"]["matched"] == 1
    assert "transactions" in data(call(win, "debug_workflow", {"template": "stability"}))
    assert call(win, "debug_workflow", {"template": "firmware_verify"})["isError"]


def wait_for_plan(win, job_id):
    # Count elapsed time, not the number of fast status requests completed
    # before the GUI's 15 ms queue pump gets a turn.
    key = {"job_id": job_id}
    deadline = time.monotonic() + 15
    while True:
        job = data(call(win, "job_status", key))
        if job["state"] != "running":
            return job
        if time.monotonic() >= deadline:
            call(win, "job_cancel", key)
            pytest.fail(f"Plan did not finish: {job}")
        QApplication.instance().processEvents()
        time.sleep(0.01)


def test_lua_plan(win):
    pytest.importorskip("lupa")
    cases = [{"source": "print('ok')", "expect": "ok"}, {"source": "print('no')", "expect": "yes"}]
    assert call(win, "test_plan", {"cases": cases})["isError"]
    win.mcp_page.allow_control.setChecked(True)
    assert call(win, "test_plan", {"cases": [{"source": "print(1)", "allow_flash": True}]})[
        "isError"
    ]
    plan = data(call(win, "test_plan", {"cases": cases, "repeat": 2}))
    job = wait_for_plan(win, plan["job_id"])
    assert job["state"] == "done", job
    assert job["result"]["failed"] == job["result"]["passed"] == 2
    assert job["result"]["p95_run_ms"] > 0
    saved = {
        "name": "plan_checks",
        "source": "etools.test.case('sensor',function() return false end)",
        "overwrite": True,
    }
    assert not call(win, "script_save", saved)["isError"]
    plan = data(
        call(win, "test_plan", {"cases": [{"name": saved["name"]}], "repeat": 4, "fail_fast": True})
    )
    job = wait_for_plan(win, plan["job_id"])
    assert job["result"]["checks"] == {"total": 1, "failed": 1}
    assert job["result"]["skipped"] == 3


def test_scoped_http(win):
    import urllib.error
    import urllib.request

    svc = win.mcp_service
    svc._server.start(0, svc.token)
    agent = svc.sessions.issue("watch", "monitor", "", "", svc)

    def request(method, params):
        req = urllib.request.Request(
            svc.url,
            data=json.dumps(
                {"jsonrpc": "2.0", "method": method, "id": 2, "params": params}
            ).encode(),
            headers={"Authorization": "Bearer " + agent.token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=3) as res:
            return json.load(res)

    try:
        names = {t["name"] for t in request("tools/list", {})["result"]["tools"]}
        assert "timeline_read" in names and "script_run" not in names
        assert "error" in request(
            "tools/call", {"name": "serial_send", "arguments": {"data": "abc"}}
        )
        svc.sessions.revoke(agent.name)
        with pytest.raises(urllib.error.HTTPError) as err:
            request("tools/list", {})
        assert err.value.code == 401
    finally:
        svc.stop()


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="needs a POSIX pty")
def test_scoped_protobuf_serial(win, mcp_schema):
    import tty

    from etools.core.proto_codec import wrap_detex

    master, slave = os.openpty()
    tty.setraw(slave)
    svc = win.mcp_service
    win.mcp_page.allow_control.setChecked(True)
    port = os.ttyname(slave)
    try:
        assert data(call(win, "serial_open", {"port": port}))["open"]
        agent = svc.sessions.issue("board", "serial", "serial", port, svc)
        assert call(win, "serial_send", {"data": "blocked"})["isError"]
        assert call(win, "script_run", {"source": "print(1)"})["isError"]
        args = {**mcp_schema, "fields": {"seq": 3}, "reply": "detex.light.v1.DeviceMessage"}
        QTimer.singleShot(
            180,
            lambda: os.write(
                master, wrap_detex(b"\x0a\x02\x08\x02") + wrap_detex(b"\x0a\x02\x08\x03")
            ),
        )
        result = data(call(win, "protobuf_transact", args, protocol=agent.protocol))
        assert result["ok"] and result["fields"]["response"]["seq"] == 3
        assert call(
            win, "serial_send", {"source": "serial2", "data": "x"}, protocol=agent.protocol
        )["isError"]
        assert win.serial_page.mcp_close()
        assert svc.sessions.resolve(agent.token) is None
        assert data(call(win, "serial_open", {"port": port}))["open"]
        assert call(win, "serial_send", {"data": "not sent"}, protocol=agent.protocol)["isError"]
    finally:
        svc.sessions.revoke()
        win.serial_page._link.close()
        os.close(master)
        os.close(slave)


def test_mcp_agent_selector(win, monkeypatch):
    from PySide6.QtWidgets import QInputDialog

    page = win.mcp_page
    monkeypatch.setattr(QInputDialog, "getText", lambda *a: ("observer", True))
    monkeypatch.setattr(QInputDialog, "getItem", lambda *a: (a[3][0], True))
    page.add_agent.click()
    agent = win.mcp_service.sessions.agents["observer"]
    assert page._token_text() == agent.token
    assert (
        page.tools_table.rowCount() == len(agent.protocol.registry) < len(win.mcp_service.registry)
    )
    assert agent.token not in page.snippet.toPlainText()
    page.revoke_agent.click()
    assert win.mcp_service.sessions.resolve(agent.token) is None
    assert page._token_text() == win.mcp_service.token


def test_plan_cancellation_releases_links(win):
    pytest.importorskip("lupa")
    win.mcp_page.allow_control.setChecked(True)
    args = {"cases": [{"source": "while true do end"}], "repeat": 2}
    job = data(call(win, "test_plan", args))
    key = {"job_id": job["job_id"]}
    assert call(win, "serial_send", {"data": "blocked"})["isError"]
    data(call(win, "job_cancel", key))
    assert wait_for_plan(win, job["job_id"])["state"] == "cancelled"
    assert not win.mcp_service.sessions.busy


def test_named_plan_and_bench_diagnostics(win, monkeypatch):
    pytest.importorskip("lupa")
    from etools.core import script_store
    from etools.ui.widgets.protocol_lab import DEFAULT

    center = win.activity
    monkeypatch.setattr(center, "groups", {"serial": "A"})
    monkeypatch.setattr(center, "layout_options", (DEFAULT, "none", 0, False))
    monkeypatch.setattr(
        center, "suites", {"QA": {"cases": [{"name": "bench_probe", "expect": "OK"}], "repeat": 2}}
    )
    script_store.save_script("bench_probe", 'print("OK")')
    discovery = data(call(win, "bench_list"))
    assert discovery["suites"][0]["name"] == "QA" and discovery["groups"] == {"serial": "A"}
    plan = {"suite": "QA"}
    assert data(call(win, "bench_list", plan))["cases"][0]["name"] == "bench_probe"
    assert call(win, "test_plan", plan)["isError"]
    win.mcp_page.allow_control.setChecked(True)
    assert call(win, "test_plan", {**plan, "cases": []})["isError"]
    assert call(win, "test_plan", {**plan, "repeat": 1001})["isError"]
    job = data(call(win, "test_plan", plan))
    assert wait_for_plan(win, job["job_id"])["result"]["passed"] == 2
    report = data(call(win, "test_report", {"job_id": job["job_id"], "limit": 1}))
    assert report["ok"] and report["next_offset"] == 1 and len(report["rows"]) == 1
    assert call(win, "test_report", {"job_id": "outdated"})["isError"]
    timeline = center.timeline
    timeline.add("mark", "-", "A", b"", group="A")
    seq = timeline.seq
    center.serial_packet("serial", "RX", "A", b"\xaa\x55\x34")
    center.serial_packet("serial", "RX", "A", b"\x12\x33\x00")
    events = data(call(win, "timeline_read", {"after_seq": seq, "group": "A", "slot": "serial"}))
    assert len(events["events"]) == 2 and events["events"][0]["slot"] == "serial"
    frame = data(call(win, "frame_inspect", {"seq": seq + 1}))
    assert frame["ok"] and frame["fields"]["rpm"] == "4660" and frame["end_seq"] == seq + 2
    args = {"template": "bench", "steps": ["rx", "suite"], "group": "A", "match_hex": "34 12"}
    analysis = data(call(win, "debug_workflow", args))
    assert analysis["ok"] and analysis["checks"][0]["detail"]["matches"]["serial"]["seq"] == seq + 2
    # The driver can close before its queued error notification reaches the UI.
    monkeypatch.setattr(win.serial_page, "_opened", True)
    assert not win.serial_page._link.is_open
    assert not data(call(win, "debug_workflow", {**args, "steps": ["links"]}))["ok"]
    sessions = win.mcp_service.sessions
    agent = sessions.issue("readframes", "analysis", "", "", win.mcp_service)
    try:
        assert data(call(win, "frame_inspect", {"seq": seq + 1}, protocol=agent.protocol)) == frame
        assert agent.protocol.registry.get("test_plan") is None
    finally:
        sessions.revoke(agent.name)
    assert call(win, "debug_workflow", {**args, "steps": ["send"]})["isError"]
    assert timeline.seq == seq + 2


def test_lua_plan_revocation_prevents_later_case(win):
    pytest.importorskip("lupa")
    win.mcp_page.allow_control.setChecked(True)
    cases = [{"source": "while true do end"}, {"source": "print(2)"}]
    job = data(call(win, "test_plan", {"cases": cases}))
    win.mcp_page.allow_control.setChecked(False)
    final = wait_for_plan(win, job["job_id"])
    assert final["state"] == "cancelled"
    assert not win.script_page.svc.running and not win.mcp_service.sessions.busy


def test_plan_timeout_and_early_output(win):
    pytest.importorskip("lupa")
    win.mcp_page.allow_control.setChecked(True)
    cases = [
        {"source": "print('ready'); print(string.rep('a', 70000))", "expect": "ready"},
        {"source": "while true do end"},
        {"source": "print('skipped')"},
    ]
    job = data(call(win, "test_plan", {"cases": cases, "timeout_s": 1}))
    final = wait_for_plan(win, job["job_id"])
    assert final["result"]["skipped"] == 1
    report = data(call(win, "test_report", {"job_id": job["job_id"]}))
    first, second = report["rows"]
    assert first["ok"] and first["output_truncated"]
    assert second["timed_out"] and not second["ok"]
    assert not win.script_page.svc.running and not win.mcp_service.sessions.busy


def test_inspect_detex_on_workspace_restore(win, mcp_schema):
    from etools.core.proto_codec import DETEX_LAYOUT, wrap_detex

    win._restore_trigger({**mcp_schema, "layout": DETEX_LAYOUT, "algo": "crc32", "skip": 2})
    t = win.activity.timeline
    try:
        t.add("serial", "TX", "A", wrap_detex(b"\x08\x05"))
        tx = t.seq
        response = wrap_detex(b"\x0a\x02\x08\x05")
        t.add("serial", "RX", "A", response[:2])
        t.add("serial", "RX", "A", response[2:])
        assert data(call(win, "frame_inspect", {"seq": tx}))["fields"]["payload.seq"] == "5"
        rx = data(call(win, "frame_inspect", {"seq": tx + 1}))
        assert rx["fields"]["payload.response.seq"] == "5"
        assert rx["byte_ranges"]["payload.response.seq"] == [8, 9]
        assert rx["end_seq"] == tx + 2
    finally:
        win._restore_trigger({})


def test_bench_rejects_old_session_even_on_same_port(win, monkeypatch):
    center = win.activity
    monkeypatch.setattr(center, "groups", {"serial": "G"})
    port = "A"
    monkeypatch.setattr(win.serial_page, "connection_key", lambda: (port, object(), 2, ""))
    args = {"template": "bench", "steps": ["links", "rx"], "group": "G", "match_hex": "4F4B"}
    center.timeline.add("mark", "-", "G", b"", group="G")
    center.serial_packet("serial", "RX", port, b"OK")
    assert data(call(win, "debug_workflow", args))["ok"]
    center.serial_closed.emit("serial")
    for port in ("B", "A"):
        result = data(call(win, "debug_workflow", args))
        assert result["slots"]["serial"]["port"] == port
        assert not result["ok"]
        assert "serial" in result["checks"][1]["detail"]["errors"]
    center.timeline.add("mark", "-", "G", b"", group="G")
    center.serial_packet("serial", "RX", "other", b"OK")
    assert not data(call(win, "debug_workflow", args))["ok"]
    center.serial_packet("serial", "RX", "A", b"O")
    center.serial_packet("serial", "RX", "A", b"K")
    assert data(call(win, "debug_workflow", args))["ok"]


def test_frame_inspect_after_long_dynamic_stream(win, monkeypatch):
    center = win.activity
    monkeypatch.setattr(center, "layout_options", ("u8:n bytes[n]:payload", "none", 0, False))
    center.serial_closed.emit("serial")
    center.serial_packet("serial", "RX", "P", b"\x01x" * 2050)
    center.serial_packet("serial", "RX", "P", b"\x02y")
    seq = center.timeline.seq
    center.serial_packet("serial", "RX", "P", b"z")
    for _ in range(2):
        result = data(call(win, "frame_inspect", {"seq": seq}))
        assert result["ok"] and result["end_seq"] == seq + 1 and result["end_offset"] == 1
        assert result["frame_hex"] == "02 79 7a"
