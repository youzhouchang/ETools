"""MCP tools for the bus tools: request/response transactions, Modbus, CANopen, DBC, SFTP."""

from __future__ import annotations

import itertools
import re
import socket
import struct
import time
from collections.abc import Callable
from typing import Any

from etools.core import canopen, modbus
from etools.core.capture_buffer import KIND_RX
from etools.core.checksum import ALGORITHMS, compute_checksum
from etools.core.mcp_server import ACCESS_CONTROL, ToolError
from etools.ui.mcp_common import (
    SERIAL_SOURCES,
    McpContext,
    collect_rx,
    hex_bytes,
    payload,
    to_int,
)

MAX_RX_BYTES = 256 * 1024
MAX_SFTP_BYTES = 64 * 1024 * 1024
_SDO_TOTAL_LIMIT = 64 * 1024
_FUNCTIONS = {
    "coils": modbus.FC_READ_COILS,
    "discrete": modbus.FC_READ_DISCRETE,
    "holding": modbus.FC_READ_HOLDING,
    "input": modbus.FC_READ_INPUT,
}

Adder = Callable[..., None]


def _reply_view(raw: bytes, encoding: str, fmt: str) -> dict[str, Any]:
    out: dict[str, Any] = {"rx_bytes": len(raw)}
    if fmt in ("text", "both"):
        out["rx_text"] = raw.decode(encoding, errors="replace")
    if fmt in ("hex", "both"):
        out["rx_hex"] = raw.hex(" ").upper()
    return out


def register(ctx: McpContext, add: Adder) -> None:
    def link_page(source: str) -> Any:
        page = ctx.page(source)
        if not ctx.gui(
            lambda: bool(page.lua_opened() if hasattr(page, "lua_opened") else page.is_open)
        ):
            raise ToolError(f"the {source} link is not open")
        return page

    def transmit(source: str, raw: bytes, peer: str | None = None) -> None:
        page = ctx.page(source)
        if source in SERIAL_SOURCES:
            ctx.serial_write(page, raw)
            return
        error = ctx.gui(lambda: page.mcp_send(raw, peer))
        if error:
            raise ToolError(error)

    # ---- generic request/response ---------------------------------------

    def transact(source: str, args: dict[str, Any]) -> dict[str, Any]:
        link_page(source)
        raw = payload(args)
        encoding = str(args.get("encoding", "utf-8"))
        fmt = str(args.get("format", "both"))
        if fmt not in ("text", "hex", "both"):
            raise ToolError("format must be text, hex or both")
        timeout_s = min(max(int(args.get("timeout_ms", 2000)), 50), 60_000) / 1000.0
        idle_s = min(max(int(args.get("idle_ms", 150)), 0), 5000) / 1000.0
        max_bytes = min(max(int(args.get("max_bytes", 4096)), 1), MAX_RX_BYTES)
        peer = args.get("peer")
        pattern = str(args.get("until") or "")
        complete = None
        if pattern:
            if args.get("regex"):
                try:
                    compiled = re.compile(pattern)
                except re.error as exc:
                    raise ToolError(f"invalid regex: {exc}") from exc

                def complete(data: bytes) -> bool:
                    return compiled.search(data.decode(encoding, errors="replace")) is not None
            else:
                needle = pattern.encode(encoding, errors="replace")

                def complete(data: bytes) -> bool:
                    return needle in data

            idle_s = 0.0  # wait for the marker, not for silence
        buf = ctx.buffer(source)
        mark = buf.last_seq
        transmit(source, raw, str(peer) if peer else None)
        data, cursor, reason = collect_rx(
            ctx,
            source,
            mark,
            complete=complete,
            timeout_s=timeout_s,
            idle_s=idle_s,
            max_bytes=max_bytes,
            peer=str(peer) if peer and source == "ethernet" else None,
        )
        out = {
            "source": source,
            "sent_bytes": len(raw),
            "stopped_because": reason,
            "next_seq": cursor,
        }
        out.update(_reply_view(data, encoding, fmt))
        if reason == "timeout" and not data:
            out["note"] = "no reply within the timeout"
        return out

    transact_props = {
        "data": {"type": "string"},
        "mode": {"type": "string", "enum": ["text", "hex"]},
        "line_ending": {"type": "string", "enum": ["none", "lf", "cr", "crlf"]},
        "encoding": {"type": "string"},
        "timeout_ms": {"type": "integer", "description": "Overall limit, default 2000."},
        "idle_ms": {
            "type": "integer",
            "description": "Stop after this much silence once a reply started (default 150).",
        },
        "until": {
            "type": "string",
            "description": "Stop as soon as the reply contains this text (or regex).",
        },
        "regex": {"type": "boolean"},
        "max_bytes": {"type": "integer"},
        "format": {"type": "string", "enum": ["text", "hex", "both"]},
    }
    add(
        "serial_transact",
        "Send data on the open serial port and return the reply in one call (waits for "
        "silence, a marker text or the timeout). Use instead of serial_send + traffic_wait_for.",
        lambda args: transact(args.get("source", "serial"), args),
        transact_props,
        ("data",),
        ACCESS_CONTROL,
    )
    add(
        "net_transact",
        "Send data on the open network link and return the reply in one call. In server mode "
        "peer selects the client.",
        lambda args: transact("ethernet", {**args}),
        {**transact_props, "peer": {"type": "string"}},
        ("data",),
        ACCESS_CONTROL,
    )

    # ---- Modbus -----------------------------------------------------------

    transactions = itertools.count(1)

    def modbus_exchange(args: dict[str, Any], request: bytes, mode: str) -> dict[str, Any]:
        source = str(args.get("source", "serial"))
        if source not in (*SERIAL_SOURCES, "ethernet"):
            raise ToolError("source must be serial or ethernet")
        page = link_page(source)
        peer = args.get("peer") or None
        if source == "ethernet":
            status = ctx.gui(page.mcp_status)
            if status["mode"] == "server" and (not peer or peer not in status["peers"]):
                raise ToolError("Select one connected peer from link_status")
            if status["mode"] == "udp":
                peer = f"{socket.gethostbyname(status['host'])}:{status['port']}"
        if mode == modbus.MODE_TCP:
            request = (next(transactions) & 0xFFFF).to_bytes(2, "big") + request[2:]
        timeout_s = min(max(int(args.get("timeout_ms", 1500)), 50), 30_000) / 1000.0
        mark = ctx.buffer(source).last_seq
        transmit(source, request, peer)
        matcher = modbus.ReplyMatcher(request, mode)
        _, _, reason = collect_rx(
            ctx,
            source,
            mark,
            complete=matcher,
            timeout_s=timeout_s,
            max_bytes=65536,
            peer=peer if source == "ethernet" else None,
        )
        out = {"request_hex": request.hex(" ").upper()}
        response = matcher.response
        if response is None:
            out.update(
                ok=False, error=matcher.error or "no matching response", stopped_because=reason
            )
            return out
        out["response_hex"] = matcher.frame.hex(" ").upper()
        if response.get("error"):
            code = int(response.get("exception", 0))
            out.update(
                ok=False,
                error=f"Modbus exception {code}: {modbus.EXCEPTION_NAMES.get(code, 'unknown')}",
            )
            return out
        out["ok"] = True
        out["response"] = response
        return out

    def modbus_common(args: dict[str, Any]) -> tuple[int, str]:
        slave = to_int(args.get("slave", 1), "slave")
        if not 0 <= slave <= 255:
            raise ToolError("slave must be 0-255")
        mode = str(args.get("mode", "rtu")).lower()
        if mode not in modbus.MODES:
            raise ToolError(f"mode must be one of {', '.join(modbus.MODES)}")
        return slave, mode

    def decode_registers(words: list[int], kind: str, swap: bool) -> list[Any]:
        if kind == "u16":
            return list(words)
        if kind == "i16":
            return [w - 0x10000 if w & 0x8000 else w for w in words]
        if len(words) % 2:
            raise ToolError(f"{kind} needs an even register count")
        out: list[Any] = []
        for i in range(0, len(words), 2):
            hi, lo = (words[i + 1], words[i]) if swap else (words[i], words[i + 1])
            raw = struct.pack(">HH", hi, lo)
            out.append(struct.unpack({"u32": ">I", "i32": ">i", "f32": ">f"}[kind], raw)[0])
        return out

    def modbus_read(args: dict[str, Any]) -> dict[str, Any]:
        slave, mode = modbus_common(args)
        kind = str(args.get("table", "holding"))
        if kind not in _FUNCTIONS:
            raise ToolError(f"table must be one of {', '.join(_FUNCTIONS)}")
        address = to_int(args["address"], "address")
        count = to_int(args.get("count", 1), "count")
        limit = 2000 if kind in ("coils", "discrete") else 125
        if not 1 <= count <= limit or not 0 <= address <= 0xFFFF:
            raise ToolError(f"address must be 0-65535 and count 1-{limit}")
        decode = str(args.get("decode", "u16"))
        if decode not in ("u16", "i16", "u32", "i32", "f32"):
            raise ToolError("decode must be u16, i16, u32, i32 or f32")
        request = modbus.build_read(slave, _FUNCTIONS[kind], address, count, mode)
        out = modbus_exchange(args, request, mode)
        response = out.pop("response", None)
        if response is not None:
            data = response.get("data", b"")
            if kind in ("coils", "discrete"):
                bits = [bool(data[i // 8] >> (i % 8) & 1) for i in range(count)]
                out["values"] = bits
            else:
                words = modbus.registers_from_response(response)
                out["registers"] = [f"0x{w:04X}" for w in words]
                out["values"] = decode_registers(words, decode, bool(args.get("swap_words")))
            out["address"] = address
        return out

    modbus_props = {
        "source": {"type": "string", "enum": [*SERIAL_SOURCES, "ethernet"]},
        "mode": {"type": "string", "enum": list(modbus.MODES), "description": "Default rtu."},
        "slave": {"type": "integer", "description": "Slave / unit id, default 1."},
        "timeout_ms": {"type": "integer"},
        "peer": {"type": "string", "description": "Server-mode client (ethernet)."},
    }
    add(
        "modbus_read",
        "Read Modbus coils, discrete inputs, holding or input registers through the open "
        "serial or network link and decode the reply (CRC/LRC checked, exception codes named). "
        "Uses only read function codes.",
        modbus_read,
        {
            **modbus_props,
            "table": {
                "type": "string",
                "enum": list(_FUNCTIONS),
                "description": "Default holding.",
            },
            "address": {"type": ["integer", "string"]},
            "count": {"type": "integer"},
            "decode": {
                "type": "string",
                "enum": ["u16", "i16", "u32", "i32", "f32"],
                "description": "How to combine registers (32-bit = two registers).",
            },
            "swap_words": {"type": "boolean", "description": "Low register word first."},
        },
        ("address",),
        ACCESS_CONTROL,
    )

    def modbus_write(args: dict[str, Any]) -> dict[str, Any]:
        slave, mode = modbus_common(args)
        address = to_int(args["address"], "address")
        if not 0 <= address <= 0xFFFF:
            raise ToolError("address must be 0-65535")
        kind = str(args.get("table", "holding"))
        values = args.get("values")
        if not isinstance(values, list) or not values:
            raise ToolError("values must be a non-empty list")
        if kind == "coils":
            bits = [bool(to_int(v, "values")) if not isinstance(v, bool) else v for v in values]
            if len(bits) > 1968:
                raise ToolError("at most 1968 coils per call")
            if len(bits) == 1:
                request = modbus.build_write_coil(slave, address, bits[0], mode)
            else:
                request = modbus.frame(mode, slave, modbus.build_pdu_write_coils(address, bits))
        elif kind == "holding":
            words = [to_int(v, "values") for v in values]
            if len(words) > 123 or any(not 0 <= w <= 0xFFFF for w in words):
                raise ToolError("values must be 16-bit and at most 123 registers")
            if len(words) == 1:
                request = modbus.build_write_register(slave, address, words[0], mode)
            else:
                request = modbus.build_write_registers(slave, address, words, mode)
        else:
            raise ToolError("table must be holding or coils")
        return modbus_exchange(args, request, mode)

    add(
        "modbus_write",
        "Write Modbus holding registers or coils (single or multiple) and report the "
        "device's acknowledgement. Changes device state: only when the user asked for it.",
        modbus_write,
        {
            **modbus_props,
            "table": {"type": "string", "enum": ["holding", "coils"]},
            "address": {"type": ["integer", "string"]},
            "values": {"type": "array", "items": {"type": ["integer", "string", "boolean"]}},
        },
        ("address", "values"),
        ACCESS_CONTROL,
    )

    # ---- CAN / CANopen --------------------------------------------------

    def can_exchange_frame(node, request, cob_request, timeout_s, object_id):
        page = link_page("can")
        buf = ctx.buffer("can")
        cursor = buf.last_seq
        if not ctx.gui(lambda: page.lua_send_frame(cob_request, request.hex(" "), False, False)):
            raise ToolError("CAN link is not open")
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            records, lost = buf.read(cursor, 1000, [KIND_RX])
            if lost:
                raise ToolError("CAN capture overflow")
            for record in records:
                cursor = record.seq
                if record.peer == f"{canopen.SDO_SERVER_BASE + node:03X}" and canopen.matches_sdo(
                    request, record.data, object_id
                ):
                    return record.data
            time.sleep(0.01)
        raise ToolError(f"No matching SDO reply from node {node} within {timeout_s:g} s")

    def sdo_args(args: dict[str, Any]) -> tuple[int, int, int, float]:
        node = to_int(args["node"], "node")
        index = to_int(args["index"], "index")
        sub = to_int(args.get("subindex", 0), "subindex")
        if not 1 <= node <= 127 or not 0 <= index <= 0xFFFF or not 0 <= sub <= 0xFF:
            raise ToolError("node 1-127, index 0-0xFFFF, subindex 0-0xFF")
        timeout_s = min(max(int(args.get("timeout_ms", 1000)), 100), 10_000) / 1000.0
        return node, index, sub, timeout_s

    def canopen_sdo_read(args: dict[str, Any]) -> dict[str, Any]:
        node, index, sub, timeout_s = sdo_args(args)
        cob, request = canopen.sdo_read_request(node, index, sub)
        object_id = request[1:4]
        first = can_exchange_frame(node, request, cob, timeout_s, object_id)
        if first[0] == canopen.SDO_ABORT:
            result = canopen.parse_sdo_response(first)
            raise ToolError(f"SDO abort: {result.error}")
        segmented, size, value = canopen.parse_sdo_upload_initiate(first)
        out: dict[str, Any] = {"node": node, "index": f"0x{index:04X}", "subindex": sub}
        if not segmented:
            out["data_hex"] = value.hex(" ").upper()
            out["value_u32_le"] = int.from_bytes(value, "little") if value else 0
            return out
        if size > _SDO_TOTAL_LIMIT:
            raise ToolError(f"object is {size} bytes; limit {_SDO_TOTAL_LIMIT}")
        data = bytearray()
        toggle = 0
        while True:
            cob, request = canopen.sdo_upload_segment_request(node, toggle)
            segment = canopen.parse_sdo_segment(
                can_exchange_frame(node, request, cob, timeout_s, object_id)
            )
            if not segment.ok:
                raise ToolError(f"segmented SDO failed: {segment.error}")
            data.extend(segment.data)
            if len(data) > _SDO_TOTAL_LIMIT or (size and len(data) > size):
                raise ToolError("segmented SDO exceeded the size limit")
            if segment.last:
                if first[0] & 1 and len(data) != size:
                    raise ToolError("SDO upload length mismatch")
                break
            toggle ^= 1
        out["segmented"] = True
        out["size"] = len(data)
        out["data_hex"] = bytes(data).hex(" ").upper()
        out["data_text"] = bytes(data).decode("ascii", errors="replace")
        return out

    sdo_props = {
        "node": {"type": "integer", "description": "Node id 1-127."},
        "index": {"type": ["integer", "string"], "description": "Object index, e.g. 0x1008."},
        "subindex": {"type": "integer"},
        "timeout_ms": {"type": "integer"},
    }
    add(
        "canopen_sdo_read",
        "Read a CANopen object by SDO (expedited and segmented upload, e.g. device name "
        "strings). Needs the CAN link open.",
        canopen_sdo_read,
        sdo_props,
        ("node", "index"),
        ACCESS_CONTROL,
    )

    def canopen_sdo_write(args: dict[str, Any]) -> dict[str, Any]:
        node, index, sub, timeout_s = sdo_args(args)
        if "data" in args:
            raw = hex_bytes(str(args["data"]))
        elif "value" in args:
            size = int(args.get("size", 4))
            if size not in (1, 2, 3, 4):
                raise ToolError("size must be 1-4 bytes")
            value = to_int(args["value"], "value")
            try:
                raw = canopen.encode_uint(value & ((1 << (8 * size)) - 1), size)
            except OverflowError as exc:
                raise ToolError(str(exc)) from exc
        else:
            raise ToolError("give value (integer) or data (hex bytes, 1-4)")
        if not 1 <= len(raw) <= 4:
            raise ToolError("only expedited writes of 1-4 bytes are supported")
        cob, request = canopen.sdo_write_request(node, index, sub, raw)
        reply = can_exchange_frame(node, request, cob, timeout_s, request[1:4])
        result = canopen.parse_sdo_response(reply)
        if not result.ok:
            raise ToolError(f"SDO write rejected: {result.error}")
        return {"ok": True, "node": node, "index": f"0x{index:04X}", "subindex": sub}

    add(
        "canopen_sdo_write",
        "Write a CANopen object by expedited SDO (1-4 bytes) and check the node's confirmation.",
        canopen_sdo_write,
        {
            **sdo_props,
            "value": {"type": ["integer", "string"]},
            "size": {"type": "integer", "description": "Bytes of value (1-4, default 4)."},
            "data": {"type": "string", "description": "Hex bytes instead of value."},
        },
        ("node", "index"),
        ACCESS_CONTROL,
    )

    def canopen_nmt(args: dict[str, Any]) -> dict[str, Any]:
        command = str(args["command"])
        node = to_int(args.get("node", 0), "node")
        if not 0 <= node <= 127:
            raise ToolError("node must be 0-127 (0 = all)")
        page = ctx.page("can")
        if not ctx.gui(lambda: page.lua_nmt(command, node)):
            raise ToolError("CAN link is not open or the NMT command is unknown")
        return {"sent": True, "command": command, "node": node}

    add(
        "canopen_nmt",
        "Send a CANopen NMT command (start, stop, preop, reset, reset_comm). node 0 = all nodes.",
        canopen_nmt,
        {
            "command": {
                "type": "string",
                "enum": ["start", "stop", "preop", "reset", "reset_comm"],
            },
            "node": {"type": "integer"},
        },
        ("command",),
        ACCESS_CONTROL,
    )

    def can_heartbeats(_args: dict[str, Any]) -> dict[str, Any]:
        rows = ctx.gui(ctx.page("can").mcp_heartbeats)
        return {"nodes": rows, "count": len(rows)}

    add(
        "can_heartbeats",
        "CANopen nodes seen on the bus with their last NMT state and how long ago "
        "(boot-up/heartbeat frames).",
        can_heartbeats,
    )

    def can_decode(args: dict[str, Any]) -> dict[str, Any]:
        from etools.core.dbc import load_dbc

        raw_path = str(args.get("dbc_path") or "").strip()
        if raw_path:
            try:
                database = load_dbc(ctx.path_policy().resolve_input(raw_path, "dbc"))
            except OSError as exc:
                raise ToolError(f"cannot read the DBC: {exc}") from exc
        else:
            database = ctx.gui(lambda: ctx.page("can").dbc_database)
            if database is None:
                raise ToolError(
                    "no DBC is loaded in the CAN tool; pass dbc_path (a .dbc in a folder "
                    "agents may read, see get_file_roots)"
                )
        frames: list[tuple[int, bytes, bool, int | None]] = []
        if "frames" in args:
            for item in args["frames"][:200]:
                frames.append(
                    (
                        to_int(item["id"], "id"),
                        hex_bytes(str(item.get("data", ""))),
                        bool(item.get("extended", False)),
                        None,
                    )
                )
        else:
            records, _lost = ctx.buffer("can").read(
                int(args["after_seq"]) if "after_seq" in args else 0,
                min(max(int(args.get("limit", 100)), 1), 500),
                [KIND_RX],
                tail="after_seq" not in args,
            )
            for record in records:
                try:
                    frames.append(
                        (int(record.peer, 16), record.data, len(record.peer) > 3, record.seq)
                    )
                except ValueError:
                    continue
        rows = []
        unknown: set[int] = set()
        for frame_id, data, extended, seq in frames:
            signals = database.decode(frame_id, data, is_extended=extended)
            if not signals:
                unknown.add(frame_id)
                continue
            row: dict[str, Any] = {
                "id": f"0x{frame_id:X}",
                "message": signals[0].message,
                "signals": {s.name: {"value": round(s.value, 6), "unit": s.unit} for s in signals},
            }
            if seq is not None:
                row["seq"] = seq
            rows.append(row)
        return {
            "decoded": rows,
            "undecodable_ids": sorted(f"0x{i:X}" for i in unknown),
            "next_seq": frames[-1][3] if frames and frames[-1][3] is not None else None,
        }

    add(
        "can_decode",
        "Decode CAN frames into named, scaled signals with a DBC: either the newest captured "
        "RX frames of the CAN tool (after_seq/limit) or explicit frames. Uses the DBC loaded in "
        "the CAN tool unless dbc_path is given.",
        can_decode,
        {
            "frames": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": ["integer", "string"]},
                        "data": {"type": "string"},
                        "extended": {"type": "boolean"},
                    },
                },
            },
            "after_seq": {"type": "integer"},
            "limit": {"type": "integer"},
            "dbc_path": {"type": "string"},
        },
    )

    # ---- helpers that need no hardware -------------------------------------

    def util_checksum(args: dict[str, Any]) -> dict[str, Any]:
        algorithm = str(args["algorithm"]).lower()
        if algorithm not in ALGORITHMS or algorithm == "none":
            raise ToolError(
                f"algorithm must be one of {', '.join(a for a in ALGORITHMS if a != 'none')}"
            )
        raw = payload({**args, "line_ending": "none"})
        check = compute_checksum(raw, algorithm)
        return {
            "algorithm": algorithm,
            "checksum_hex": check.hex(" ").upper(),
            "checksum_value_le": int.from_bytes(check, "little"),
            "checksum_value_be": int.from_bytes(check, "big"),
            "frame_with_checksum_hex": (raw + check).hex(" ").upper(),
        }

    add(
        "util_checksum",
        "Compute the XOR / SUM / CRC8 / CRC16 (Modbus, CCITT) / CRC32 trailer ETools uses for "
        "serial frames. Returns the bytes in wire order. No device is touched.",
        util_checksum,
        {
            "data": {"type": "string"},
            "mode": {"type": "string", "enum": ["text", "hex"]},
            "algorithm": {"type": "string", "enum": [a for a in ALGORITHMS if a != "none"]},
        },
        ("data", "algorithm"),
    )

    def util_convert(args: dict[str, Any]) -> dict[str, Any]:
        if "hex" in args:
            raw = hex_bytes(str(args["hex"]), "hex")
            if not 1 <= len(raw) <= 8:
                raise ToolError("give 1-8 bytes")
            out: dict[str, Any] = {
                "bytes": raw.hex(" ").upper(),
                "ascii": "".join(chr(b) if 32 <= b < 127 else "." for b in raw),
            }
            for order, tag in (("little", "le"), ("big", "be")):
                for signed in (False, True):
                    out[f"{'i' if signed else 'u'}{len(raw) * 8}_{tag}"] = int.from_bytes(
                        raw, order, signed=signed
                    )
                if len(raw) in (4, 8):
                    code = ("<" if order == "little" else ">") + ("f" if len(raw) == 4 else "d")
                    out[f"float{len(raw) * 8}_{tag}"] = struct.unpack(code, raw)[0]
            return out
        if "value" not in args:
            raise ToolError("give hex (bytes to interpret) or value (number to encode)")
        kind = str(args.get("type", "u32"))
        codes = {
            "u8": "B",
            "i8": "b",
            "u16": "H",
            "i16": "h",
            "u32": "I",
            "i32": "i",
            "u64": "Q",
            "i64": "q",
            "f32": "f",
            "f64": "d",
        }
        if kind not in codes:
            raise ToolError(f"type must be one of {', '.join(codes)}")
        value: Any = float(args["value"]) if kind[0] == "f" else to_int(args["value"], "value")
        result: dict[str, Any] = {"type": kind}
        try:
            result["little_endian_hex"] = struct.pack("<" + codes[kind], value).hex(" ").upper()
            result["big_endian_hex"] = struct.pack(">" + codes[kind], value).hex(" ").upper()
        except struct.error as exc:
            raise ToolError(f"value does not fit {kind}: {exc}") from exc
        return result

    add(
        "util_convert",
        "Convert between bytes and numbers: give hex (1-8 bytes) to see every integer/float "
        "interpretation in both byte orders, or value+type to get the bytes. Pure computation.",
        util_convert,
        {
            "hex": {"type": "string"},
            "value": {"type": ["number", "string"]},
            "type": {
                "type": "string",
                "enum": ["u8", "i8", "u16", "i16", "u32", "i32", "u64", "i64", "f32", "f64"],
            },
        },
    )

    # ---- SSH / SFTP (the Terminal tool's open session) -------------------------

    def ssh_link() -> Any:
        page = ctx.page("terminal")
        link = page.ssh_link
        if not link.is_connected:
            raise ToolError("no SSH session is open in the Terminal tool")
        return link

    def sftp_list(args: dict[str, Any]) -> dict[str, Any]:
        link = ssh_link()
        path = str(args.get("path") or ".")
        try:
            rows = link.sftp_listdir(path)
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"cannot list {path}: {exc}") from exc
        shown = rows[:500]
        return {
            "path": path,
            "entries": [{"name": n, "kind": k, "size": s} for n, k, s in shown],
            "truncated": len(rows) > len(shown),
        }

    add(
        "sftp_list",
        "List a remote directory over the SSH session open in the Terminal tool.",
        sftp_list,
        {"path": {"type": "string", "description": "Remote directory, default home."}},
    )

    def sftp_get(args: dict[str, Any]) -> dict[str, Any]:
        link = ssh_link()
        remote = str(args["remote_path"])
        name = str(args.get("save_as") or remote.rsplit("/", 1)[-1] or "remote_file")
        target = ctx.path_policy().output_path(name, ".txt")

        def guard(done: int, _total: int) -> None:
            if done > MAX_SFTP_BYTES:
                raise ToolError(f"file is larger than {MAX_SFTP_BYTES // (1024 * 1024)} MiB")

        def work(job: Any) -> dict[str, Any]:
            def progress(done: int, total: int) -> None:
                guard(done, total)
                if job.cancelled:
                    raise ToolError("cancelled")
                if total:
                    job.update(done * 100 // total, f"{done} of {total} bytes")

            try:
                link.sftp_download(remote, str(target), progress)
            except ToolError:
                target.unlink(missing_ok=True)
                raise
            except Exception as exc:  # noqa: BLE001
                target.unlink(missing_ok=True)
                raise ToolError(f"download failed: {exc}") from exc
            return {"saved_to": str(target), "bytes": target.stat().st_size}

        return ctx.run_job("sftp", f"download {remote}", work, args, wait_s=60.0)

    add(
        "sftp_get",
        "Download a remote file over the Terminal tool's SSH session into ETools' output "
        "folder (agents can then read it with the file paths from get_file_roots).",
        sftp_get,
        {
            "remote_path": {"type": "string"},
            "save_as": {"type": "string", "description": "Local file name (.txt .log .bin ...)."},
            "async": {"type": "boolean"},
        },
        ("remote_path",),
        ACCESS_CONTROL,
    )
