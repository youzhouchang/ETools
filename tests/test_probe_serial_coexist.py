"""Probe connect must survive an open serial port and background scans."""

from __future__ import annotations

import sys
import threading
import types

import pytest

import etools.core.pyocd_driver as driver_module
from etools.core import serial_link
from etools.core.models import ConnectionState, ProbeInfo, ProbeType, TargetInfo
from etools.core.operations import FlashService
from etools.core.probe_io import PROBE_LOCK
from etools.core.pyocd_driver import PyOCDDriver
from etools.core.serial_link import SerialLink, is_debug_probe_port, list_serial_ports, probe_port

# ---- serial side --------------------------------------------------------------


class _FakeSerial:
    """Records the order of pyserial calls."""

    events: list[str] = []

    def __init__(self, *args, **kwargs) -> None:
        type(self).events.append("init")
        self.is_open = False
        self._dtr = True
        self._rts = True

    @property
    def dtr(self):
        return self._dtr

    @dtr.setter
    def dtr(self, value) -> None:
        type(self).events.append(f"dtr={value}@{'open' if self.is_open else 'closed'}")
        self._dtr = value

    @property
    def rts(self):
        return self._rts

    @rts.setter
    def rts(self, value) -> None:
        type(self).events.append(f"rts={value}@{'open' if self.is_open else 'closed'}")
        self._rts = value

    def open(self) -> None:
        type(self).events.append("open")
        self.is_open = True

    def close(self) -> None:
        self.is_open = False

    in_waiting = 0

    def read(self, _n=1) -> bytes:
        return b""


@pytest.fixture
def fake_serial(monkeypatch):
    _FakeSerial.events = []
    module = types.SimpleNamespace(
        Serial=_FakeSerial,
        PARITY_NONE="N",
        PARITY_EVEN="E",
        PARITY_ODD="O",
    )
    monkeypatch.setitem(sys.modules, "serial", module)
    return _FakeSerial


def test_probe_port_lowers_dtr_rts_before_opening(fake_serial):
    assert probe_port("COM9")[0] == serial_link.PORT_OK
    events = fake_serial.events
    assert events.index("dtr=False@closed") < events.index("open")
    assert events.index("rts=False@closed") < events.index("open")
    assert "dtr=False@open" not in events


def test_serial_link_applies_requested_lines_before_open(fake_serial):
    link = SerialLink()
    link.open("COM9", 115200, dtr=False, rts=False)
    try:
        events = fake_serial.events
        assert events.index("dtr=False@closed") < events.index("open")
        assert events.index("rts=False@closed") < events.index("open")
        assert link.settings["dtr"] is False and link.settings["rts"] is False
    finally:
        link.close()


def test_serial_link_leaves_lines_alone_when_not_requested(fake_serial):
    link = SerialLink()
    link.open("COM9", 115200)
    try:
        assert not any(e.startswith(("dtr", "rts")) for e in fake_serial.events)
    finally:
        link.close()


def test_reconfigure_keeps_the_line_levels(fake_serial):
    link = SerialLink()
    link.open("COM9", 115200, dtr=False, rts=True)
    try:
        fake_serial.events.clear()
        link.reconfigure(baudrate=9600)
        assert "dtr=False@closed" in fake_serial.events
        assert "rts=True@closed" in fake_serial.events
    finally:
        link.close()


@pytest.mark.parametrize(
    ("vid", "desc", "expected"),
    [
        (0x0483, "STM32 STLink - ST-Link VCP Ctrl", True),
        (0x0483, "USB Serial Device", False),  # ST makes other USB parts
        (0x0D28, "mbed Serial Port", True),
        (0x1366, "J-Link CDC UART Port", True),
        (0x10C4, "CP2102 USB to UART Bridge", False),
        (None, "ST-Link Virtual COM Port", True),
        (None, "", False),
    ],
)
def test_debug_probe_ports_are_recognised(vid, desc, expected):
    assert is_debug_probe_port(vid, desc) is expected


def test_listing_never_opens_a_debug_probes_com_port(monkeypatch):
    class Info:
        def __init__(self, device, description, vid):
            self.device, self.description, self.vid, self.hwid = device, description, vid, ""

    monkeypatch.setattr(
        "serial.tools.list_ports.comports",
        lambda: [Info("COM3", "STM32 STLink", 0x0483), Info("COM4", "CP2102", 0x10C4)],
    )
    monkeypatch.setattr(serial_link, "_registry_serialcomm", lambda: {})
    opened: list[str] = []
    monkeypatch.setattr(
        serial_link, "probe_port", lambda device: opened.append(device) or ("ok", "")
    )
    rows = {e.device: e for e in list_serial_ports(probe=True)}
    assert opened == ["COM4"]
    assert rows["COM3"].debug_probe is True and rows["COM3"].status == serial_link.PORT_UNKNOWN
    assert rows["COM4"].debug_probe is False and rows["COM4"].status == "ok"


# ---- probe side ---------------------------------------------------------------


class _Session:
    def __init__(self, fail_open: Exception | None = None) -> None:
        self.is_open = False
        self.closed = False
        self.target = types.SimpleNamespace(
            core_name="Cortex-M4", get_memory_map=lambda: None, VENDOR="ST"
        )
        self.probe = types.SimpleNamespace(product_name="STLink", wire_protocol=None)
        self._fail_open = fail_open

    def open(self) -> None:
        if self._fail_open:
            raise self._fail_open
        self.is_open = True

    def close(self) -> None:
        self.closed = True


class _Helper:
    """ConnectHelper stand-in: fails *failures* times, then yields a session."""

    def __init__(self, failures: list[Exception | None]) -> None:
        self.failures = list(failures)
        self.sessions: list[_Session] = []

    def session_with_chosen_probe(self, **_kwargs):
        if self.failures:
            failure = self.failures.pop(0)
            if failure is not None:
                raise failure
        session = _Session()
        self.sessions.append(session)
        return session


def _connect(monkeypatch, helper: _Helper):
    monkeypatch.setattr("pyocd.core.helpers.ConnectHelper", helper, raising=True)
    monkeypatch.setattr(PyOCDDriver, "CONNECT_RETRY_DELAY_S", 0.0)
    monkeypatch.setattr(
        PyOCDDriver, "get_target_details", lambda self: driver_module.TargetDetails()
    )
    driver = PyOCDDriver()
    probe = ProbeInfo(ProbeType.STLINK, "ID1")
    result = driver.connect(probe, TargetInfo(target_override="stm32f407vg"))
    return driver, result


def test_connect_retries_a_transient_usb_failure(monkeypatch):
    helper = _Helper([RuntimeError("LIBUSB_ERROR_BUSY"), RuntimeError("LIBUSB_ERROR_BUSY")])
    driver, result = _connect(monkeypatch, helper)
    assert result.ok and driver.state is ConnectionState.CONNECTED
    assert helper.failures == [] and len(helper.sessions) == 1


def test_connect_gives_up_after_the_configured_attempts(monkeypatch):
    helper = _Helper([RuntimeError("LIBUSB_ERROR_BUSY")] * 5)
    driver, result = _connect(monkeypatch, helper)
    assert not result.ok and driver.state is ConnectionState.ERROR
    assert "LIBUSB_ERROR_BUSY" in result.message
    assert len(helper.failures) == 5 - PyOCDDriver.CONNECT_ATTEMPTS


def test_missing_chip_is_reported_at_once_without_retries(monkeypatch):
    helper = _Helper([RuntimeError("Failed to get IDCODE")] * 3)

    class FailingOpen(_Helper):
        def session_with_chosen_probe(self, **_kwargs):
            session = _Session(RuntimeError("STLink error (9)"))
            self.sessions.append(session)
            return session

    failing = FailingOpen([])
    driver, result = _connect(monkeypatch, failing)
    assert not result.ok
    assert len(failing.sessions) == 1 and failing.sessions[0].closed
    assert type(result.error).__name__ == "ProbeTargetAbsent"

    driver, result = _connect(monkeypatch, helper)
    assert type(result.error).__name__ == "ProbeTargetAbsent"
    assert len(helper.failures) == 2  # only the first attempt was spent


def test_a_session_that_fails_to_open_is_closed_before_the_retry(monkeypatch):
    sessions: list[_Session] = []

    class Helper(_Helper):
        def session_with_chosen_probe(self, **_kwargs):
            session = _Session(RuntimeError("transfer timeout") if not sessions else None)
            sessions.append(session)
            return session

    driver, result = _connect(monkeypatch, Helper([]))
    assert result.ok
    assert sessions[0].closed is True and sessions[1].is_open is True


def test_disconnect_releases_the_session_and_lets_go_of_usb_handles(monkeypatch):
    driver, result = _connect(monkeypatch, _Helper([]))
    assert result.ok
    session = driver._session
    collected: list[bool] = []
    monkeypatch.setattr(
        PyOCDDriver, "_release_usb_handles", staticmethod(lambda: collected.append(True))
    )
    driver.disconnect()
    assert session.closed and driver.state is ConnectionState.DISCONNECTED
    assert collected == [True]


def test_scan_waits_for_a_running_probe_job_and_then_reuses_the_last_list():
    class Driver(PyOCDDriver):
        def discover(self):
            return [ProbeInfo(ProbeType.STLINK, "X1")]

    service = FlashService(Driver())
    service.SCAN_LOCK_TIMEOUT_S = 0.05
    assert [p.unique_id for p in service.scan_probes()] == ["X1"]

    holding = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with PROBE_LOCK:
            holding.set()
            release.wait(2)

    thread = threading.Thread(target=hold)
    thread.start()
    holding.wait(2)
    try:
        # The probe is mid-job: no enumeration, the previous result comes back.
        service.driver.discover = lambda: pytest.fail("scan overlapped a probe job")
        assert [p.unique_id for p in service.scan_probes()] == ["X1"]
    finally:
        release.set()
        thread.join()


def test_driver_refuses_wrong_probe_before_open(monkeypatch):
    class WrongProbe(_Helper):
        def session_with_chosen_probe(self, **kwargs):
            session = super().session_with_chosen_probe(**kwargs)
            session.probe.unique_id = "ID12"
            return session

    helper = WrongProbe([])
    driver, result = _connect(monkeypatch, helper)
    assert not result.ok and not driver.connected
    assert helper.sessions[0].closed and not helper.sessions[0].is_open
