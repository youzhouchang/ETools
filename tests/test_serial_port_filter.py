"""The "only free ports" filter must not hide USB serial devices such as ttyACM."""

from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from etools.core import serial_link  # noqa: E402
from etools.core.serial_link import PORT_BUSY, PORT_ERROR, PORT_OK, PortEntry  # noqa: E402
from etools.ui.tools.serial_page import _listed_when_free_only  # noqa: E402


def test_filter_keeps_usb_and_probe_ports_but_drops_dead_legacy_ports():
    assert _listed_when_free_only(PortEntry("/dev/ttyS6", status=PORT_OK))
    assert not _listed_when_free_only(PortEntry("/dev/ttyS9", status=PORT_ERROR))
    assert not _listed_when_free_only(PortEntry("/dev/ttyS9", status=PORT_BUSY))
    # A probe's VCP is never opened to be classified, so its status stays unknown.
    assert _listed_when_free_only(PortEntry("/dev/ttyACM0", debug_probe=True))
    # A USB adapter that is busy or needs permission stays listed (with its status tag).
    assert _listed_when_free_only(PortEntry("/dev/ttyUSB0", status=PORT_BUSY, usb=True))
    assert _listed_when_free_only(PortEntry("/dev/ttyACM1", status=PORT_ERROR, usb=True))


def test_usb_ports_sort_before_legacy_ports(monkeypatch):
    fake = [
        SimpleNamespace(device="/dev/ttyS0", description="n/a", hwid="n/a", vid=None),
        SimpleNamespace(
            device="/dev/ttyUSB0", description="CP2102", hwid="USB VID:PID=10C4:EA60", vid=0x10C4
        ),
        SimpleNamespace(
            device="/dev/ttyACM0", description="CDC", hwid="USB VID:PID=2341:0043", vid=0x2341
        ),
    ]
    from serial.tools import list_ports

    monkeypatch.setattr(list_ports, "comports", lambda: fake)
    monkeypatch.setattr(serial_link, "_registry_serialcomm", lambda: {})
    rows = serial_link.list_serial_ports()
    assert [r.device for r in rows] == ["/dev/ttyACM0", "/dev/ttyUSB0", "/dev/ttyS0"]
    assert [r.usb for r in rows] == [True, True, False]
