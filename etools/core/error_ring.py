"""Recent warnings and errors as structured records an agent can reason about."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Signature:
    """A known failure pattern and what it usually means."""

    category: str
    pattern: re.Pattern[str]
    meaning: str
    suggestion: str


def _sig(category: str, pattern: str, meaning: str, suggestion: str) -> Signature:
    return Signature(category, re.compile(pattern, re.IGNORECASE), meaning, suggestion)


#: Ordered: the first match wins.
SIGNATURES: tuple[Signature, ...] = (
    _sig(
        "target_absent",
        r"no (ap|access port)|failed to get idcode|target (is )?not (found|responding)|"
        r"dp (read|write) .*fault|swd.*(fault|wait)|stlink error \(\d+\)|no device .*detected|"
        r"cannot (find|connect).*(target|device)",
        "The probe is there but the chip does not answer on the debug port.",
        "Check the SWD/JTAG wiring, target power and VREF, and the NRST/BOOT0 lines. Try "
        "connect_mode=under-reset, a lower frequency_khz, and release DTR/RTS "
        "(serial_set_lines dtr=false rts=false) if a serial port is open.",
    ),
    _sig(
        "usb_busy",
        r"libusb|usb.*(busy|access|timeout|error)|device or resource busy|"
        r"could not claim|resource busy|errno 16|access denied",
        "The USB handle of the probe is held by another process or was not released.",
        "Close other debug tools (IDE debug session, STM32CubeProgrammer, OpenOCD), replug the "
        "probe, and retry probe_connect. ETools retries transient USB errors by itself.",
    ),
    _sig(
        "probe_missing",
        r"no (available )?(debug )?probe|probe .*not found|no (stlink|jlink|cmsis-dap)",
        "No debug probe was enumerated.",
        "Check the USB cable and driver (WinUSB/libusb), then use probe_list.",
    ),
    _sig(
        "permission",
        r"permission denied|operation not permitted|eacces|udev",
        "The OS refuses access to the device.",
        "On Linux install the probe's udev rules and add the user to dialout/plugdev; on "
        "Windows install the WinUSB driver.",
    ),
    _sig(
        "serial_busy",
        r"could not open port|port is already open|serial.*(busy|in use)|"
        r"(com\d+|/dev/tty\w+).*(access|denied|busy)",
        "The serial port is open elsewhere or unavailable.",
        "Close the other program using the port, or pick a different port (serial_list_ports).",
    ),
    _sig(
        "timeout",
        r"time(d)? ?out|did not respond|no response",
        "An operation waited for the device and nothing came back.",
        "Check baud rate / wiring / target state; run the target (probe_resume) if a halted "
        "core cannot answer.",
    ),
    _sig(
        "flash_algo",
        r"flash (algo|algorithm)|flm|erase failed|program failed|verify (failed|mismatch)|"
        r"write protect",
        "A flash operation failed.",
        "Check read protection with option_bytes_read, the selected target name, and that the "
        "image fits the flash.",
    ),
    _sig(
        "read_protection",
        r"read.?out protection|rdp|protected",
        "The chip is read-protected.",
        "Read protection blocks memory access; it has to be lifted (this erases the flash) by "
        "the user.",
    ),
    _sig(
        "network",
        r"connection (refused|reset|aborted)|network is unreachable|no route|host unreachable|"
        r"name or service not known",
        "A network peer refused or could not be reached.",
        "Check the address, port, firewall and that the server side is listening.",
    ),
    _sig(
        "lua",
        r"lua|script",
        "A Lua script failed.",
        "Use script_check for syntax and read the line number in the error message.",
    ),
)


def classify(text: str) -> Signature | None:
    for signature in SIGNATURES:
        if signature.pattern.search(text):
            return signature
    return None


@dataclass
class ErrorRecord:
    time: float
    level: str
    logger: str
    message: str
    exception: str = ""
    category: str = ""
    meaning: str = ""
    suggestion: str = ""
    seq: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "seq": self.seq,
            "time": time.strftime("%H:%M:%S", time.localtime(self.time)),
            "age_s": round(max(0.0, time.time() - self.time), 1),
            "level": self.level,
            "logger": self.logger,
            "message": self.message,
        }
        if self.exception:
            out["exception"] = self.exception
        if self.category:
            out["category"] = self.category
            out["meaning"] = self.meaning
            out["suggestion"] = self.suggestion
        return out


class ErrorRing(logging.Handler):
    """A ``logging`` handler that keeps the newest WARNING+ records of ETools."""

    def __init__(self, capacity: int = 300, level: int = logging.WARNING) -> None:
        super().__init__(level)
        self._items: deque[ErrorRecord] = deque(maxlen=capacity)
        self._guard = threading.Lock()
        self._seq = 0

    def emit(self, record: logging.LogRecord) -> None:
        if not record.name.startswith("etools"):
            return
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            message = str(record.msg)
        exception = ""
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            exception = f"{type(exc).__name__}: {exc}"
        signature = classify(f"{message} {exception}")
        with self._guard:
            self._seq += 1
            self._items.append(
                ErrorRecord(
                    time=record.created,
                    level=record.levelname,
                    logger=record.name.removeprefix("etools."),
                    message=message,
                    exception=exception,
                    category=signature.category if signature else "",
                    meaning=signature.meaning if signature else "",
                    suggestion=signature.suggestion if signature else "",
                    seq=self._seq,
                )
            )

    def recent(
        self,
        limit: int = 30,
        *,
        min_level: str = "WARNING",
        after_seq: int = 0,
        category: str = "",
        within_s: float = 0.0,
    ) -> list[ErrorRecord]:
        floor = logging.getLevelName(min_level.upper())
        floor = floor if isinstance(floor, int) else logging.WARNING
        now = time.time()
        with self._guard:
            items = list(self._items)
        picked = [
            item
            for item in items
            if item.seq > after_seq
            and logging.getLevelName(item.level) >= floor
            and (not category or item.category == category)
            and (not within_s or now - item.time <= within_s)
        ]
        return picked[-max(1, int(limit)) :]

    @property
    def last_seq(self) -> int:
        with self._guard:
            return self._seq

    def clear(self) -> None:
        with self._guard:
            self._items.clear()
