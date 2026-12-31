"""Owns the MCP server, its settings and its tools for the running window."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from etools import __version__
from etools import config as app_config
from etools.core.capture_buffer import KIND_RX, CaptureBuffer
from etools.core.error_ring import ErrorRing
from etools.core.mcp_jobs import JobManager
from etools.core.mcp_paths import PathPolicy
from etools.core.mcp_server import (
    ACCESS_CONTROL,
    ACCESS_DANGEROUS,
    ACCESS_READ,
    CallRecord,
    McpHttpServer,
    McpProtocol,
    McpTool,
)
from etools.core.mcp_settings import McpSettings, load_token, new_token, token_path
from etools.logger import get_logger
from etools.ui.mcp_tools import INSTRUCTIONS, McpContext, build_registry
from etools.ui.tools.script_bridges import _QueueBridge

log = get_logger("ui.mcp")


def output_dir() -> Path:
    """Where tools put files they create and agents may read from."""
    return app_config.get_config_dir() / "mcp_files"


class McpService(QObject):
    """MCP server lifecycle plus the activity feed shown on the MCP page."""

    state_changed = Signal()
    activity = Signal(object)

    def __init__(self, window: Any) -> None:
        super().__init__(window)
        self.settings = McpSettings.load()
        self.last_error = ""
        self.rtt_capture = CaptureBuffer()
        self.swo_capture = CaptureBuffer()

        pump = _QueueBridge()
        pump.install(window)
        self.errors = ErrorRing()
        logging.getLogger().addHandler(self.errors)
        self.jobs = JobManager()
        self._ctx: McpContext
        paths = PathPolicy(
            output_dir(),
            extra_dirs=lambda: list(self.settings.extra_dirs),
            sibling_of=self._selected_files,
        )
        self._ctx = McpContext(
            window,
            pump,
            {"rtt": self.rtt_capture, "swo": self.swo_capture},
            lambda: self.settings.require_token and self.settings.allow_control,
            dangerous_allowed=lambda: self.settings.allow_control and self.settings.allow_dangerous,
            paths=paths,
            jobs=self.jobs,
            errors=self.errors,
        )
        from etools.ui.plan_runner import PlanRunner

        self.plans = self._ctx.plans = PlanRunner(self._ctx)
        self.registry = build_registry(self._ctx)
        self._protocol = McpProtocol(
            self.registry,
            version=__version__,
            instructions=INSTRUCTIONS,
            authorize=self._authorize,
            on_call=self._on_call,
        )
        self.sessions = self._ctx.sessions
        self._protocol.resolve_session = self.sessions.resolve
        window.activity.serial_closed.connect(self._serial_closed)
        self._server = McpHttpServer(self._protocol)
        self._window = window
        self._tap_probe_streams(window)

    @property
    def context(self) -> McpContext:
        return self._ctx

    def _serial_closed(self, source):
        if self.sessions.revoke_source(source):
            self.state_changed.emit()

    def _selected_files(self) -> list[str]:
        """Files the user picked in the UI (the Program tool's firmware)."""
        panel = getattr(self._window, "flash_panel", None)
        if panel is None:
            return []
        try:
            return [str(self._ctx.gui(panel.firmware_path) or "")]
        except Exception:  # noqa: BLE001
            return []

    def _on_call(self, record: CallRecord) -> None:
        tool = self.registry.get(record.tool)
        if record.agent != "main" or (tool is not None and tool.access != ACCESS_READ):
            log.info(
                "MCP agent=%s %s call %s ok=%s ms=%s",
                record.agent,
                tool.access if tool else "unknown",
                record.tool,
                record.ok,
                record.ms,
            )
        self.activity.emit(record)

    # -- permissions ----------------------------------------------------

    def _authorize(self, tool: McpTool) -> str:
        if tool.access != ACCESS_READ and not self.settings.require_token:
            return (
                f"'{tool.name}' changes things, and the access token is switched off, so "
                "any local process could call it. Ask the user to turn 'Require access token' "
                "back on."
            )
        if tool.access in (ACCESS_CONTROL, ACCESS_DANGEROUS) and not self.settings.allow_control:
            return (
                f"'{tool.name}' needs control permission, which is off. "
                "Ask the user to enable 'Allow control' on the ETools MCP page."
            )
        if tool.access == ACCESS_DANGEROUS and not self.settings.allow_dangerous:
            return (
                f"'{tool.name}' is a dangerous operation and 'Allow dangerous operations' is off. "
                "Ask the user to enable it on the ETools MCP page."
            )
        return ""

    # -- probe streams --------------------------------------------------

    def _tap_probe_streams(self, window: Any) -> None:
        for panel_name, buffer in (
            ("rtt_panel", self.rtt_capture),
            ("swo_panel", self.swo_capture),
        ):
            panel = getattr(window, panel_name, None)
            signal = getattr(panel, "data_received", None)
            if signal is None:
                continue

            def tap(channel: int, data: bytes, buf: CaptureBuffer = buffer) -> None:
                buf.add(KIND_RX, data, peer=f"ch{channel}")

            signal.connect(tap)

    # -- lifecycle ------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._server.running

    @property
    def url(self) -> str:
        return self._server.url() if self._server.running else self._planned_url()

    def _planned_url(self) -> str:
        return f"http://127.0.0.1:{self.settings.port}/mcp"

    @property
    def token(self) -> str:
        return load_token() if self.settings.require_token else ""

    def start(self) -> bool:
        """Start listening. On failure ``last_error`` explains why."""
        if self._server.running:
            return True
        try:
            self._server.start(self.settings.port, self.token)
        except OSError as exc:
            self.last_error = str(exc)
            log.warning("MCP server could not start: %s", exc)
            self.state_changed.emit()
            return False
        self.last_error = ""
        self.state_changed.emit()
        return True

    def _cancel_plans(self):
        for job in self.jobs.running():
            if job.kind == "lua_plan":
                self.jobs.cancel(job.id)

    def stop(self) -> None:
        self._cancel_plans()
        self._server.stop()
        self.state_changed.emit()

    def restart_if_running(self) -> None:
        if self._server.running:
            self.stop()
            self.start()

    def regenerate_token(self) -> str:
        self.sessions.revoke()
        token = new_token()
        self.restart_if_running()
        self.state_changed.emit()
        return token

    def shutdown(self) -> None:
        self.sessions.revoke()
        self._cancel_plans()
        self._server.stop()
        logging.getLogger().removeHandler(self.errors)

    def apply_settings(self, settings: McpSettings) -> None:
        if not settings.require_token:
            self.sessions.revoke()
        if not settings.require_token or not settings.allow_control:
            self._cancel_plans()
        self.settings = settings
        settings.save()
        self.state_changed.emit()

    def tools(self) -> list[McpTool]:
        return self.registry.all()


__all__ = ["CallRecord", "McpService", "McpSettings", "load_token", "new_token", "token_path"]
