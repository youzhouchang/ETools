"""Serial port link (pyserial) with thread-safe RX callbacks."""

from __future__ import annotations

import os
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from etools.logger import get_logger

log = get_logger("serial")

#: Port availability classes returned by :func:`probe_port`.
PORT_OK = "ok"
PORT_BUSY = "busy"
PORT_ERROR = "error"
PORT_UNKNOWN = "unknown"


#: USB vendor ids whose virtual COM ports share a device with a debug probe.
#: Opening such a port toggles DTR/RTS and competes for the same USB device,
#: so availability probing must leave them alone.
_PROBE_VIDS = {
    0x0483: ("stlink", "st-link", "stm32 stlink"),  # ST-Link (VID is shared with other ST parts)
    0x0D28: (),  # Arm DAPLink / CMSIS-DAP
    0x1366: (),  # SEGGER J-Link
    0x2E8A: ("picoprobe", "debug probe"),  # Raspberry Pi Pico debug probe
    0x1FC9: ("lpc-link", "cmsis-dap"),
    0x03EB: ("edbg", "cmsis-dap"),
}
_PROBE_WORDS = ("st-link", "stlink", "j-link", "jlink", "daplink", "cmsis-dap", "cmsis dap")


def is_debug_probe_port(vid: int | None = None, description: str = "", hwid: str = "") -> bool:
    """True when a serial port is the virtual COM port of a debug probe."""
    blob = f"{description} {hwid}".lower()
    if any(word in blob for word in _PROBE_WORDS):
        return True
    if vid is None:
        return False
    words = _PROBE_VIDS.get(int(vid))
    if words is None:
        return False
    # Vendors with many non-probe products only count when the name says so.
    return not words or any(word in blob for word in words)


@dataclass(frozen=True)
class PortEntry:
    """A serial port candidate with optional availability status."""

    device: str
    description: str = ""
    status: str = PORT_UNKNOWN
    detail: str = ""
    #: The port belongs to a debug probe (ST-Link VCP, DAPLink, J-Link CDC).
    debug_probe: bool = False
    #: A USB serial adapter or CDC device (ttyACM / ttyUSB), as opposed to a legacy ttyS.
    usb: bool = False
    vid: int | None = None
    pid: int | None = None
    serial_number: str = ""
    interface: str = ""

    @property
    def identity(self) -> str:
        """Never treat a location or a VID/PID pair alone as a device identity."""
        if self.vid is None or self.pid is None or not self.serial_number.strip():
            return ""
        return f"{self.vid:04X}:{self.pid:04X} / {self.serial_number.strip()} / {self.interface}"

    @property
    def label(self) -> str:
        """Display text without a status suffix."""
        return f"{self.device} — {self.description}" if self.description else self.device


def _registry_serialcomm() -> dict[str, str]:
    """Windows SERIALCOMM map: device name → friendly hint.

    pySerial's SetupAPI walk misses some virtual pairs (e.g. VSPD ``VSerial``),
    but the kernel still publishes them under ``HARDWARE\\DEVICEMAP\\SERIALCOMM``.
    """
    if os.name != "nt":
        return {}
    try:
        import winreg
    except ImportError:
        return {}
    out: dict[str, str] = {}
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM", 0, winreg.KEY_READ
        )
    except OSError:
        return {}
    try:
        index = 0
        while True:
            try:
                _name, value, _kind = winreg.EnumValue(key, index)
            except OSError:
                break
            index += 1
            port = str(value).strip()
            if not port:
                continue
            # Map VSerial / named pairs to a readable description.
            hint = "virtual"
            raw = str(_name).rsplit("\\", 1)[-1].lower()
            if raw.startswith("vserial"):
                hint = "virtual (VSPD/VSerial)"
            elif raw.startswith("usbdser") or raw.startswith("usbser"):
                hint = "USB serial"
            out[port] = hint
    finally:
        winreg.CloseKey(key)
    return out


def _friendly_description(device: str, desc: str, hwid: str = "") -> str:
    """Enrich sparse descriptions so DAPLink / virtual pairs are obvious."""
    blob = f"{desc} {hwid} {device}".upper()
    text = (desc or "").strip()
    # pyserial sometimes returns just the device name as description.
    if not text or text.upper() == device.upper():
        reg = _registry_serialcomm().get(device, "")
        text = reg or "serial"
    if "0D28" in blob or "CMSIS" in blob or "DAPLINK" in blob or "DAP-LINK" in blob:
        if "DAP" not in text.upper():
            return f"{text} · DAPLink/CMSIS-DAP"
    if "VSERIAL" in blob or "VSPD" in blob:
        return f"{text} · Virtual"
    return text


def list_serial_ports(*, probe: bool = False) -> list[PortEntry]:
    """Return serial ports as :class:`PortEntry` rows.

    Combines pySerial enumeration with a Windows SERIALCOMM fallback so
    virtual pairs (VSPD etc.) are not silently dropped. When *probe* is true
    each port is briefly opened to classify availability (``ok`` / ``busy``).
    """
    found: dict[str, PortEntry] = {}
    try:
        from serial.tools import list_ports

        for p in list_ports.comports():
            device = str(p.device or "")
            if not device:
                continue
            desc = p.description or p.hwid or ""
            desc = _friendly_description(device, desc, getattr(p, "hwid", "") or "")
            status, detail = PORT_UNKNOWN, ""
            on_probe = is_debug_probe_port(
                getattr(p, "vid", None), str(p.description or ""), str(getattr(p, "hwid", "") or "")
            )
            # Never open a debug probe's own COM port just to classify it.
            if probe and not on_probe:
                status, detail = probe_port(device)
            hwid = str(getattr(p, "hwid", "") or "")
            is_usb = getattr(p, "vid", None) is not None or hwid.upper().startswith("USB")
            found[device] = PortEntry(
                device, desc, status, detail, on_probe, is_usb,
                getattr(p, "vid", None), getattr(p, "pid", None),
                str(getattr(p, "serial_number", "") or ""),
                str(getattr(p, "interface", "") or ""),
            )
    except ImportError:
        pass

    # Fallback: ports the SetupAPI walk missed (common with VSPD virtual pairs).
    for device, hint in _registry_serialcomm().items():
        if device in found:
            continue
        status, detail = PORT_UNKNOWN, ""
        if probe:
            status, detail = probe_port(device)
        found[device] = PortEntry(device, hint, status, detail)

    def _sort_key(entry: PortEntry) -> tuple[int, str]:
        name = entry.device.upper()
        if name.startswith("COM") and name[3:].isdigit():
            return (0, f"{int(name[3:]):05d}")
        # USB adapters before the legacy ttyS0..ttyS31 placeholders.
        return (1 if entry.usb else 2, name)

    return sorted(found.values(), key=_sort_key)


def probe_port(device: str) -> tuple[str, str]:
    """Classify *device* with a brief exclusive open. Returns ``(status, detail)``.

    DTR/RTS are forced low *before* the port is opened so the probe does not
    pulse a reset or boot line wired to them. Callers should not probe on a
    tight poll loop.
    """
    try:
        import serial
    except ImportError:
        return PORT_UNKNOWN, ""
    ser: Any = None
    try:
        ser = serial.Serial()
        ser.port = device
        ser.baudrate = 9600
        ser.timeout = 0
        ser.write_timeout = 0
        ser.dsrdtr = False
        ser.rtscts = False
        ser.xonxoff = False
        try:
            ser.exclusive = True
        except Exception:  # noqa: BLE001 — not supported on all backends
            pass
        try:
            ser.dtr = False
            ser.rts = False
        except Exception:  # noqa: BLE001
            pass
        ser.open()
        return PORT_OK, ""
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        low = msg.lower()
        busy_markers = (
            "access is denied",
            "permission",
            "busy",
            "in use",
            "being used",
        )
        if any(k in low for k in busy_markers):
            return PORT_BUSY, msg
        return PORT_ERROR, msg
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:  # noqa: BLE001
                pass


class SerialLink:
    """Open/close a serial port and pump bytes to a callback."""

    def __init__(self) -> None:
        self._ser: Any = None
        self._reader: threading.Thread | None = None
        self._stop = threading.Event()
        self._on_rx: Callable[[bytes], None] | None = None
        self._on_error: Callable[[str], None] | None = None
        self._transfer_q: queue.Queue[bytes] | None = None
        self.transfer_tap: Callable[[str, str, bytes], None] | None = None
        self._epoch = 0
        self._port = ""
        self._settings: dict[str, Any] = {}

    @property
    def is_open(self) -> bool:
        return self._ser is not None and getattr(self._ser, "is_open", False)

    @property
    def epoch(self) -> int:
        """Increments on every open/close so stale reader callbacks can be ignored."""
        return self._epoch

    @property
    def port(self) -> str:
        return self._port

    def set_handlers(
        self,
        on_rx: Callable[[bytes], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self._on_rx = on_rx
        self._on_error = on_error

    def begin_transfer(self) -> None:
        """Route RX into a private queue for protocol sessions (YMODEM…)."""
        self._transfer_q = queue.Queue()

    def transfer_read(self, timeout: float = 1.0) -> bytes:
        q = self._transfer_q
        if q is None:
            return b""
        try:
            chunk = q.get(timeout=max(0.01, float(timeout)))
        except queue.Empty:
            return b""
        # Drain anything already queued without blocking.
        while True:
            try:
                chunk += q.get_nowait()
            except queue.Empty:
                break
        return bytes(chunk)

    def end_transfer(self) -> None:
        self._transfer_q = None

    def open(
        self,
        port: str,
        baudrate: int = 115200,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: float = 1,
        flow_control: str = "none",
        dtr: bool | None = None,
        rts: bool | None = None,
    ) -> None:
        """Open *port*. ``dtr`` / ``rts`` are applied before the port opens.

        pySerial asserts both lines the moment a port opens. On boards where
        they drive NRST / BOOT0 that holds the target in reset until the port
        closes, so a requested level is set up front instead of after open.
        """
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("pyserial not installed") from exc

        self.close()
        parity_map = {
            "N": serial.PARITY_NONE,
            "E": serial.PARITY_EVEN,
            "O": serial.PARITY_ODD,
        }
        flow = str(flow_control or "none").lower()
        settings = {
            "port": port,
            "baudrate": int(baudrate),
            "bytesize": int(bytesize),
            "parity": parity.upper(),
            "stopbits": float(stopbits),
            "flow_control": flow,
            "dtr": dtr,
            "rts": rts,
        }
        ser = serial.Serial()
        ser.port = port
        ser.baudrate = int(baudrate)
        ser.bytesize = int(bytesize)
        ser.parity = parity_map.get(parity.upper(), serial.PARITY_NONE)
        ser.stopbits = float(stopbits)
        ser.xonxoff = flow == "software"
        ser.rtscts = flow == "hardware"
        ser.dsrdtr = False
        ser.timeout = 0.05
        ser.write_timeout = 2.0
        for name, level in (("dtr", dtr), ("rts", rts)):
            if level is None:
                continue
            try:
                setattr(ser, name, bool(level))
            except (OSError, ValueError):
                pass
        ser.open()
        self._ser = ser
        self._port = port
        self._settings = settings
        self._epoch += 1
        self._stop.clear()
        self._reader = threading.Thread(
            target=self._read_loop, args=(self._epoch,), daemon=True
        )
        self._reader.start()

    def reconfigure(
        self,
        *,
        baudrate: int | None = None,
        bytesize: int | None = None,
        parity: str | None = None,
        stopbits: float | None = None,
        flow_control: str | None = None,
    ) -> None:
        """Close and reopen the current port with updated line settings."""
        if not self._port:
            raise RuntimeError("serial not open")
        current = dict(self._settings)
        self.open(
            port=self._port,
            baudrate=int(baudrate if baudrate is not None else current.get("baudrate", 115200)),
            bytesize=int(bytesize if bytesize is not None else current.get("bytesize", 8)),
            parity=str(parity if parity is not None else current.get("parity", "N")),
            stopbits=float(stopbits if stopbits is not None else current.get("stopbits", 1)),
            flow_control=str(
                flow_control if flow_control is not None else current.get("flow_control", "none")
            ),
            dtr=current.get("dtr"),
            rts=current.get("rts"),
        )

    def write(self, data: bytes, *, epoch: int | None = None) -> None:
        # Capture the handle first. A late write can never use a replacement port.
        ser = self._ser
        if ser is None or (epoch is not None and epoch != self._epoch):
            raise RuntimeError("serial session closed")
        # Bound each driver write, including low baud rates with hardware flow control.
        chunk = max(1, min(4096, int(ser.baudrate) // 12))
        for start in range(0, len(data), chunk):
            if ser is not self._ser or self._stop.is_set():
                raise RuntimeError("serial session closed")
            piece = data[start : start + chunk]
            written = ser.write(piece)
            if self._transfer_q is not None and self.transfer_tap and written:
                self.transfer_tap("TX", self._port, piece[:written])
            if written != len(piece):
                raise OSError("short serial write")

    def set_baudrate(self, value: int) -> None:
        """Apply a live rate without closing and reopening a possibly reassigned port."""
        if not self.is_open:
            raise RuntimeError("serial not open")
        self._ser.baudrate = value
        self._settings["baudrate"] = value

    def send_break(self, duration: float = 0.25) -> None:
        """Assert the serial BREAK condition briefly (as in minicom Ctrl-A F)."""
        if not self.is_open:
            raise RuntimeError("serial not open")
        self._ser.send_break(duration=max(0.0, float(duration)))

    def set_dtr(self, on: bool) -> bool:
        return self._set_modem_line("dtr", on)

    def set_rts(self, on: bool) -> bool:
        return self._set_modem_line("rts", on)

    def _set_modem_line(self, name: str, on: bool) -> bool:
        """Best effort: ptys, many BT SPP and some CDC drivers reject modem-line ioctls."""
        if not self.is_open:
            return False
        try:
            setattr(self._ser, name, bool(on))
        except (OSError, ValueError) as exc:  # SerialException is an OSError
            log.info("serial %s not supported on %s: %s", name.upper(), self._port, exc)
            return False
        self._settings[name] = bool(on)
        return True

    @property
    def settings(self) -> dict[str, Any]:
        """Line settings of the open port (empty before the first open)."""
        return dict(self._settings)

    def close(self) -> None:
        self._stop.set()
        self._epoch += 1
        if self._ser is not None:
            try:
                self._ser.cancel_write()
            except (AttributeError, OSError, NotImplementedError):
                pass
        reader, self._reader = self._reader, None
        if reader is not None and reader.is_alive():
            reader.join(timeout=1.0)
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        # Keep last port/settings for reconnect / reconfigure callers.

    def _read_loop(self, epoch: int) -> None:
        while not self._stop.is_set() and epoch == self._epoch:
            ser = self._ser
            if ser is None:
                break
            try:
                if ser.in_waiting:
                    data = ser.read(ser.in_waiting)
                else:
                    data = ser.read(1)
                if not data:
                    continue
                # Pick up what arrived with the first byte so one burst is one callback.
                waiting = ser.in_waiting
                if waiting:
                    data += ser.read(waiting)
                if epoch != self._epoch:
                    break
                q = self._transfer_q
                if q is not None:
                    if self.transfer_tap:
                        self.transfer_tap("RX", self._port, data)
                    q.put(data)
                    continue
                if self._on_rx:
                    self._on_rx(data)
            except Exception as exc:  # noqa: BLE001
                if not self._stop.is_set() and epoch == self._epoch and self._on_error:
                    try:
                        self._on_error(str(exc))
                    except RuntimeError:
                        # The Qt receiver was destroyed while this thread was still reading.
                        pass
                break
