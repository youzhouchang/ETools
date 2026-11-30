"""MCP tools for the Lua scripts: list, read, check, save, run and stop."""

from __future__ import annotations

import hashlib
import threading
from collections import deque
from collections.abc import Callable
from typing import Any

from etools.core import script_store
from etools.core.lua_host import LuaError, LuaHost
from etools.core.mcp_server import ACCESS_CONTROL, ToolError
from etools.ui.mcp_common import McpContext
from etools.ui.script_service import script_service

Adder = Callable[..., None]

MAX_SOURCE_BYTES = 200 * 1024
MAX_OUTPUT_CHARS = 64 * 1024
_DEFAULT_TIMEOUT_S = 30.0
_MAX_TIMEOUT_S = 600.0


class _Recorder:
    """Collects the script's log lines and its final result (thread safe)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._lines: deque[str] = deque(maxlen=2000)
        self.finished: tuple[bool, str] | None = None

    def start(self) -> None:
        with self._lock:
            self._lines.clear()
            self.finished = None

    def log(self, line: str) -> None:
        with self._lock:
            self._lines.append(str(line))

    def done(self, ok: bool, message: str) -> None:
        with self._lock:
            self.finished = (bool(ok), str(message))

    def output(self) -> tuple[str, bool]:
        with self._lock:
            text = "\n".join(self._lines)
        if len(text) > MAX_OUTPUT_CHARS:
            return text[-MAX_OUTPUT_CHARS:], True
        return text, False


def register(ctx: McpContext, add: Adder) -> None:
    service = script_service()
    recorder = _Recorder()
    service.log.connect(recorder.log)
    service.done.connect(recorder.done)

    def load(args: dict[str, Any]) -> tuple[str, str]:
        """``(label, source)`` from ``name`` or ``source``."""
        if args.get("source"):
            source = str(args["source"])
            label = "inline"
        elif args.get("name"):
            label = str(args["name"])
            try:
                source = script_store.load_script(label)
            except ValueError as exc:
                raise ToolError(str(exc)) from exc
            except OSError as exc:
                raise ToolError(f"cannot read script '{label}': {exc}") from exc
        else:
            raise ToolError("give name (a saved script) or source (Lua code)")
        if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise ToolError(f"script is larger than {MAX_SOURCE_BYTES // 1024} KiB")
        return label, source

    def script_list(_args: dict[str, Any]) -> dict[str, Any]:
        return {"scripts": script_store.list_scripts()}

    add("script_list", "Names of the Lua scripts saved in ETools.", script_list)

    def script_read(args: dict[str, Any]) -> dict[str, Any]:
        label, source = load({"name": args["name"]})
        return {"name": label, "source": source, "bytes": len(source.encode("utf-8"))}

    add(
        "script_read",
        "Read a saved Lua script.",
        script_read,
        {"name": {"type": "string"}},
        ("name",),
    )

    def script_check(args: dict[str, Any]) -> dict[str, Any]:
        _label, source = load(args)
        try:
            error = LuaHost.check_syntax(source)
        except LuaError as exc:
            raise ToolError(str(exc)) from exc
        return {"ok": not error, "error": error}

    add(
        "script_check",
        "Compile a Lua script (saved, or source given inline) without running it and report "
        "syntax errors with their line numbers. Safe: nothing executes.",
        script_check,
        {"name": {"type": "string"}, "source": {"type": "string"}},
    )

    def script_save(args: dict[str, Any]) -> dict[str, Any]:
        name = str(args["name"])
        source = str(args["source"])
        if len(source.encode("utf-8")) > MAX_SOURCE_BYTES:
            raise ToolError(f"script is larger than {MAX_SOURCE_BYTES // 1024} KiB")
        try:
            path = script_store.script_path(name)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        if path.exists() and not args.get("overwrite", False):
            raise ToolError(
                f"script '{name}' already exists; pass overwrite=true to replace it "
                "(the user's version is lost), or choose another name"
            )
        script_store.save_script(name, source)
        reload = getattr(ctx.window.script_page, "reload_files", None)
        if reload is not None:
            ctx.gui(reload)
        return {"saved": path.stem, "bytes": len(source.encode("utf-8"))}

    add(
        "script_save",
        "Save a Lua script in ETools so the user sees it in the Script tool. Refuses to "
        "replace an existing script unless overwrite=true.",
        script_save,
        {
            "name": {"type": "string"},
            "source": {"type": "string"},
            "overwrite": {"type": "boolean"},
        },
        ("name", "source"),
        ACCESS_CONTROL,
    )

    def script_run(args: dict[str, Any]) -> dict[str, Any]:
        label, source = load(args)
        allow_flash = bool(args.get("allow_flash", False))
        if allow_flash:
            ctx.require_dangerous()
            head = source.strip().splitlines()[:6]
            ctx.confirm(
                "mcp.confirm.script_flash",
                [
                    f"script: {label} ({len(source)} chars, "
                    f"sha256 {hashlib.sha256(source.encode()).hexdigest()[:12]})",
                    "It may erase, program and reset the chip.",
                    "",
                    *head,
                ],
            )
        if not service.available():
            raise ToolError("Lua is not available (the lupa package is not installed)")
        try:
            syntax = LuaHost.check_syntax(source)
        except LuaError as exc:
            raise ToolError(str(exc)) from exc
        if syntax:
            raise ToolError(f"syntax error: {syntax}")
        timeout = min(max(float(args.get("timeout_s", _DEFAULT_TIMEOUT_S)), 1.0), _MAX_TIMEOUT_S)
        if ctx.gui(lambda: bool(service.running)):
            raise ToolError("a script is already running; use script_stop first")
        recorder.start()
        try:
            ctx.gui(lambda: service.run_source(source, flash_writes=allow_flash))
        except LuaError as exc:
            raise ToolError(str(exc)) from exc
        finished = service.host.wait(timeout)
        timed_out = not finished
        if timed_out:
            service.stop()
            service.host.wait(3.0)
        # Signals may be delivered through the GUI event loop; let them arrive.
        ctx.wait(lambda: recorder.finished is not None, 2.0, 0.05)
        output, truncated = recorder.output()
        ok, message = recorder.finished or (False, "still running")
        out: dict[str, Any] = {
            "script": label,
            "ok": ok and not timed_out,
            "message": message,
            "timed_out": timed_out,
            "output": output,
            "flash_writes": allow_flash,
        }
        if truncated:
            out["output_truncated"] = True
        if timed_out:
            out["note"] = f"stopped after {timeout:g} s; raise timeout_s if it needs longer"
        return out

    add(
        "script_run",
        "Run a Lua script (saved by name, or inline source) and return its output. Scripts "
        "use the ETools Lua API (etools.serial, etools.net, etools.can, ...). By default "
        "etools.flash can only read memory; allow_flash=true needs the dangerous permission "
        "plus the user's confirmation. The script is stopped after timeout_s.",
        script_run,
        {
            "name": {"type": "string"},
            "source": {"type": "string"},
            "timeout_s": {"type": "number", "description": "Default 30, max 600."},
            "allow_flash": {"type": "boolean"},
        },
        access=ACCESS_CONTROL,
    )

    def script_stop(_args: dict[str, Any]) -> dict[str, Any]:
        was = bool(ctx.gui(lambda: service.running))
        service.stop()
        return {"was_running": was}

    add(
        "script_stop",
        "Ask the running Lua script to stop (also interrupts busy loops).",
        script_stop,
        access=ACCESS_CONTROL,
    )

    def script_status(_args: dict[str, Any]) -> dict[str, Any]:
        output, truncated = recorder.output()
        finished = recorder.finished
        return {
            "available": bool(service.available()),
            "running": bool(ctx.gui(lambda: service.running)),
            "last_result": None
            if finished is None
            else {"ok": finished[0], "message": finished[1]},
            "output": output,
            "output_truncated": truncated,
        }

    add(
        "script_status",
        "Whether a Lua script is running, plus the output and result of the latest run.",
        script_status,
    )
