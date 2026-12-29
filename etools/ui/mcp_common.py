"""Shared plumbing of the MCP tool modules: context, permissions, small helpers."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

from etools.core.capture_buffer import KIND_RX, CaptureBuffer
from etools.core.mcp_jobs import FAILED, JobManager
from etools.core.mcp_paths import PathPolicy
from etools.core.mcp_server import ToolError
from etools.core.mcp_sessions import Sessions, current_agent
from etools.core.probe_io import PROBE_LOCK
from etools.i18n import tr

#: Links backed by a TrafficView capture, plus the probe streams.
SERIAL_SOURCES = ("serial", *(f"serial{i}" for i in range(2, 9)))
TRAFFIC_SOURCES = (*SERIAL_SOURCES, "ethernet", "mqtt", "can", "rtt", "swo")
LINK_SOURCES = (*SERIAL_SOURCES, "ethernet", "mqtt", "can", "terminal")
PAGE_ATTR = {
    "serial": "serial_page",
    "ethernet": "ethernet_page",
    "mqtt": "mqtt_page",
    "can": "can_page",
    "terminal": "terminal_page",
}

MAX_SEND_BYTES = 64 * 1024
MAX_MEMORY_READ = 8 * 1024
IPV4 = re.compile(r"^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$")

#: How long a confirmation dialog waits for the user before the call is refused.
CONFIRM_TIMEOUT_S = 120.0

ConfirmHook = Callable[[str, list[str]], bool]


class McpContext:
    """What tool handlers need from the running application."""

    def __init__(
        self,
        window: Any,
        pump: Any,
        capture: dict[str, CaptureBuffer],
        control_allowed: Callable[[], bool],
        *,
        dangerous_allowed: Callable[[], bool] = lambda: False,
        paths: PathPolicy | None = None,
        jobs: JobManager | None = None,
        errors: Any = None,
    ) -> None:
        self.sessions = Sessions()
        self.window = window
        self.pump = pump
        self._capture = capture
        self._control_allowed = control_allowed
        self._dangerous_allowed = dangerous_allowed
        self.paths = paths
        self.jobs = jobs or JobManager()
        self.errors = errors
        #: Tests replace this to answer confirmation dialogs without a user.
        self.confirm_hook: ConfirmHook | None = None

    # -- threading ------------------------------------------------------

    def gui(self, fn: Callable[[], Any], timeout: float = 30.0) -> Any:
        """Run *fn* on the GUI thread and return its result."""
        try:
            return self.pump.submit(fn, timeout)
        except TimeoutError as exc:
            raise ToolError(
                "ETools window did not respond in time (check device state before retrying)"
            ) from exc

    def serial_write(self, page, data: bytes) -> int:
        """Only the MCP worker waits for driver completion and GUI capture."""
        actor = current_agent.get()

        def submit():
            self.require_control()
            if actor:
                self.sessions.validate(actor, page.connection_key())
            future = page.enqueue_write(data)
            if future is not None:
                self.sessions.track_write(page.tool_id, future)
            return future

        future = self.gui(submit)
        if future is None:
            raise ToolError("serial port is not open, busy or TX queue full")
        try:
            return future.result(timeout=30)
        except TimeoutError as exc:
            raise ToolError("serial write still pending; check status before retrying") from exc
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc

    def wait(self, ready: Callable[[], bool], timeout: float, interval: float = 0.1) -> bool:
        """Poll *ready* on the GUI thread until it is true or *timeout* passes."""
        deadline = time.monotonic() + timeout
        while True:
            if self.gui(ready):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)

    @contextmanager
    def probe_lock(self, timeout: float = 5.0):
        """Hold the shared probe lock, or fail clearly if another job keeps it."""
        if not PROBE_LOCK.acquire(timeout=timeout):
            raise ToolError("the debug probe is busy with another operation; try again shortly")
        try:
            yield
        finally:
            PROBE_LOCK.release()

    # -- permissions and lookups ----------------------------------------

    def require_control(self) -> None:
        if not self._control_allowed():
            raise ToolError(
                "control tools are disabled. Ask the user to enable 'Allow control' "
                "on the ETools MCP page."
            )

    def require_dangerous(self) -> None:
        self.require_control()
        if not self._dangerous_allowed():
            raise ToolError(
                "dangerous tools (erase, program, option bytes) are disabled. Ask the user to "
                "enable 'Allow dangerous operations' on the ETools MCP page."
            )

    def page(self, source: str) -> Any:
        if source in SERIAL_SOURCES[1:]:
            page = self.window.activity.pages.get(source)
            if page is None:
                raise ToolError(
                    f"{source} missing. Use get_overview or serial_open with source and port."
                )
            return page
        return getattr(self.window, PAGE_ATTR[source])

    def buffer(self, source: str) -> CaptureBuffer:
        if source in self._capture:
            return self._capture[source]
        view = getattr(self.page(source), "traffic", None)
        buffer = getattr(view, "capture", None)
        if buffer is None:
            raise ToolError(f"no captured traffic for '{source}'")
        return buffer

    def path_policy(self) -> PathPolicy:
        if self.paths is None:
            raise ToolError("file access is not configured")
        return self.paths

    # -- confirmation ---------------------------------------------------

    def confirm(self, title_key: str, details: list[str]) -> None:
        """Ask the user to approve one dangerous call; raises if they decline."""
        title = tr(title_key)
        if self.confirm_hook is not None:
            approved = bool(self.confirm_hook(title_key, details))
        else:
            approved = self._ask_user(title, details)
        if not approved:
            raise ToolError("the user declined the operation in ETools; nothing was changed")

    def _ask_user(self, title: str, details: list[str]) -> bool:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QMessageBox

        state: dict[str, Any] = {}
        done = threading.Event()

        def show() -> None:
            box = QMessageBox(self.window)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle(title)
            box.setText(tr("mcp.confirm.head"))
            box.setInformativeText("\n".join(details))
            allow = box.addButton(tr("mcp.confirm.allow"), QMessageBox.ButtonRole.AcceptRole)
            deny = box.addButton(tr("mcp.confirm.deny"), QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(deny)
            box.setEscapeButton(deny)
            box.setWindowModality(Qt.WindowModality.ApplicationModal)

            def finished(_result: int) -> None:
                state["ok"] = box.clickedButton() is allow
                done.set()

            box.finished.connect(finished)
            state["box"] = box
            box.open()
            box.raise_()
            box.activateWindow()

        self.gui(show)
        if not done.wait(CONFIRM_TIMEOUT_S):
            self.gui(lambda: state["box"].close() if "box" in state else None)
            done.wait(2.0)
            raise ToolError(
                f"the user did not answer the confirmation within {int(CONFIRM_TIMEOUT_S)} s"
            )
        return bool(state.get("ok"))

    # -- jobs -----------------------------------------------------------

    def run_job(
        self,
        kind: str,
        label: str,
        fn: Callable[[Any], Any],
        args: dict[str, Any],
        *,
        exclusive: bool = False,
        wait_s: float = 60.0,
    ) -> dict[str, Any]:
        """Run *fn* as a job. Waits up to *wait_s*; past that the job id is returned."""
        job = self.jobs.start(kind, label, fn, exclusive=exclusive)
        if args.get("async"):
            return job.snapshot()
        if self.jobs.wait(job, wait_s):
            if job.state == FAILED:
                raise ToolError(job.error)
            return job.snapshot()
        snap = job.snapshot()
        snap["note"] = f"still running; poll job_status with job_id={job.id}"
        return snap


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def to_int(value: Any, name: str) -> int:
    """Accept 123, "123" and "0x7B"."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(str(value).strip(), 0)
    except ValueError as exc:
        raise ToolError(f"'{name}' must be an integer (decimal or 0x hex), got {value!r}") from exc


def payload(args: dict[str, Any], *, default_ending: str = "none") -> bytes:
    from etools.ui.tools.link_controller import LinkController

    mode = args.get("mode", "text")
    try:
        data = LinkController.encode_payload(
            str(args["data"]),
            mode="hex" if mode == "hex" else "ascii",
            encoding=str(args.get("encoding", "utf-8")),
            ending=str(args.get("line_ending", default_ending)),
        )
    except (ValueError, LookupError) as exc:
        raise ToolError(f"cannot encode data: {exc}") from exc
    if not data:
        raise ToolError("nothing to send (empty data)")
    if len(data) > MAX_SEND_BYTES:
        raise ToolError(f"payload too large ({len(data)} bytes, limit {MAX_SEND_BYTES})")
    return data


def hexdump(address: int, data: bytes) -> str:
    rows = []
    for off in range(0, len(data), 16):
        chunk = data[off : off + 16]
        hexes = " ".join(f"{b:02X}" for b in chunk)
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        rows.append(f"0x{address + off:08X}  {hexes:<47}  {text}")
    return "\n".join(rows)


def require_session(window: Any) -> None:
    if not window.driver.connected:
        raise ToolError("no probe session; call probe_connect first")


def target_name(window: Any) -> str:
    """pyOCD target name of the open session ("" when unknown)."""
    info = window.driver.target_info
    name = str(getattr(info, "target_override", "") or "")
    if not name:
        details = window.driver.details
        name = str(getattr(details, "target_name", "") or "")
    return name


def hex_bytes(text: str, name: str = "data") -> bytes:
    """Parse ``"01 02 0xAB"``-style hex text."""
    from etools.core.hextext import parse_hex_input

    try:
        return parse_hex_input(str(text))
    except ValueError as exc:
        raise ToolError(f"'{name}' is not valid hex: {exc}") from exc


def collect_rx(
    ctx: McpContext,
    source: str,
    after_seq: int,
    *,
    complete: Callable[[bytes], bool] | None = None,
    timeout_s: float = 2.0,
    idle_s: float = 0.0,
    max_bytes: int = 64 * 1024,
    peer: str | None = None,
) -> tuple[bytes, int, str]:
    """Gather RX bytes that arrive after *after_seq*.

    Stops when ``complete(bytes)`` is true, after *idle_s* of silence once something
    arrived, at *max_bytes*, or at the timeout. Returns ``(data, last_seq, reason)``.
    """
    buf = ctx.buffer(source)
    deadline = time.monotonic() + timeout_s
    data = bytearray()
    cursor = after_seq
    last_rx = 0.0
    while True:
        records, lost = buf.read(cursor, 1000, [KIND_RX])
        if lost:
            raise ToolError(
                "Capture overflow after transmission. Check device state before retrying."
            )
        if records:
            for record in records:
                cursor = record.seq
                if peer is None or record.peer == peer:
                    data.extend(record.data)
            last_rx = time.monotonic()
        if complete is not None and data and complete(bytes(data)):
            return bytes(data), cursor, "complete"
        if len(data) >= max_bytes:
            return bytes(data[:max_bytes]), cursor, "max_bytes"
        now = time.monotonic()
        if idle_s and data and now - last_rx >= idle_s:
            return bytes(data), cursor, "idle"
        if now >= deadline:
            return bytes(data), cursor, "timeout"
        time.sleep(0.02)


def selected_firmware(ctx: McpContext) -> str:
    """Firmware path currently chosen in the Program tool ("" when none)."""
    panel = getattr(ctx.window, "flash_panel", None)
    if panel is None:
        return ""
    return str(ctx.gui(panel.firmware_path) or "").strip()


def resolve_elf(ctx: McpContext, args: dict[str, Any], *, required: bool = True):
    """The ELF named by ``elf_path``, else the Program tool's firmware when it is an ELF."""
    from pathlib import Path

    raw = str(args.get("elf_path") or "").strip()
    if not raw:
        chosen = selected_firmware(ctx)
        if chosen and Path(chosen).suffix.lower() in (".elf", ".axf", ".out"):
            raw = chosen
    if not raw:
        if required:
            raise ToolError(
                "no ELF file: pass elf_path (an .elf/.axf in a folder agents may read, see "
                "get_file_roots) or pick an ELF as the firmware in the Program tool"
            )
        return None
    return ctx.path_policy().resolve_input(raw, "elf")
