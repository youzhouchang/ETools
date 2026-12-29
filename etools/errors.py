"""Turn operational failures into short, single-line messages.

A refused connection, a missing serial port or a probe that does not answer is an
ordinary outcome of using hardware, not a bug. Those failures are reported as one
readable line (UI status, log file, console) without a traceback; real programming
errors keep their traceback.

This module sits at the top of the package on purpose: ``etools.logger`` imports it,
so it must not import ``etools.core`` (whose ``__init__`` pulls in the logger again).
"""

from __future__ import annotations

import errno
import socket
import sys

_MAX_LEN = 300

# (module, class name) pairs. Only classes whose module is already loaded are used:
# an instance of one of them cannot exist before its module was imported, so the
# lookup never needs to import anything itself.
_EXPECTED_CLASSES: tuple[tuple[str, str], ...] = (
    ("serial", "SerialException"),
    ("paramiko", "SSHException"),
    ("pyocd.core.exceptions", "Error"),
    ("http.client", "HTTPException"),
    ("etools.core.mqtt_link", "MqttError"),
    ("etools.core.probe_errors", "ProbeError"),
)


def _expected_types() -> tuple[type[BaseException], ...]:
    found: list[type[BaseException]] = [OSError, EOFError]
    for module, name in _EXPECTED_CLASSES:
        loaded = sys.modules.get(module)
        kind = getattr(loaded, name, None) if loaded is not None else None
        if isinstance(kind, type) and issubclass(kind, BaseException):
            found.append(kind)
    return tuple(found)


def is_expected_error(exc: BaseException) -> bool:
    """True for failures caused by the environment (network, device, probe, file system)."""
    return isinstance(exc, _expected_types())


def describe_error(exc: BaseException) -> str:
    """One readable line for *exc*.

    Expected failures read as plain text (``127.0.0.1:1883 — Connection refused
    (ECONNREFUSED)``); anything else is prefixed with its type so a bug report says what it was.
    """
    if isinstance(exc, OSError) and not isinstance(exc, socket.gaierror):
        text = exc.strerror or str(exc) or type(exc).__name__
        if isinstance(text, bytes):  # libusb can return a raw C error string.
            text = text.decode(errors="replace")
        code = errno.errorcode.get(exc.errno) if isinstance(exc.errno, int) else None
        if code and code not in text:
            text = f"{text} ({code})"
    else:
        text = str(exc).strip() or type(exc).__name__
        if not is_expected_error(exc):
            text = f"{type(exc).__name__}: {text}"
    text = " ".join(text.split())
    return text if len(text) <= _MAX_LEN else text[: _MAX_LEN - 1] + "…"


def open_tcp(host: str, port: int, timeout: float) -> socket.socket:
    """``socket.create_connection`` whose failure names the endpoint."""
    try:
        return socket.create_connection((host, int(port)), timeout=timeout)
    except OSError as exc:
        if exc.errno is None:
            raise
        raise OSError(exc.errno, f"{host}:{int(port)} — {exc.strerror or exc}") from exc
