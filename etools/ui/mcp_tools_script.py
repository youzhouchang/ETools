"""MCP tools for the Lua scripts: list, read, check, save, run and stop."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from typing import Any

from etools.core import script_store
from etools.core.lua_host import LuaError, LuaHost
from etools.core.mcp_server import ACCESS_CONTROL, ToolError
from etools.ui.mcp_common import McpContext
from etools.ui.script_service import script_service

Adder = Callable[..., None]

MAX_SOURCE_BYTES = 200 * 1024
_DEFAULT_TIMEOUT_S = 30.0
_MAX_TIMEOUT_S = 600.0


def register(ctx: McpContext, add: Adder) -> None:
    service = script_service()
    recorder = ctx.plans.recorder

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

    def script_run(args: dict[str, Any], job=None) -> dict[str, Any]:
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

        def launch():
            ctx.require_control()
            if job and job.cancelled:
                return False
            if service.running:
                raise ToolError("a script is already running; use script_stop first")
            recorder.start()
            service.run_source(source, flash_writes=allow_flash)
            return True

        try:
            if not ctx.gui(launch):
                return None
        except LuaError as exc:
            raise ToolError(str(exc)) from exc
        deadline = time.monotonic() + timeout
        while not (finished := service.host.wait(min(0.1, max(0, deadline - time.monotonic())))):
            if time.monotonic() >= deadline or (
                job and (job.cancelled or not ctx._control_allowed())
            ):
                break
        timed_out = not finished
        if timed_out:
            service.stop()
            service.host.wait()
        output, truncated = recorder.output()
        ok, message = recorder.finished or (False, "still running")
        out: dict[str, Any] = {
            "script": label,
            "ok": ok and not timed_out,
            "message": message,
            "timed_out": timed_out,
            "output": output,
            "flash_writes": allow_flash,
            "tests": recorder.summary(),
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

    def plan(args):
        from etools.core.bench_plan import prepare

        def resolve():
            ctx.require_control()
            return ctx.plans.resolve(args)

        config = ctx.gui(resolve)
        try:
            cases = prepare(config)
        except (ValueError, OSError, LuaError) as exc:
            raise ToolError(str(exc)) from exc

        def launch():
            ctx.require_control()
            if ctx.plans.resolve(args) != config:
                raise ToolError("Suite changed during preflight")
            return ctx.plans.start(config, cases, remote=True, name=args.get("suite", ""))

        return ctx.gui(launch)

    def list_suites(args):
        if "suite" in args:
            plan = ctx.gui(lambda: ctx.plans.resolve(args))
            return {"suite": args["suite"], **plan}
        return ctx.gui(
            lambda: {
                "suites": [
                    {
                        "name": name,
                        "cases": len(p["cases"]),
                        "repeat": p.get("repeat", 1),
                        "timeout_s": p.get("timeout_s", 10),
                        "fail_fast": p.get("fail_fast", False),
                    }
                    for name, p in ctx.window.activity.suites.items()
                ],
                "groups": dict(ctx.window.activity.groups),
            }
        )

    add(
        "bench_list",
        "List saved test_plan suites and serial slot groups. Pass suite to inspect saved "
        "script names, order and expectations before running.",
        list_suites,
        {"suite": {"type": "string"}},
    )

    def report(args):
        return ctx.gui(lambda: ctx.plans.page(args))

    add(
        "test_report",
        "Page through the latest suite results, including assertion counts and "
        "timeline sequence ranges. Pass job_id to guard against a newer run.",
        report,
        {"job_id": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
    )

    add(
        "test_plan",
        "Run prechecked Lua cases sequentially, with optional literal output expectations. "
        "Repeat for stability testing. Poll job_status, cancel with job_cancel. Flash "
        "writes disabled.",
        plan,
        {
            "suite": {
                "type": "string",
                "description": "Saved suite from bench_list instead of cases.",
            },
            "cases": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "source": {"type": "string"},
                        "name": {
                            "type": "string",
                            "description": "Saved script instead of source.",
                        },
                        "label": {"type": "string"},
                        "expect": {"type": "string"},
                    },
                    "oneOf": [{"required": ["source"]}, {"required": ["name"]}],
                    "additionalProperties": False,
                },
            },
            "repeat": {
                "type": "integer",
                "description": "Repeat all tests, up to 1000 runs total.",
            },
            "timeout_s": {"type": "integer"},
            "fail_fast": {"type": "boolean"},
        },
        (),
        ACCESS_CONTROL,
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
