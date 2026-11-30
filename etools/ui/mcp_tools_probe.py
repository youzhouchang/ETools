"""MCP tools that read and write the target through the debug probe.

Reading is side-effect free (no halt, no reset) unless a tool says otherwise. Writing is
limited to RAM and ordinary peripheral registers by :mod:`etools.core.mem_policy`.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from etools.core.elf_symbols import (
    TYPE_NAMES,
    decode_type,
    load_symbols,
    resolve_member_path,
    scalar_from_name,
)
from etools.core.fault_hints import explain_fault
from etools.core.mcp_server import ACCESS_CONTROL, ToolError
from etools.core.mem_policy import check_write, region_for, regions_of
from etools.core.svd_index import (
    SvdError,
    SvdIndex,
    apply_fields,
    decode_fields,
    load_svd_file,
)
from etools.ui.mcp_common import (
    MAX_MEMORY_READ,
    McpContext,
    hex_bytes,
    hexdump,
    require_session,
    resolve_elf,
    target_name,
    to_int,
)

#: Largest dump one call may produce.
MAX_DUMP_BYTES = 16 * 1024 * 1024
#: Reads above this run as a job so a slow probe cannot stall the HTTP request.
JOB_THRESHOLD = 64 * 1024
_CHUNK = 16 * 1024
MAX_WRITE_BYTES = 4096
MAX_VARIABLE_BYTES = 64 * 1024
_REGISTER_LIST_LIMIT = 64

Adder = Callable[..., None]


def register(ctx: McpContext, add: Adder) -> None:
    window = ctx.window

    # ---- memory reads -------------------------------------------------

    def read_range(args: dict[str, Any], *, flash_only: bool) -> dict[str, Any]:
        require_session(window)
        address = to_int(args["address"], "address")
        size = to_int(args["size"], "size")
        if not 0 <= address <= 0xFFFFFFFF:
            raise ToolError("address must be a 32-bit value")
        if not 1 <= size <= MAX_DUMP_BYTES:
            raise ToolError(f"size must be 1-{MAX_DUMP_BYTES}")
        fresh = bool(args.get("fresh", False))
        if fresh:
            ctx.require_control()  # a fresh read resets and halts the core
        regions = regions_of(window.driver.session.target)
        if flash_only and regions and region_for(regions, address, size, flash=True) is None:
            flash = ", ".join(f"0x{r.start:08X}-0x{r.end - 1:08X}" for r in regions if r.is_flash)
            raise ToolError(
                f"0x{address:08X}+{size} is not inside one flash region. Flash: {flash or 'n/a'}"
            )
        save_as = str(args.get("save_as") or "").strip()
        inline = not save_as and size <= MAX_MEMORY_READ

        def work(job: Any | None) -> dict[str, Any]:
            data = bytearray()
            while len(data) < size:
                if job is not None and job.cancelled:
                    raise ToolError("cancelled")
                n = min(_CHUNK, size - len(data))
                with ctx.probe_lock():
                    try:
                        chunk = window.service.read_memory_bytes(
                            address + len(data), n, fresh=fresh and not data
                        )
                    except Exception as exc:  # noqa: BLE001
                        raise ToolError(
                            f"read failed at 0x{address + len(data):08X}: {exc}"
                        ) from exc
                data.extend(chunk)
                if job is not None:
                    job.update(len(data) * 100 // size, f"read {len(data)} of {size} bytes")
            raw = bytes(data)
            out: dict[str, Any] = {"address": f"0x{address:08X}", "size": len(raw)}
            if inline:
                out["dump"] = hexdump(address, raw)
                return out
            path = ctx.path_policy().output_path(save_as or f"dump_{address:08X}", ".bin")
            path.write_bytes(raw)
            out.update(
                saved_to=str(path),
                sha256=hashlib.sha256(raw).hexdigest(),
                preview=hexdump(address, raw[:64]),
            )
            return out

        if inline or size <= JOB_THRESHOLD and not args.get("async"):
            return work(None)
        return ctx.run_job(
            "read",
            f"read 0x{address:08X}+{size}",
            work,
            args,
            wait_s=90.0,
        )

    range_props = {
        "address": {"type": ["integer", "string"], "description": "e.g. 0x08000000."},
        "size": {"type": "integer", "description": f"Bytes, up to {MAX_DUMP_BYTES}."},
        "save_as": {
            "type": "string",
            "description": "Write the bytes to this file in ETools' output folder instead of "
            f"returning them (needed above {MAX_MEMORY_READ} bytes).",
        },
        "fresh": {
            "type": "boolean",
            "description": "Reset the core and drop cached flash first (needs control "
            "permission). Only needed right after programming.",
        },
        "async": {"type": "boolean", "description": "Return a job_id at once."},
    }

    add(
        "probe_read_flash",
        "Read a flash range through the probe (checked to lie inside one flash region). "
        "Does not halt the core. Large reads go to a file (save_as) and return its path "
        "and SHA-256.",
        lambda args: read_range(args, flash_only=True),
        range_props,
        ("address", "size"),
    )
    add(
        "probe_dump_memory",
        "Read any target memory (RAM, flash, peripherals) and optionally save it to a file. "
        "Does not halt the core.",
        lambda args: read_range(args, flash_only=False),
        range_props,
        ("address", "size"),
    )

    # ---- identity ------------------------------------------------------

    def probe_read_uid(_args: dict[str, Any]) -> dict[str, Any]:
        require_session(window)
        with ctx.probe_lock():
            try:
                raw = window.service.read_uid()
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"cannot read the unique id: {exc}") from exc
        return {"uid_hex": raw.hex().upper(), "bytes": len(raw)}

    add(
        "probe_read_uid",
        "Read the chip's 96-bit unique id (STM32 and compatible).",
        probe_read_uid,
    )

    def probe_option_bytes_read(_args: dict[str, Any]) -> dict[str, Any]:
        require_session(window)
        with ctx.probe_lock():
            try:
                snap = window.service.read_option_bytes()
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"cannot read option bytes: {exc}") from exc
        fields = []
        for item in snap.family.fields:
            row: dict[str, Any] = {
                "key": item.key,
                "value": f"0x{snap.values[item.key]:X}",
                "bits": item.width,
            }
            if item.choices:
                row["allowed"] = [value for value, _ in item.choices]
            if item.danger:
                row["danger"] = True
            if item.readonly:
                row["readonly"] = True
            fields.append(row)
        return {
            "family": snap.family.name,
            "title": snap.family.title,
            "dev_id": f"0x{snap.dev_id:03X}",
            "rdp_level": snap.rdp_level,
            "rdp_warning": (
                "RDP Level 1 is on: debug access to flash is restricted. Going back to Level 0 "
                "erases the whole flash."
                if snap.rdp_level == 1
                else ""
            ),
            "reload_after_write": snap.family.reload,
            "fields": fields,
            "registers": {name: f"0x{value:08X}" for name, value in snap.regs.items()},
        }

    add(
        "probe_option_bytes_read",
        "Read the STM32 option bytes (read protection level, write protection, BOR, watchdog "
        "and boot configuration). Read only.",
        probe_option_bytes_read,
    )

    # ---- image compare -------------------------------------------------

    def probe_verify_image(args: dict[str, Any]) -> dict[str, Any]:
        require_session(window)
        fresh = bool(args.get("fresh", False))
        if fresh:
            ctx.require_control()
        path = ctx.path_policy().resolve_input(str(args["path"]), "firmware")

        def work(job: Any) -> dict[str, Any]:
            try:
                segments = window.service.image_segments(path)
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"cannot parse {path.name}: {exc}") from exc
            if not segments:
                raise ToolError(f"{path.name} has no loadable segments")
            job.update(5, "comparing")
            with ctx.probe_lock(timeout=30.0):
                try:
                    report = window.service.compare_segments(segments, fresh=fresh)
                except Exception as exc:  # noqa: BLE001
                    raise ToolError(f"compare failed: {exc}") from exc
            report["image"] = path.name
            report["image_bytes"] = sum(len(d) for _, d in segments)
            return report

        return ctx.run_job("verify", f"compare {path.name}", work, args, wait_s=90.0)

    add(
        "probe_verify_image",
        "Compare the chip's memory with a firmware file (HEX, ELF, SREC or BIN) without "
        "changing anything and without resetting the core. Reports the mismatching ranges. "
        "The file must be in a folder agents may read (get_file_roots).",
        probe_verify_image,
        {
            "path": {"type": "string"},
            "fresh": {
                "type": "boolean",
                "description": "Reset the core and drop cached flash first (needs control).",
            },
            "async": {"type": "boolean"},
        },
        ("path",),
    )

    # ---- peripherals (SVD) --------------------------------------------

    svd_cache: dict[str, tuple[float, SvdIndex]] = {}

    def svd_index(args: dict[str, Any]) -> SvdIndex:
        raw = str(args.get("svd_path") or "").strip()
        if raw:
            path = ctx.path_policy().resolve_input(raw, "svd")
            stamp = path.stat().st_mtime
            hit = svd_cache.get(str(path))
            if hit is not None and hit[0] == stamp:
                return hit[1]
            try:
                index = SvdIndex(load_svd_file(path))
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"cannot parse {path.name}: {exc}") from exc
            svd_cache[str(path)] = (stamp, index)
            return index
        require_session(window)
        device = getattr(window.driver.session.target, "svd_device", None)
        if device is None:
            raise ToolError(
                "this target has no built-in SVD. Pass svd_path (a .svd file in a folder agents "
                "may read, see get_file_roots)."
            )
        key = f"target:{id(device)}"
        hit = svd_cache.get(key)
        if hit is not None:
            return hit[1]
        index = SvdIndex(device)
        svd_cache[key] = (0.0, index)
        return index

    def read_register(ref: Any) -> int:
        with ctx.probe_lock():
            try:
                if ref.size_bits >= 32:
                    words = window.service.read_memory_words(ref.address & ~3, ref.size_bits // 32)
                    return sum(w << (32 * i) for i, w in enumerate(words))
                raw = window.service.read_memory_bytes(ref.address, ref.size_bits // 8)
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"read of {ref.full_name} failed: {exc}") from exc
        return int.from_bytes(raw, "little")

    def register_view(ref: Any, value: int) -> dict[str, Any]:
        return {
            "register": ref.full_name,
            "address": f"0x{ref.address:08X}",
            "value": f"0x{value:0{ref.size_bits // 4}X}",
            "access": ref.access,
            "description": ref.description,
            "fields": decode_fields(ref, value),
        }

    def probe_read_peripheral(args: dict[str, Any]) -> dict[str, Any]:
        index = svd_index(args)
        try:
            if "address" in args:
                address = to_int(args["address"], "address")
                ref = index.find_address(address)
                if ref is None:
                    raise SvdError(f"no register is defined at 0x{address:08X}")
                return register_view(ref, read_register(ref))
            peripheral = str(args.get("peripheral") or "").strip()
            if not peripheral:
                return {"device": index.device_name, "peripherals": index.peripheral_names()}
            name = str(args.get("register") or "").strip()
            if name:
                ref = index.register(peripheral, name)
                return register_view(ref, read_register(ref))
            refs = index.registers(peripheral)
            if not args.get("read_all"):
                return {
                    "peripheral": peripheral.upper(),
                    "registers": [
                        {
                            "name": r.name,
                            "address": f"0x{r.address:08X}",
                            "description": r.description,
                        }
                        for r in refs
                    ],
                    "hint": "pass register=NAME to read one, or read_all=true to read them all",
                }
            if len(refs) > _REGISTER_LIST_LIMIT:
                raise ToolError(
                    f"{peripheral} has {len(refs)} registers; read them one by one (limit "
                    f"{_REGISTER_LIST_LIMIT})"
                )
            return {
                "peripheral": peripheral.upper(),
                "registers": [register_view(r, read_register(r)) for r in refs],
            }
        except SvdError as exc:
            raise ToolError(str(exc)) from exc

    add(
        "probe_read_peripheral",
        "Read peripheral registers by name from the chip's SVD and decode every bit field "
        "(with enum meanings when the SVD has them). No arguments: list peripherals. "
        "peripheral only: list its registers (read_all=true reads them). peripheral + register: "
        "read one. Or give address. Reads use 32-bit accesses and do not halt the core, but a "
        "register that clears on read (some status flags) is cleared.",
        probe_read_peripheral,
        {
            "peripheral": {"type": "string", "description": "e.g. GPIOA, USART1, RCC."},
            "register": {"type": "string", "description": "e.g. MODER, SR, CR1."},
            "address": {"type": ["integer", "string"]},
            "read_all": {"type": "boolean"},
            "svd_path": {"type": "string", "description": "Only when the target has no SVD."},
        },
    )

    def probe_write_peripheral(args: dict[str, Any]) -> dict[str, Any]:
        index = svd_index(args)
        try:
            ref = index.register(str(args["peripheral"]), str(args["register"]))
            if "value" not in args and "fields" not in args:
                raise ToolError("give value (whole register) or fields (named bit fields)")
            if "value" in args:
                new = to_int(args["value"], "value")
            else:
                fields = args["fields"]
                if not isinstance(fields, dict) or not fields:
                    raise ToolError('fields must be an object like {"MODER5": 1}')
                new = apply_fields(
                    ref, read_register(ref), {k: to_int(v, k) for k, v in fields.items()}
                )
        except SvdError as exc:
            raise ToolError(str(exc)) from exc
        if ref.access and ref.access.lower() in ("read-only",):
            raise ToolError(f"{ref.full_name} is read-only")
        if not 0 <= new < (1 << ref.size_bits):
            raise ToolError(f"value does not fit in {ref.size_bits} bits")
        width = 32 if ref.size_bits >= 32 else ref.size_bits
        raw = new.to_bytes(ref.size_bits // 8, "little")
        write_checked(ref.address, raw, width)
        result = register_view(ref, read_register(ref))
        result["written"] = f"0x{new:0{ref.size_bits // 4}X}"
        return result

    add(
        "probe_write_peripheral",
        "Write a peripheral register by name (whole value, or named bit fields changed with "
        "read-modify-write). Flash controller registers and everything outside RAM and "
        "peripherals are refused. Use only when the user asked to change hardware state; "
        "writes happen while the firmware runs.",
        probe_write_peripheral,
        {
            "peripheral": {"type": "string"},
            "register": {"type": "string"},
            "value": {"type": ["integer", "string"]},
            "fields": {"type": "object", "description": "{FIELD_NAME: value, ...}"},
            "svd_path": {"type": "string"},
        },
        ("peripheral", "register"),
        ACCESS_CONTROL,
    )

    # ---- memory writes -------------------------------------------------

    def write_checked(address: int, raw: bytes, width: int) -> None:
        require_session(window)
        problem = check_write(
            regions_of(window.driver.session.target), target_name(window), address, len(raw)
        )
        if problem:
            raise ToolError(f"write refused: {problem}")
        with ctx.probe_lock():
            try:
                window.service.write_memory_bytes(address, raw, width=width)
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"write failed: {exc}") from exc

    def probe_write_memory(args: dict[str, Any]) -> dict[str, Any]:
        address = to_int(args["address"], "address")
        width = int(args.get("width", 8))
        if width not in (8, 16, 32):
            raise ToolError("width must be 8, 16 or 32")
        if "words" in args:
            words = args["words"]
            if not isinstance(words, list) or not words:
                raise ToolError("words must be a non-empty list of integers")
            step = width // 8
            try:
                raw = b"".join(
                    (to_int(w, "words") & ((1 << width) - 1)).to_bytes(step, "little")
                    for w in words
                )
            except OverflowError as exc:
                raise ToolError(str(exc)) from exc
        elif "data" in args:
            raw = hex_bytes(str(args["data"]))
        else:
            raise ToolError("give data (hex bytes) or words (integers of the chosen width)")
        if not 1 <= len(raw) <= MAX_WRITE_BYTES:
            raise ToolError(f"write size must be 1-{MAX_WRITE_BYTES} bytes")
        write_checked(address, raw, width)
        out: dict[str, Any] = {"address": f"0x{address:08X}", "written_bytes": len(raw)}
        if args.get("verify", True):
            with ctx.probe_lock():
                back = (
                    b"".join(
                        w.to_bytes(4, "little")
                        for w in window.service.read_memory_words(address, len(raw) // 4)
                    )
                    if width == 32 and address % 4 == 0 and len(raw) % 4 == 0
                    else window.service.read_memory_bytes(address, len(raw))
                )
            out["readback_matches"] = back == raw
            if back != raw:
                out["readback"] = back.hex(" ").upper()
                out["note"] = "registers can legitimately read back differently (write-only, "
                out["note"] += "self-clearing or hardware-updated bits)"
        return out

    add(
        "probe_write_memory",
        "Write bytes or words into target RAM or peripheral registers while the firmware "
        "runs. Flash, option bytes, the flash controller and the core's system area are "
        "refused (the chip family must be known for peripheral writes). Verifies by reading "
        "back. Only when the user asked for it.",
        probe_write_memory,
        {
            "address": {"type": ["integer", "string"]},
            "data": {"type": "string", "description": "Hex bytes, e.g. '01 02 FF'."},
            "words": {
                "type": "array",
                "items": {"type": ["integer", "string"]},
                "description": "Integers of the chosen width (little endian).",
            },
            "width": {"type": "integer", "enum": [8, 16, 32], "description": "Access width."},
            "verify": {"type": "boolean"},
        },
        ("address",),
        ACCESS_CONTROL,
    )

    # ---- variables and symbols ----------------------------------------

    def probe_read_variable(args: dict[str, Any]) -> dict[str, Any]:
        elf = load_symbols(resolve_elf(ctx, args))
        name = str(args.get("name") or "").strip()
        if not name:
            search = str(args.get("search") or "").strip()
            if not search:
                raise ToolError("give name (exact) or search (part of a name)")
            found = elf.find_variables(search, 50)
            return {
                "matches": [
                    {
                        "name": v.name,
                        "address": f"0x{v.address:08X}",
                        "size": v.size,
                        "type": v.type_name,
                    }
                    for v in found
                ],
                "has_dwarf": elf.has_dwarf,
            }
        candidates = elf.variables_named(name)
        if not candidates:
            near = [v.name for v in elf.find_variables(name, 8)]
            raise ToolError(
                f"no variable '{name}' in {elf.path.name}"
                + (f". Similar: {', '.join(near)}" if near else "")
            )
        variable = candidates[0]
        if "address" in args:
            wanted = to_int(args["address"], "address")
            picked = [v for v in candidates if v.address == wanted]
            if not picked:
                raise ToolError(
                    f"'{name}' is not at 0x{wanted:08X}; it is at "
                    + ", ".join(f"0x{v.address:08X}" for v in candidates)
                )
            variable = picked[0]
        try:
            offset, size, info = resolve_member_path(variable, str(args.get("path") or ""))
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        forced = str(args.get("type") or "").strip()
        if forced and forced not in TYPE_NAMES:
            raise ToolError(f"type must be one of {', '.join(TYPE_NAMES)}")
        if forced and "path" not in args and size < 1:
            size = variable.size
        size = max(1, min(size or variable.size, MAX_VARIABLE_BYTES))
        require_session(window)
        with ctx.probe_lock():
            try:
                raw = window.service.read_memory_bytes(variable.address + offset, size)
            except Exception as exc:  # noqa: BLE001
                raise ToolError(f"read failed: {exc}") from exc
        out: dict[str, Any] = {
            "name": name + (str(args.get("path") or "")),
            "address": f"0x{variable.address + offset:08X}",
            "size": len(raw),
            "type": (info or {}).get("name", variable.type_name),
        }
        try:
            out["value"] = (
                scalar_from_name(raw, forced, little=elf.little_endian)
                if forced
                else decode_type(raw, info, little=elf.little_endian)
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        if len(raw) <= 64:
            out["raw_hex"] = raw.hex(" ").upper()
        if len(candidates) > 1:
            out["also_defined_at"] = [
                f"0x{v.address:08X}" for v in candidates if v.address != variable.address
            ]
        if not elf.has_dwarf and not forced:
            out["note"] = "no DWARF in this ELF (build with -g): value shown as a plain integer"
        return out

    add(
        "probe_read_variable",
        "Read a firmware global/static variable by name using the ELF's symbols and DWARF "
        "types: integers, floats, enums, arrays, char buffers (as strings) and structs "
        "decode into JSON. path picks a member or element, e.g. '.config.mode' or '[3]'. "
        "Pointers are shown as addresses (follow them with probe_read_memory). Does not halt "
        "the core, so values can change between reads. The ELF defaults to the one selected "
        "in the Program tool.",
        probe_read_variable,
        {
            "name": {"type": "string", "description": "Exact variable name."},
            "search": {"type": "string", "description": "List variables whose name contains this."},
            "path": {"type": "string", "description": "Member/element path, e.g. .state or [2]."},
            "address": {"type": ["integer", "string"], "description": "Pick between duplicates."},
            "type": {"type": "string", "enum": list(TYPE_NAMES), "description": "Force a type."},
            "elf_path": {"type": "string"},
        },
    )

    def probe_symbolize(args: dict[str, Any]) -> dict[str, Any]:
        elf = load_symbols(resolve_elf(ctx, args))
        raw = args["addresses"]
        if not isinstance(raw, list) or not raw:
            raise ToolError("addresses must be a non-empty list")
        rows = []
        for item in raw[:64]:
            address = to_int(item, "addresses") & 0xFFFFFFFF
            row: dict[str, Any] = {"address": f"0x{address:08X}"}
            hit = elf.lookup(address)
            if hit is not None:
                row["symbol"] = hit.name
                row["offset"] = hit.offset
                row["kind"] = hit.kind
                if hit.approximate:
                    row["approximate"] = True
            line = elf.line_for(address) if hit is None or hit.kind == "function" else None
            if line is not None:
                row["file"] = line.file
                row["line"] = line.line
            rows.append(row)
        return {"elf": elf.path.name, "has_dwarf": elf.has_dwarf, "symbols": rows}

    add(
        "probe_symbolize",
        "Turn code or data addresses (PC, LR, stacked return addresses, pointers) into "
        "function+offset and, with DWARF, source file and line. The ELF defaults to the one "
        "selected in the Program tool.",
        probe_symbolize,
        {
            "addresses": {"type": "array", "items": {"type": ["integer", "string"]}},
            "elf_path": {"type": "string"},
        },
        ("addresses",),
    )

    # ---- fault and RTOS ------------------------------------------------

    def fault_report(args: dict[str, Any], *, halt: bool) -> tuple[dict[str, Any], Any]:
        from etools.core.diagnosis import capture
        from etools.core.probe_io import PROBE_LOCK
        from etools.ui.mcp_tools import _fault_dict

        require_session(window)
        if halt:
            ctx.require_control()
        elf_path = resolve_elf(ctx, args, required=False)
        with ctx.probe_lock():
            fault, rtos = capture(
                window.driver.session, str(elf_path or ""), halt=halt, lock=PROBE_LOCK
            )
        result = _fault_dict(fault, rtos)
        table = None
        if elf_path is not None:
            try:
                table = load_symbols(elf_path)
            except Exception as exc:  # noqa: BLE001
                result["symbols_error"] = f"cannot read symbols: {exc}"
        return result, table

    def probe_diagnose_fault(args: dict[str, Any]) -> dict[str, Any]:
        result, table = fault_report(args, halt=bool(args.get("halt", False)))
        flags = result.get("flags") or []

        def num(key: str) -> int | None:
            text = result.get(key)
            return int(text, 16) if isinstance(text, str) else None

        stacked = result.get("stacked_frame") or {}
        stacked_pc = int(stacked["pc"], 16) if stacked.get("pc") else None
        if table is not None:
            symbols: dict[str, Any] = {}
            for label, value in (
                ("pc", num("pc")),
                ("lr", num("lr")),
                ("stacked_pc", stacked_pc),
                ("stacked_lr", int(stacked["lr"], 16) if stacked.get("lr") else None),
            ):
                if value is None:
                    continue
                hit = table.lookup(value & ~1)
                if hit is None:
                    continue
                text = f"{hit.name}+0x{hit.offset:X}"
                line = table.line_for(value)
                if line is not None:
                    text += f" ({line.file}:{line.line})"
                symbols[label] = text
            result["symbols"] = symbols
            result["pc_symbol"] = symbols.get("pc", result.get("pc_symbol"))
            result["stacked_pc_symbol"] = symbols.get("stacked_pc", result.get("stacked_pc_symbol"))
        result["analysis"] = explain_fault(
            flags,
            mmfar=num("mmfar"),
            bfar=num("bfar"),
            pc_symbol=str(result.get("pc_symbol") or ""),
            stacked_pc_symbol=str(result.get("stacked_pc_symbol") or ""),
            lr=num("lr"),
        )
        return result

    add(
        "probe_diagnose_fault",
        "Decode Cortex-M fault state (CFSR/HFSR/MMFAR/BFAR flags, stacked PC/LR), explain the "
        "likely cause in words, and with an ELF resolve PC/LR/stacked addresses to "
        "function+offset (file:line) and list RTOS threads. Without halt only the fault status "
        "registers are read and the core keeps running; halt=true stops the core briefly "
        "(needs control permission) to read registers and threads, then resumes it.",
        probe_diagnose_fault,
        {
            "halt": {"type": "boolean"},
            "elf_path": {"type": "string", "description": "ELF with symbols, optional."},
        },
    )

    def probe_rtos_threads(args: dict[str, Any]) -> dict[str, Any]:
        halt = bool(args.get("halt", False))
        result, _table = fault_report(args, halt=halt)
        rtos = result["rtos"]
        if rtos.get("status") == "running":
            rtos["note"] = (
                "The core is running, so thread lists are not stable. Call again with "
                "halt=true (needs control permission); the core resumes right after."
            )
        elif rtos.get("status") in ("no_elf", "not_elf"):
            rtos["note"] = "RTOS discovery needs the firmware ELF (elf_path)."
        return rtos

    add(
        "probe_rtos_threads",
        "List RTOS threads (FreeRTOS, Zephyr, RTX5, ThreadX, Argon) with state and priority. "
        "Needs the firmware ELF. A running core is only inspected with halt=true, which stops "
        "it for a moment and needs control permission.",
        probe_rtos_threads,
        {"halt": {"type": "boolean"}, "elf_path": {"type": "string"}},
    )

    # ---- RTT and SWO ---------------------------------------------------

    def rtt_status(_args: dict[str, Any]) -> dict[str, Any]:
        info = ctx.gui(window.rtt_panel.mcp_status)
        info["capture"] = ctx.buffer("rtt").totals()
        return info

    add(
        "rtt_status",
        "RTT state: running, channel counts, control block address. Read the data itself "
        "with traffic_read source=rtt.",
        rtt_status,
    )

    def rtt_start(args: dict[str, Any]) -> dict[str, Any]:
        require_session(window)
        address = to_int(args["address"], "address") if "address" in args else None
        size = to_int(args["size"], "size") if "size" in args else None
        error = ctx.gui(lambda: window.rtt_panel.mcp_start(address, size))
        if error:
            raise ToolError(f"RTT did not start: {error}")
        return ctx.gui(window.rtt_panel.mcp_status)

    add(
        "rtt_start",
        "Start RTT. Without address the control block is searched in RAM; pass its address "
        "(from the map file) when the search fails. Data arrives in traffic_read source=rtt.",
        rtt_start,
        {
            "address": {"type": ["integer", "string"], "description": "_SEGGER_RTT address."},
            "size": {"type": "integer", "description": "Search window in bytes."},
        },
        access=ACCESS_CONTROL,
    )

    def rtt_stop(_args: dict[str, Any]) -> dict[str, Any]:
        was = ctx.gui(window.rtt_panel.mcp_stop)
        return {"was_running": bool(was)}

    add("rtt_stop", "Stop RTT.", rtt_stop, access=ACCESS_CONTROL)

    def rtt_write(args: dict[str, Any]) -> dict[str, Any]:
        from etools.ui.mcp_common import payload

        raw = payload(args)
        channel = int(args.get("channel", 0))
        error = ctx.gui(lambda: window.rtt_panel.mcp_write(channel, raw))
        if error:
            raise ToolError(error)
        return {"sent_bytes": len(raw), "channel": channel}

    add(
        "rtt_write",
        "Send text or hex bytes to an RTT down channel (e.g. a firmware shell).",
        rtt_write,
        {
            "data": {"type": "string"},
            "mode": {"type": "string", "enum": ["text", "hex"]},
            "line_ending": {"type": "string", "enum": ["none", "lf", "cr", "crlf"]},
            "encoding": {"type": "string"},
            "channel": {"type": "integer", "description": "Down channel, default 0."},
        },
        ("data",),
        ACCESS_CONTROL,
    )

    def swo_status(_args: dict[str, Any]) -> dict[str, Any]:
        info = ctx.gui(window.swo_panel.mcp_status)
        info["capture"] = ctx.buffer("swo").totals()
        return info

    add(
        "swo_status",
        "SWV/ITM state: running, clocks, ITM port. Data arrives in traffic_read source=swo.",
        swo_status,
    )

    def swo_start(args: dict[str, Any]) -> dict[str, Any]:
        require_session(window)
        sysclk = (
            to_int(args["system_clock_hz"], "system_clock_hz")
            if "system_clock_hz" in args
            else None
        )
        swoclk = to_int(args["swo_clock_hz"], "swo_clock_hz") if "swo_clock_hz" in args else None
        port = int(args["port"]) if "port" in args else None
        if port is not None and not 0 <= port <= 31:
            raise ToolError("port must be 0-31")
        error = ctx.gui(lambda: window.swo_panel.mcp_start(sysclk, swoclk, port))
        if error:
            raise ToolError(f"SWV did not start: {error}")
        return ctx.gui(window.swo_panel.mcp_status)

    add(
        "swo_start",
        "Start SWV/ITM capture. The system clock must match the firmware's core clock, "
        "otherwise the output is garbage.",
        swo_start,
        {
            "system_clock_hz": {"type": "integer"},
            "swo_clock_hz": {"type": "integer"},
            "port": {"type": "integer", "description": "ITM stimulus port 0-31."},
        },
        access=ACCESS_CONTROL,
    )

    def swo_stop(_args: dict[str, Any]) -> dict[str, Any]:
        return {"was_running": bool(ctx.gui(window.swo_panel.mcp_stop))}

    add("swo_stop", "Stop SWV/ITM capture.", swo_stop, access=ACCESS_CONTROL)
