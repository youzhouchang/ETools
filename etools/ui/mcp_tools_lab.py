"""Protocol inspection, sequence analysis and offline recording tools."""

from __future__ import annotations

import time
from dataclasses import asdict
from functools import lru_cache, wraps

from etools.core import proto_codec as codec
from etools.core.mcp_server import ACCESS_CONTROL, ToolError
from etools.core.timeline_capture import CaptureIndex, file_key, read_capture
from etools.core.transactions import Transactions
from etools.ui.mcp_common import collect_rx, hex_bytes

STRING = {"type": "string"}
NUMBER = {"type": "integer"}
SCHEMA = {"schema": {**STRING, "description": "Allowed local .proto path."}}
MESSAGE = {**SCHEMA, "message": {**STRING, "description": "Fully qualified message name."}}
FRAME = {
    "framing": {
        **STRING,
        "enum": ["raw", "detex"],
        "description": "Default raw. detex checks length and CRC32.",
    }
}
ENCODE = {
    **MESSAGE,
    **FRAME,
    "fields": {"type": "object", "description": "Protobuf JSON object. Use base64 for bytes."},
}


def event_view(e):
    return {
        "seq": e.seq,
        "elapsed_us": e.elapsed_us,
        "utc": e.utc[:64],
        "source": e.source,
        "direction": e.direction,
        "peer": e.peer[:96],
        "slot": e.slot,
        "group": e.group,
        "session": e.session,
        "label": e.label[:96],
        "size": len(e.data),
        "hex": e.data[:128].hex(" "),
        "truncated": len(e.data) > 128,
    }


def report(pairs, peer="", limit=20, *, sessions=None):
    ports = {}
    for port, t in pairs.stats.items():
        if peer and peer != port:
            continue
        if sessions is not None:
            if port not in sessions or pairs.sessions.get(port) != sessions[port]:
                continue
            t = pairs.session_totals(port)
        ports[port] = {
            "sent": t.sent,
            "received": t.received,
            "matched": t.matched,
            "pending": t.sent - t.matched - t.timeout,
            "timeouts": t.timeout,
            "loss_pct": t.loss,
            "crc_errors": t.crc,
            "crc_error_pct": 100 * t.crc / max(1, t.received),
            "malformed": t.malformed,
            "failed": t.failed,
            "unmatched": t.unmatched,
            "reordered": t.reordered,
            "p95_ms": t.p95,
            "mean_ms": sum(t.times) / len(t.times) if t.times else None,
        }
    rows = []
    for row in reversed(pairs.rows):
        if not peer or row.port == peer:
            rows.append(asdict(row))
            if len(rows) >= limit:
                break
    return {
        "configured": bool(pairs.types),
        "timeout_ms": pairs.timeout_ms,
        "ports": ports,
        "recent": rows,
    }


def describe(cls):
    from google.protobuf.descriptor_pb2 import FieldDescriptorProto

    fields = []
    for f in cls.DESCRIPTOR.fields:
        item = {
            "name": f.name,
            "number": f.number,
            "type": FieldDescriptorProto.Type.Name(f.type)[5:],
            "repeated": f.is_repeated,
            "required": f.is_required,
        }
        if f.message_type:
            item["message"] = f.message_type.full_name
            item["map"] = f.message_type.GetOptions().map_entry
        if f.enum_type:
            item["enum"] = {v.name: v.number for v in f.enum_type.values}
        if f.containing_oneof:
            item["oneof"] = f.containing_oneof.name
        fields.append(item)
    return fields


def parse_fields(cls, fields):
    from google.protobuf.json_format import ParseDict, ParseError

    try:
        msg = ParseDict(fields, cls())
        if not msg.IsInitialized():
            raise ValueError("Missing required fields")
        return msg
    except (ParseError, TypeError, ValueError) as exc:
        raise ToolError(f"Invalid protobuf fields: {exc}") from exc


def view(msg):
    from google.protobuf.json_format import MessageToDict

    return MessageToDict(
        msg, preserving_proto_field_name=True, always_print_fields_with_no_presence=True
    )


def register(ctx, register_tool):
    def add(name, description, handler, *schema):
        @wraps(handler)
        def safe(args):
            try:
                return handler(args)
            except (ValueError, OSError) as exc:
                raise ToolError(str(exc)) from exc

        register_tool(name, description, safe, *schema)

    center = ctx.window.activity

    def inspect_frame(args):
        from etools.core.protocol_lab import WireDecoder, frame_for_event

        events, index, settings, proto, tx_proto, db = ctx.gui(
            lambda: (
                tuple(center.timeline.events),
                center.timeline.frame_index,
                center.layout_options,
                center.layout_proto,
                center.pairs.types.get("TX"),
                ctx.window.can_page.dbc_database,
            )
        )
        event = next((e for e in events if e.seq == args["seq"]), None)
        if not event:
            raise ToolError("Event not retained. Check timeline_read or capture_replay.")
        result = {"event": event_view(event), "fields": {}}
        if event.source == "can":
            if not db:
                raise ToolError("Load a DBC file first")
            fields = db.decode(int(event.peer, 16), event.data, is_extended=len(event.peer) == 8)
            result["fields"] = {
                f"{s.message}.{s.name} {s.unit}".strip(): s.value for s in fields[:128]
            }
            ranges = db.byte_ranges(int(event.peer, 16), is_extended=len(event.peer) == 8)
            result["byte_ranges"] = {
                f"{s.message}.{s.name} {s.unit}".strip(): ranges[s.name] for s in fields[:128]
            }
            result["truncated"] = len(fields) > 128
            result["ok"] = bool(fields)
            return result
        if event.source != "serial" or not settings:
            raise ToolError("Select a serial event and apply a protocol layout first")
        if event.direction == "TX" and settings[0].strip() == codec.DETEX_LAYOUT:
            proto = tx_proto
            if proto is None:
                raise ToolError("DeteXLight Request type unavailable. Check the applied schema.")
        decoder = WireDecoder(*settings, proto=proto)
        raw, ref = frame_for_event(events, event, decoder, index)
        if not ref:
            return {**result, "ok": False, "error": "No valid complete frame overlaps this event"}
        decoder.inspect(raw)
        result.update(
            ok=True,
            end_seq=ref[0],
            end_offset=ref[1],
            frame_hex=raw.hex(" "),
            fields={k: str(v)[:128] for _, k, _, v in decoder.rows[:96]},
            byte_ranges={
                k: (pos, pos + len(raw)) for pos, k, raw, _ in decoder.rows[:96] if pos is not None
            },
            truncated=len(decoder.rows) > 96,
        )
        return result

    add(
        "frame_inspect",
        "Inspect the first matching serial frame or CAN signals for a retained "
        "timeline seq using the applied protocol layout or DBC. byte_ranges gives "
        "zero-based [start, end) in the full frame. No writes.",
        inspect_frame,
        {"seq": NUMBER},
        ("seq",),
    )

    def path(args):
        return ctx.path_policy().resolve_input(args["schema"], "proto")

    def inspect(args):
        schema = path(args)
        if args.get("message"):
            return {
                "message": args["message"],
                "fields": describe(codec.message_class(schema, args["message"])),
            }
        return {"messages": codec.message_names(schema)}

    add(
        "protobuf_schema",
        "List message names, or inspect fields, nested types, enums and oneofs.",
        inspect,
        MESSAGE,
        ("schema",),
    )

    def encode(args):
        cls = codec.message_class(path(args), args["message"])
        raw = parse_fields(cls, args["fields"]).SerializeToString(deterministic=True)
        return codec.wrap_detex(raw) if args.get("framing") == "detex" else raw

    def encode_hex(args):
        raw = encode(args)
        if len(raw) > 16384:
            raise ToolError("Encoded frame exceeds 16 KiB")
        return {"hex": raw.hex(" "), "bytes": len(raw)}

    def decode(args):
        cls = codec.message_class(path(args), args["message"])
        raw = hex_bytes(args["hex"])
        if args.get("framing") == "detex":
            raw = codec.unwrap_detex(raw)
        return {"fields": view(codec.decode(cls, raw))}

    add(
        "protobuf_encode",
        "Serialize JSON fields into wire hex without sending.",
        encode_hex,
        ENCODE,
        ("schema", "message", "fields"),
    )
    add(
        "protobuf_decode",
        "Decode wire hex into JSON fields. detex rejects invalid CRC.",
        decode,
        {**MESSAGE, **FRAME, "hex": STRING},
        ("schema", "message", "hex"),
    )

    def transact(args):
        schema = path(args)
        detex = args.get("framing") == "detex"
        reply = codec.message_class(schema, args["reply"])
        raw = encode(args)
        if not 0 < len(raw) <= 16384:
            raise ToolError("Frame must be 1..16384 bytes")
        seq = None
        if detex:
            if (args["message"], args["reply"]) != (
                codec.DETEX_PACKAGE + "Request",
                codec.DETEX_PACKAGE + "DeviceMessage",
            ):
                raise ToolError("detex requires Request and DeviceMessage")
            seq = codec.decode(
                codec.message_class(schema, args["message"]), codec.unwrap_detex(raw)
            ).seq
            response_field = reply.DESCRIPTOR.fields_by_name.get("response")
            if (
                not response_field
                or response_field.is_repeated
                or not response_field.message_type
                or not {"seq", "error"} <= set(response_field.message_type.fields_by_name)
            ):
                raise ToolError("Invalid DeteXLight response schema")
            if not seq:
                raise ToolError("Use a nonzero seq")
        source = args.get("source", "serial")
        mark = ctx.buffer(source).last_seq
        start = time.monotonic()
        ctx.serial_write(ctx.page(source), raw)
        found = None
        errors = 0
        pos = 0

        def match(data):
            nonlocal found, errors, pos
            while True:
                i = data.find(b"\xa5\x5a\x01", pos)
                if i < 0 or len(data) < i + 5:
                    return False
                n = int.from_bytes(data[i + 3 : i + 5], "little")
                pos = i + 1
                if not 1 <= n <= 512:
                    continue
                if len(data) < i + 9 + n:
                    pos = i
                    return False
                try:
                    msg = codec.decode(reply, codec.unwrap_detex(data[i : i + 9 + n]))
                except ValueError:
                    errors += 1
                    continue
                pos = i + 9 + n
                if msg.HasField("response") and msg.response.seq == seq:
                    found = msg
                    return True

        data, cursor, reason = collect_rx(
            ctx,
            source,
            mark,
            complete=match if detex else None,
            timeout_s=min(30000, max(50, args.get("timeout_ms", 2000))) / 1000,
            idle_s=0 if detex else 0.1,
            max_bytes=65536,
        )
        result = {
            "source": source,
            "sent_bytes": len(raw),
            "after_seq": mark,
            "next_seq": cursor,
            "elapsed_ms": round((time.monotonic() - start) * 1000, 2),
            "stopped_because": reason,
            "invalid_frames": errors,
            "seq": seq,
            "ok": False,
        }
        if not detex and data and reason == "idle":
            try:
                found = codec.decode(reply, data)
            except ValueError as exc:
                result["error"] = str(exc)
        if found is not None:
            result.update(fields=view(found), ok=not detex or not found.response.error)
        else:
            result.setdefault("error", "No complete matching reply. Check traffic before retrying.")
        return result

    add(
        "protobuf_transact",
        "Send once over serial. detex matches response.seq and CRC. Raw expects one reply "
        "ending in 100 ms silence. Check ok before retrying.",
        transact,
        {**ENCODE, "reply": STRING, "timeout_ms": NUMBER},
        ("schema", "message", "fields", "reply"),
        ACCESS_CONTROL,
    )

    def analyze(args):
        peer = args.get("peer", "")
        limit = min(50, max(1, args.get("limit", 20)))
        if not args.get("schema"):
            return ctx.gui(lambda: report(center.pairs, peer, limit))
        pairs = Transactions(min(60000, max(1, args.get("timeout_ms", 500))))
        pairs.configure(path(args))
        events, now, dropped = ctx.gui(
            lambda: (
                tuple(center.timeline.events),
                (time.monotonic_ns() - center.timeline.origin) // 1000,
                center.timeline.dropped,
            )
        )
        for event in events:
            pairs.feed(event)
        pairs.advance(now)
        return {**report(pairs, peer, limit), "dropped": dropped, "scope": "retained_timeline"}

    add(
        "transactions_read",
        "DeteXLight per-port seq, latency (ms), loss and CRC statistics. Default live UI. "
        "Supply schema to recompute retained timeline without changing UI.",
        analyze,
        {**SCHEMA, "peer": STRING, "limit": NUMBER, "timeout_ms": NUMBER},
    )

    recording = None

    def capture(args):
        nonlocal recording
        action = args["action"]

        def change():
            nonlocal recording
            if action == "start":
                if center.recorder is not None:
                    raise ToolError("Already recording or finishing")
                target = ctx.path_policy().output_path("session.etlog")
                center.start_recording(target, exclusive=True)
                recording = (center.recorder, target)
            elif not recording:
                raise ToolError("No MCP recording")
            elif center.recorder is recording[0]:
                center.stop_recording()
            return recording

        writer, target = ctx.gui(change)
        if action == "stop":
            writer.thread.join(timeout=10)
            ctx.gui(center._check_disk)
        return {
            "recording": not writer.done.is_set(),
            "finishing": writer.done.is_set() and writer.thread.is_alive(),
            "path": str(target),
            "events": writer.count,
            "error": writer.error,
        }

    add(
        "capture_record",
        "Start or stop an MCP-owned .etlog recording across all links in the output folder.",
        capture,
        {"action": {**STRING, "enum": ["start", "stop"]}},
        ("action",),
        ACCESS_CONTROL,
    )

    index = CaptureIndex()

    @lru_cache(maxsize=4)
    def summary(file, stamp, types, timeout):
        pairs = Transactions(timeout)
        pairs.types = dict(types)
        last = 0
        for event in read_capture(file):
            last = event.elapsed_us
            pairs.feed(event)
        pairs.advance(last, finish=True)
        return report(pairs, limit=10)

    def replay(args):
        file = ctx.path_policy().resolve_input(args["path"], "capture")
        after = max(0, args.get("after_seq", 0))
        limit = min(24, max(1, args.get("limit", 20)))
        rows = []
        more = False
        for e in read_capture(file, index=index, after=after):
            if e.elapsed_us < args.get("start_us", 0):
                continue
            if len(rows) == limit:
                more = True
                break
            rows.append(event_view(e))
        result = {"events": rows, "has_more": more, "next_seq": rows[-1]["seq"] if rows else after}
        if args.get("schema"):
            pairs = Transactions(min(60000, max(1, args.get("timeout_ms", 500))))
            pairs.configure(path(args))
            result["whole_capture"] = summary(
                file, file_key(file.stat()), tuple(pairs.types.items()), pairs.timeout_ms
            )
        return result

    add(
        "capture_replay",
        "Offline .etlog playback in host order. Seek by start_us or pass next_seq as "
        "after_seq. Optional schema computes whole-file DeteXLight stats, pending at EOF "
        "count as timeouts. Never transmits.",
        replay,
        {
            "path": STRING,
            **SCHEMA,
            "start_us": NUMBER,
            "after_seq": NUMBER,
            "limit": NUMBER,
            "timeout_ms": NUMBER,
        },
        ("path",),
    )


def bench_diagnostics(ctx, args):
    """Evaluate ordered checks against a single GUI snapshot, without operating a link."""
    from etools.core.bench_plan import SLOTS, GroupWindow

    group = args.get("group", "")
    steps = args.get(
        "steps",
        ["links", "rx", "transactions", "suite"] if group else ["links", "transactions", "suite"],
    )
    if (
        not 1 <= len(steps) <= 4
        or any(s not in ("links", "rx", "transactions", "suite") for s in steps)
        or len(set(steps)) != len(steps)
    ):
        raise ToolError("Choose 1..4 distinct steps: links, rx, transactions, suite")
    if "rx" in steps and not group:
        raise ToolError("RX comparison requires a group from bench_list")

    def snapshot():
        center = ctx.window.activity
        keys = {
            slot: center.pages[slot].connection_key()
            for slot in SLOTS
            if slot in center.pages and (not group or center.groups.get(slot) == group)
        }
        links = {
            slot: {
                "open": key is not None,
                "port": key[0] if key else center.pages[slot]._selected_port(),
                "session": center.session_id(slot),
                "last_close_seq": center.last_close_seq.get(slot, 0),
            }
            for slot, key in keys.items()
        }
        sessions = {
            link["port"]: (slot, link["session"]) for slot, link in links.items() if link["open"]
        }
        report_data = ctx.plans.report
        if report_data and any(ctx.plans.connections.get(s) != k for s, k in keys.items()):
            report_data = {}
        return (
            links,
            tuple(center.timeline.events),
            report(center.pairs, limit=1, sessions=sessions),
            {
                k: report_data[k]
                for k in ("job_id", "suite", "state", "passed", "failed", "skipped", "ok")
                if k in report_data
            },
            (time.monotonic_ns() - center.timeline.origin) // 1000,
            center.timeline.dropped,
        )

    links, events, stats, suite, now, dropped = ctx.gui(snapshot)
    if not links:
        raise ToolError("Unknown group. Call bench_list.")
    checks = []
    for step in steps:
        if step == "links":
            offline = [s for s, x in links.items() if not x["open"]]
            state = "fail" if offline else "pass"
            detail = {"offline": offline}
        elif step == "rx":
            marker = next(
                (
                    e
                    for e in reversed(events)
                    if (
                        e.seq == args["after_seq"]
                        if "after_seq" in args
                        else e.source == "mark" and e.group == group
                    )
                ),
                None,
            )
            if not marker:
                raise ToolError(
                    "No retained anchor. Give after_seq or run group observation first."
                )
            try:
                window = GroupWindow(
                    group,
                    links,
                    marker,
                    bytes.fromhex(args.get("match_hex", "")),
                    args.get("window_ms", 2000),
                )
            except ValueError as exc:
                raise ToolError(str(exc)) from exc
            for slot, link in links.items():
                if link["last_close_seq"] >= marker.seq:
                    window.errors[slot] = "Serial connection changed. Start a new observation."
            for event in events:
                link = links.get(event.slot)
                if (
                    link
                    and event.session == link["session"]
                    and (not link["open"] or event.peer == link["port"])
                ):
                    window.feed(event)
            detail = window.result()
            state = "pass"
            if detail["missing"]:
                state = "fail" if window.errors or now >= window.deadline else "pending"
        elif step == "transactions":
            ports = {x["port"] for x in links.values()}
            detail = {p: v for p, v in stats["ports"].items() if p in ports}
            problems = ("timeouts", "crc_errors", "malformed", "failed", "unmatched")
            if any(v[k] for v in detail.values() for k in problems):
                state = "fail"
            elif any(v["pending"] for v in detail.values()):
                state = "pending"
            else:
                covered = len(detail) == len(links) and all(v["matched"] for v in detail.values())
                state = "pass" if covered else "unknown"
        else:
            detail = suite
            state = (
                "unknown"
                if not suite
                else "pending"
                if suite["state"] == "running"
                else "pass"
                if suite.get("ok")
                else "fail"
            )
        checks.append(dict(step=step, state=state, detail=detail))
    return dict(
        template="bench",
        group=group,
        slots=links,
        checks=checks,
        ok=all(c["state"] == "pass" for c in checks),
        timeline_dropped=dropped,
    )
