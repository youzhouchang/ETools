"""MCP tools that change the target or a remote device for good.

Every tool here needs the user's "Allow control" and "Allow dangerous operations"
switches, and every call is confirmed by the user in a dialog that shows exactly what
will happen. Long operations run as exclusive jobs.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from typing import Any

from etools.core.file_xfer import PROTO_RAW, PROTO_XMODEM, PROTO_YMODEM, PROTO_ZMODEM
from etools.core.mcp_server import ACCESS_DANGEROUS, ToolError
from etools.core.mem_policy import region_for, regions_of
from etools.logger import get_logger
from etools.ui.mcp_common import McpContext, require_session, target_name, to_int

log = get_logger("ui.mcp.danger")

Adder = Callable[..., None]

MAX_COMMAND_CHARS = 4000
MAX_COMMAND_OUTPUT = 64 * 1024
_TRANSFER_TIMEOUT_S = 600.0
_PROTOCOLS = (PROTO_YMODEM, PROTO_XMODEM, PROTO_ZMODEM, PROTO_RAW)


def _describe_file(path: Any) -> tuple[bytes, str]:
    data = path.read_bytes()
    return data, hashlib.sha256(data).hexdigest()


def register(ctx: McpContext, add: Adder) -> None:
    window = ctx.window

    def progress_job(job: Any):
        """Forward driver progress to *job*; returns the function that removes the hook."""

        def listener(info: Any) -> None:
            if info.percent >= 0:
                job.update(info.percent, info.message or None)
            elif info.message:
                job.update(None, info.message)

        return window.driver.add_progress_listener(listener)

    def run_probe_job(kind: str, label: str, args: dict[str, Any], operation) -> dict[str, Any]:
        """Run ``operation()`` (a FlashService call) as an exclusive job under the probe lock."""

        def work(job: Any) -> dict[str, Any]:
            remove = progress_job(job)
            try:
                with ctx.probe_lock(timeout=15.0):
                    result = operation()
            finally:
                remove()
            log.info("MCP %s finished: ok=%s %s", kind, result.ok, result.message)
            if not result.ok:
                raise ToolError(result.message or f"{kind} failed")
            return {
                "ok": True,
                "message": result.message,
                "duration_s": round(float(result.duration_s or 0.0), 1),
                "bytes": int(result.bytes_processed or 0),
            }

        return ctx.run_job(kind, label, work, args, exclusive=True, wait_s=90.0)

    # ---- erase ------------------------------------------------------------

    def flash_erase(args: dict[str, Any]) -> dict[str, Any]:
        ctx.require_dangerous()
        require_session(window)
        name = target_name(window) or "unknown target"
        if args.get("chip"):
            details = [f"target: {name}", "ERASE THE WHOLE CHIP: all firmware and data are lost."]
            label = "erase chip"

            def operation():
                return window.service.erase_all()
        else:
            if "address" not in args or "size" not in args:
                raise ToolError("give chip=true, or address and size of the range to erase")
            address = to_int(args["address"], "address")
            size = to_int(args["size"], "size")
            if size < 1:
                raise ToolError("size must be positive")
            regions = regions_of(window.driver.session.target)
            if regions and region_for(regions, address, size, flash=True) is None:
                raise ToolError("the range is not inside one flash region")
            details = [
                f"target: {name}",
                f"erase 0x{address:08X} .. 0x{address + size - 1:08X} ({size} bytes)",
                "Whole flash sectors that touch the range are erased.",
            ]
            label = f"erase 0x{address:08X}+{size}"

            def operation():
                return window.service.erase_range(address, size)

        ctx.confirm("mcp.confirm.erase", details)
        log.warning("MCP erase confirmed by the user: %s", label)
        return run_probe_job("erase", label, args, operation)

    add(
        "flash_erase",
        "Erase flash: the whole chip (chip=true) or the sectors covering address..address+size. "
        "Irreversible. The user confirms in a dialog; the call fails if they decline.",
        flash_erase,
        {
            "chip": {"type": "boolean"},
            "address": {"type": ["integer", "string"]},
            "size": {"type": "integer"},
            "async": {"type": "boolean"},
        },
        access=ACCESS_DANGEROUS,
    )

    # ---- program ----------------------------------------------------------

    def flash_program(args: dict[str, Any]) -> dict[str, Any]:
        ctx.require_dangerous()
        require_session(window)
        path = ctx.path_policy().resolve_input(str(args["path"]), "firmware")
        data, digest = _describe_file(path)
        verify = bool(args.get("verify", True))
        incremental = bool(args.get("incremental", False))
        run_after = bool(args.get("run_after", False))
        details = [
            f"target: {target_name(window) or 'unknown target'}",
            f"file: {path.name} ({len(data)} bytes)",
            f"sha256: {digest[:16]}...",
            f"verify after programming: {'yes' if verify else 'NO'}",
            f"mode: {'incremental (only changed pages)' if incremental else 'erase and program'}",
            "The firmware currently on the chip is overwritten.",
        ]
        ctx.confirm("mcp.confirm.program", details)
        log.warning("MCP program confirmed by the user: %s (%s)", path.name, digest[:12])

        def operation():
            result = window.service.program_file(path, verify=verify, incremental=incremental)
            if result.ok and run_after:
                reset = window.service.reset_target(halt=False)
                if not reset.ok:
                    result.message += f" (reset after programming failed: {reset.message})"
            return result

        out = run_probe_job("program", f"program {path.name}", args, operation)
        out.setdefault("sha256", digest)
        return out

    add(
        "flash_program",
        "Program a firmware file (HEX, ELF, SREC or BIN) into the target and verify it. "
        "Overwrites the running firmware. The file must be in a folder agents may read "
        "(get_file_roots). The user confirms in a dialog showing the file and its hash.",
        flash_program,
        {
            "path": {"type": "string"},
            "verify": {"type": "boolean", "description": "Default true."},
            "incremental": {"type": "boolean", "description": "Skip unchanged pages."},
            "run_after": {"type": "boolean", "description": "Reset the target afterwards."},
            "async": {"type": "boolean"},
        },
        ("path",),
        ACCESS_DANGEROUS,
    )

    # ---- option bytes -----------------------------------------------------

    def option_bytes_write(args: dict[str, Any]) -> dict[str, Any]:
        ctx.require_dangerous()
        require_session(window)
        raw_values = args.get("values") or {}
        if not isinstance(raw_values, dict):
            raise ToolError('values must be an object like {"BOR_LEV": 1}')
        with ctx.probe_lock():
            try:
                snap = window.service.read_option_bytes()
                family = snap.family
                values = {str(k): to_int(v, str(k)) for k, v in raw_values.items()}
                if "rdp_level" in args:
                    level = to_int(args["rdp_level"], "rdp_level")
                    if level not in (0, 1):
                        raise ToolError(
                            "rdp_level must be 0 or 1 (Level 2 is permanent and refused)"
                        )
                    values["RDP"] = family.rdp_l0 if level == 0 else family.rdp_l1
                if not values:
                    raise ToolError("give values (option byte fields) and/or rdp_level")
                outcome = window.driver.option_bytes().plan(snap.regs, values)
            except ToolError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"cannot plan the option byte change: {exc}") from exc
        if not outcome.changes:
            return {"changed": False, "message": "the option bytes already have these values"}
        details = [f"target: {target_name(window) or family.title}", f"family: {family.title}"]
        details += [f"{c.key}: 0x{c.old:X} -> 0x{c.new:X}" for c in outcome.changes]
        if outcome.rdp_action == "unprotect":
            details.append(
                "READ PROTECTION IS LIFTED (RDP back to Level 0): the chip erases its WHOLE "
                "FLASH as part of this."
            )
        elif outcome.rdp_action == "protect":
            details.append(
                "READ PROTECTION IS TURNED ON: debug access to flash and RAM is restricted "
                "until it is lifted again (which erases the flash)."
            )
        details.append(f"The change takes effect after: {outcome.reload}.")
        ctx.confirm("mcp.confirm.option_bytes", details)
        log.warning("MCP option byte write confirmed: %s", details[2:-1])

        def operation():
            return window.service.write_option_bytes(values)

        out = run_probe_job("option_bytes", "write option bytes", args, operation)
        out["changes"] = [{"key": c.key, "old": c.old, "new": c.new} for c in outcome.changes]
        return out

    add(
        "option_bytes_write",
        "Change STM32 option bytes (read protection, BOR, write protection, watchdog, boot "
        "config). Use probe_option_bytes_read first for field names and allowed values. "
        "Lifting read protection erases the whole flash; RDP Level 2 is refused. The user "
        "confirms in a dialog that lists every change.",
        option_bytes_write,
        {
            "values": {"type": "object", "description": "{FIELD_KEY: integer value}"},
            "rdp_level": {"type": "integer", "enum": [0, 1]},
            "async": {"type": "boolean"},
        },
        access=ACCESS_DANGEROUS,
    )

    # ---- serial bootloader transfer --------------------------------------------

    def serial_file_transfer(args: dict[str, Any]) -> dict[str, Any]:
        ctx.require_dangerous()
        page = ctx.page("serial")
        if not ctx.gui(lambda: bool(page.lua_opened())):
            raise ToolError("the serial port is not open")
        protocol = str(args.get("protocol", PROTO_YMODEM)).lower()
        if protocol not in _PROTOCOLS:
            raise ToolError(f"protocol must be one of {', '.join(_PROTOCOLS)}")
        mode = "checksum" if str(args.get("mode", "crc")) == "checksum" else "crc"
        path = ctx.path_policy().resolve_input(str(args["path"]), "transfer")
        data, digest = _describe_file(path)
        port = str(ctx.gui(page.mcp_status).get("port", "?"))
        details = [
            f"serial port: {port}",
            f"file: {path.name} ({len(data)} bytes)",
            f"sha256: {digest[:16]}...",
            f"protocol: {protocol}",
            "The device's bootloader or application receives this file and may flash it.",
        ]
        ctx.confirm("mcp.confirm.transfer", details)
        log.warning("MCP serial transfer confirmed: %s via %s", path.name, protocol)

        def work(job: Any) -> dict[str, Any]:
            finished = threading.Event()
            outcome: dict[str, Any] = {}

            def on_result(ok: bool, message: str) -> None:
                outcome.update(ok=bool(ok), message=str(message))
                finished.set()

            error = ctx.gui(lambda: page.mcp_send_file(path.name, data, protocol, mode, on_result))
            if error:
                raise ToolError(error)
            waited = 0.0
            while not finished.wait(0.5):
                waited += 0.5
                if job.cancelled:
                    ctx.gui(page._cancel_transfer)
                if waited > _TRANSFER_TIMEOUT_S:
                    ctx.gui(page._cancel_transfer)
                    raise ToolError("the transfer timed out")
            if not outcome.get("ok"):
                raise ToolError(f"transfer failed: {outcome.get('message')}")
            return {"ok": True, "message": outcome.get("message", ""), "bytes": len(data)}

        return ctx.run_job(
            "transfer", f"send {path.name}", work, args, exclusive=True, wait_s=120.0
        )

    add(
        "serial_file_transfer",
        "Send a file over the open serial port with YMODEM, XMODEM, ZMODEM or raw (for an "
        "IAP bootloader). The file must be in a folder agents may read (get_file_roots). The "
        "user confirms in a dialog.",
        serial_file_transfer,
        {
            "path": {"type": "string"},
            "protocol": {"type": "string", "enum": list(_PROTOCOLS)},
            "mode": {
                "type": "string",
                "enum": ["crc", "checksum"],
                "description": "XMODEM/YMODEM.",
            },
            "async": {"type": "boolean"},
        },
        ("path",),
        ACCESS_DANGEROUS,
    )

    # ---- SSH --------------------------------------------------------------------

    def ssh_link() -> Any:
        link = ctx.page("terminal").ssh_link
        if not link.is_connected:
            raise ToolError("no SSH session is open in the Terminal tool")
        return link

    def sftp_put(args: dict[str, Any]) -> dict[str, Any]:
        ctx.require_dangerous()
        link = ssh_link()
        path = ctx.path_policy().resolve_input(str(args["local_path"]), "transfer")
        remote = str(args["remote_path"]).strip()
        if not remote or "\n" in remote:
            raise ToolError("remote_path is required")
        data, digest = _describe_file(path)
        ctx.confirm(
            "mcp.confirm.sftp_put",
            [
                f"upload {path.name} ({len(data)} bytes, sha256 {digest[:16]}...)",
                f"to the remote device at: {remote}",
                "An existing remote file with that name is overwritten.",
            ],
        )
        log.warning("MCP sftp upload confirmed: %s -> %s", path.name, remote)

        def work(job: Any) -> dict[str, Any]:
            def progress(done: int, total: int) -> None:
                if job.cancelled:
                    raise ToolError("cancelled")
                if total:
                    job.update(done * 100 // total, f"{done} of {total} bytes")

            try:
                link.sftp_upload(str(path), remote, progress)
            except ToolError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"upload failed: {exc}") from exc
            return {"ok": True, "remote_path": remote, "bytes": len(data)}

        return ctx.run_job("sftp", f"upload {path.name}", work, args, wait_s=60.0)

    add(
        "sftp_put",
        "Upload a local file (from a folder agents may read) to the remote device over the "
        "Terminal tool's SSH session. Overwrites an existing remote file. The user confirms.",
        sftp_put,
        {
            "local_path": {"type": "string"},
            "remote_path": {"type": "string"},
            "async": {"type": "boolean"},
        },
        ("local_path", "remote_path"),
        ACCESS_DANGEROUS,
    )

    def ssh_exec(args: dict[str, Any]) -> dict[str, Any]:
        ctx.require_dangerous()
        link = ssh_link()
        command = str(args["command"]).strip()
        if not command or len(command) > MAX_COMMAND_CHARS:
            raise ToolError(f"command must be 1-{MAX_COMMAND_CHARS} characters")
        timeout = min(max(float(args.get("timeout_s", 30)), 1.0), 300.0)
        ctx.confirm(
            "mcp.confirm.ssh_exec",
            ["run on the remote device:", command, f"(stopped after {timeout:g} s)"],
        )
        log.warning("MCP ssh command confirmed: %s", command)
        page = ctx.page("terminal")
        ctx.gui(lambda: page.mcp_note(f"$ {command}"))
        try:
            status, out, err = link.exec_command(command, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"command failed: {exc}") from exc
        result = {
            "exit_status": status,
            "stdout": out[:MAX_COMMAND_OUTPUT],
            "stderr": err[:MAX_COMMAND_OUTPUT],
        }
        if len(out) > MAX_COMMAND_OUTPUT or len(err) > MAX_COMMAND_OUTPUT:
            result["truncated"] = True
        ctx.gui(lambda: page.mcp_note(f"[exit {status}]"))
        return result

    add(
        "ssh_exec",
        "Run one command on the remote device through the SSH session open in the Terminal "
        "tool and return its output. A shell can do anything, so the user confirms every "
        "command in a dialog. Prefer sftp_list / sftp_get for files.",
        ssh_exec,
        {
            "command": {"type": "string"},
            "timeout_s": {"type": "number", "description": "Default 30, max 300."},
        },
        ("command",),
        ACCESS_DANGEROUS,
    )
