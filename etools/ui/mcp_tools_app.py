"""MCP tools about ETools itself: errors, log search, running work, jobs, allowed files."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from etools import config as app_config
from etools.core.diag_rules import diagnose_connection as run_rules
from etools.core.log_tail import search_log
from etools.core.mcp_server import ACCESS_CONTROL, ToolError
from etools.core.probe_io import PROBE_LOCK
from etools.core.serial_link import list_serial_ports
from etools.ui.mcp_common import McpContext
from etools.ui.mcp_tools_lab import event_view

Adder = Callable[..., None]

_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"]


def register(ctx: McpContext, add: Adder) -> None:
    window = ctx.window

    def timeline_read(args):
        def snapshot():
            timeline = window.activity.timeline
            return tuple(timeline.events), timeline.seq, timeline.dropped

        events, latest, dropped = ctx.gui(snapshot)
        after = args.get("after_seq")
        if after is not None and (after < 0 or after > latest):
            raise ToolError("Invalid timeline cursor. Omit after_seq to read the latest events.")
        limit = min(32, max(1, args.get("limit", 20)))
        rows = [
            e
            for e in events
            if e.seq > (after or 0)
            and (not args.get("source") or e.source == args["source"])
            and (not args.get("peer") or e.peer == args["peer"])
            and (not args.get("slot") or e.slot == args["slot"])
            and (not args.get("group") or e.group == args["group"])
        ]
        more = after is not None and len(rows) > limit
        rows = rows[-limit:] if after is None else rows[:limit]
        first = events[0].seq if events else latest + 1
        return {
            "next_seq": rows[-1].seq if more else latest,
            "has_more": more,
            "dropped": dropped,
            "data_lost_before_first": after is not None and after + 1 < first,
            "events": [event_view(e) for e in rows],
        }

    add(
        "timeline_read",
        "Read the latest cross-link events and marks in host order, "
        "or pass next_seq as after_seq (global timeline). Serial peer is the port path. "
        "First 128 bytes per event.",
        timeline_read,
        {
            "after_seq": {"type": "integer"},
            "limit": {"type": "integer", "description": "1–32"},
            "source": {"type": "string", "enum": ["serial", "can", "ethernet", "rtt", "mark"]},
            "peer": {"type": "string"},
            "slot": {"type": "string", "description": "Recorded serial slot, e.g. serial2."},
            "group": {"type": "string", "description": "Device group at capture time."},
        },
    )

    def dashboard_read(args):
        def snapshot():
            page = window.dashboard_page
            cards = page.canvas.cards
            now = time.monotonic()
            start = max(0, args.get("offset", 0))
            rows = []
            for card in cards[start : start + 32]:
                age = now - card.last_sample if card.last_sample is not None else None
                rows.append(
                    {
                        "title": card.spec.title[:128],
                        "bind": card.spec.bind[:128],
                        "unit": card.spec.unit[:64],
                        "value": card.samples[-1][1] if card.samples else None,
                        "display": card._value.text()[:256],
                        "level": card.level,
                        "age_s": round(age, 3) if age is not None else None,
                        "stale": age is None or age > card.STALE,
                    }
                )
            end = start + len(rows)
            return {
                "source": page.lua_source(),
                "paused": page.hold_btn.isChecked(),
                "cards": rows,
                "next_offset": end if end < len(cards) else None,
            }

        return ctx.gui(snapshot)

    add(
        "dashboard_read",
        "Read displayed dashboard values after scaling, units and alarms. "
        "Check paused and stale before interpreting. Up to 32 cards per page.",
        dashboard_read,
        {"offset": {"type": "integer"}},
    )

    # ---- errors and logs ------------------------------------------------

    def get_errors(args: dict[str, Any]) -> dict[str, Any]:
        if ctx.errors is None:
            raise ToolError("the error collector is not running")
        rows = ctx.errors.recent(
            min(max(int(args.get("limit", 30)), 1), 200),
            min_level=str(args.get("min_level", "WARNING")),
            after_seq=int(args.get("after_seq", 0)),
            category=str(args.get("category", "")),
            within_s=float(args.get("within_s", 0)),
        )
        categories: dict[str, int] = {}
        for row in rows:
            if row.category:
                categories[row.category] = categories.get(row.category, 0) + 1
        return {
            "count": len(rows),
            "next_seq": rows[-1].seq if rows else int(args.get("after_seq", ctx.errors.last_seq)),
            "categories": categories,
            "errors": [row.as_dict() for row in rows],
        }

    add(
        "get_errors",
        "Recent warnings and errors of ETools, each classified (target_absent, usb_busy, "
        "permission, serial_busy, timeout, ...) with its meaning and a suggested fix. Pass the "
        "returned next_seq as after_seq to see only new ones. Prefer this over reading the raw "
        "log when something failed.",
        get_errors,
        {
            "limit": {"type": "integer"},
            "min_level": {"type": "string", "enum": _LEVELS},
            "after_seq": {"type": "integer"},
            "category": {"type": "string"},
            "within_s": {"type": "number", "description": "Only the last N seconds."},
        },
    )

    def log_search(args: dict[str, Any]) -> dict[str, Any]:
        try:
            entries = search_log(
                app_config.get_log_dir() / "etools.log",
                str(args.get("query", "")),
                regex=bool(args.get("regex", False)),
                level=str(args.get("min_level", "DEBUG")),
                since_s=float(args.get("since_s", 0)),
                limit=min(max(int(args.get("limit", 100)), 1), 500),
                logger=str(args.get("logger", "")),
            )
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"invalid search: {exc}") from exc
        return {"count": len(entries), "log": "\n".join(entries)}

    add(
        "log_search",
        "Search the ETools application log by text or regex, level, logger name (for example "
        "'probe' or 'serial') and age. Entries are whole records with their tracebacks.",
        log_search,
        {
            "query": {"type": "string"},
            "regex": {"type": "boolean"},
            "min_level": {"type": "string", "enum": _LEVELS},
            "since_s": {"type": "number", "description": "Only the last N seconds."},
            "logger": {"type": "string"},
            "limit": {"type": "integer"},
        },
    )

    # ---- what is running --------------------------------------------------

    def probe_busy() -> bool:
        if PROBE_LOCK.acquire(blocking=False):
            PROBE_LOCK.release()
            return False
        return True

    def running_work() -> list[str]:
        """Names of everything currently using the probe or a long operation."""
        busy = ctx.gui(lambda: [row.name for row in window.activity.tasks()])
        if probe_busy():
            busy.append("debug probe in use")
        return busy

    def get_tasks(_args: dict[str, Any]) -> dict[str, Any]:
        from etools.ui.script_service import script_service

        service = script_service()
        gui = ctx.gui(
            lambda: {
                "script_running": bool(service.running),
                "activities": [
                    {"id": row.key, "name": row.name, "status": row.detail}
                    for row in window.activity.tasks()
                ],
                "program_busy": bool(getattr(getattr(window, "_runner", None), "busy", False)),
            }
        )
        return {
            "activities": gui["activities"],
            "script_running": gui["script_running"],
            "program_tool_busy": gui["program_busy"],
            "probe_locked": probe_busy(),
            "mcp_jobs": [j.snapshot(with_result=False) for j in ctx.jobs.running()],
            "busy_with": running_work(),
        }

    add(
        "get_tasks",
        "What ETools is doing right now: Program-tool operations, background tasks, MCP jobs, "
        "the Lua script, and whether the debug probe is in use. Check this when a probe "
        "call reports 'busy'.",
        get_tasks,
    )

    # ---- diagnosis ----------------------------------------------------------

    def diagnose_connection(_args: dict[str, Any]) -> dict[str, Any]:
        def gather() -> dict[str, Any]:
            serial = dict(window.serial_page.mcp_status())
            return {
                "probe_connected": bool(window.driver.connected),
                "state": window.driver.state.value,
                "serial": serial,
                "probes_found": len(window.service.last_probes),
                "target": getattr(window.driver.target_info, "target_override", ""),
            }

        facts = ctx.gui(gather)
        if facts["serial"].get("open"):
            port = str(facts["serial"].get("port") or "")
            for entry in list_serial_ports():
                if entry.device == port and entry.debug_probe:
                    facts["serial"]["debug_probe_port"] = True
        if ctx.errors is not None:
            facts["recent_errors"] = [r.as_dict() for r in ctx.errors.recent(20, within_s=600)]
        facts["busy_with"] = running_work()
        if facts["probe_connected"] and not probe_busy():
            try:
                with ctx.probe_lock(timeout=0.5):
                    state = window.service.core_state(False)
                facts["core_state"] = str(state.get("state") or state.get("status") or "")
            except Exception:  # noqa: BLE001 — best effort only
                pass
        return run_rules(facts)

    add(
        "diagnose_connection",
        "Explain why the debug probe cannot connect (or confirm it is healthy): checks for a "
        "missing probe, a serial port holding the target's reset line with DTR/RTS, busy "
        "operations, a halted core and the classified recent errors. Returns findings ordered "
        "by likelihood, each with a fix.",
        diagnose_connection,
    )

    # ---- files and jobs --------------------------------------------------------

    def get_file_roots(_args: dict[str, Any]) -> dict[str, Any]:
        info = ctx.path_policy().describe()
        info["readable_folders"] = [str(p) for p in ctx.path_policy().sibling_dirs()]
        info["note"] = (
            "Agents may read firmware/ELF/SVD/DBC/EDS/Lua/transfer files only from these places "
            "(only the files directly inside readable_folders). The user can add folders on the "
            "ETools MCP page. Files tools produce are written to output_dir."
        )
        return info

    add(
        "get_file_roots",
        "The folders agents may read files from and the folder where tools write their output "
        "files. Look here first when a tool refuses a path.",
        get_file_roots,
    )

    def job_status(args: dict[str, Any]) -> dict[str, Any]:
        return ctx.jobs.get(str(args["job_id"])).snapshot()

    add(
        "job_status",
        "State, progress and (when done) result of a long-running tool call that returned a "
        "job_id.",
        job_status,
        {"job_id": {"type": "string"}},
        ("job_id",),
    )

    def job_list(_args: dict[str, Any]) -> dict[str, Any]:
        return {"jobs": [j.snapshot(with_result=False) for j in ctx.jobs.all()]}

    add("job_list", "Recent MCP jobs (running and finished).", job_list)

    def job_cancel(args: dict[str, Any]) -> dict[str, Any]:
        job = ctx.jobs.cancel(str(args["job_id"]))
        return {**job.snapshot(with_result=False), "note": "cancel requested"}

    add(
        "job_cancel",
        "Ask a running job to stop at its next safe point. A flash operation cannot be "
        "interrupted halfway; the chip may need reprogramming after cancelling one.",
        job_cancel,
        {"job_id": {"type": "string"}},
        ("job_id",),
        ACCESS_CONTROL,
    )
