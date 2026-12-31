"""One Lua suite runner and result stream shared by desktop and MCP."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from datetime import datetime, timezone

from PySide6.QtCore import QObject, Qt, Signal, Slot

from etools.core.bench_plan import SLOTS
from etools.core.mcp_server import ToolError

MAX_OUTPUT_CHARS = 64 * 1024


class _Recorder(QObject):
    """Collects the script's log lines and its final result (thread safe)."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._lines: deque[str] = deque()
        self._size = 0
        self._truncated = False
        self.expected = self._tail = ""
        self.matched = True
        self.ended = 0.0
        self.total = self.failed = 0
        self.failure = ""
        self.finished: tuple[bool, str] | None = None

    def start(self, expected="") -> None:
        with self._lock:
            self._lines.clear()
            self.expected = expected
            self.matched = not expected
            self._tail = ""
            self._size = 0
            self._truncated = False
            self.ended = 0.0
            self.finished = None
            self.total = self.failed = 0
            self.failure = ""

    @Slot(int, str, bool, float, str)
    def case(self, index, name, ok, duration, detail):
        with self._lock:
            self.total += 1
            if not ok:
                self.failed += 1
                self.failure = f"{name}: {detail}"[:160]

    def summary(self):
        with self._lock:
            return {"total": self.total, "failed": self.failed, "last_failure": self.failure}

    @Slot(str)
    def log(self, line: str) -> None:
        with self._lock:
            line = str(line)
            if not self.matched:
                data = self._tail + ("\n" if self._lines else "") + line
                self.matched = self.expected in data
                self._tail = data[-len(self.expected) :]
            if len(line) > MAX_OUTPUT_CHARS:
                line = line[-MAX_OUTPUT_CHARS:]
                self._truncated = True
            self._lines.append(line)
            self._size += len(line) + 1
            while self._size > MAX_OUTPUT_CHARS + 1 or len(self._lines) > 2000:
                self._size -= len(self._lines.popleft()) + 1
                self._truncated = True

    @Slot(bool, str)
    def done(self, ok: bool, message: str) -> None:
        with self._lock:
            self.ended = time.monotonic()
            self.finished = (bool(ok), str(message))

    def output(self) -> tuple[str, bool]:
        with self._lock:
            text = "\n".join(self._lines)
            return text, self._truncated


class PlanRunner(QObject):
    """Hold the serial reservation across repeats, including gaps between Lua workers."""

    changed = Signal()

    def __init__(self, ctx):
        super().__init__(ctx.window)
        self.ctx = ctx
        self.service = ctx.window.script_page.svc
        self.recorder = _Recorder(self)
        # Only touch locked recorder data from the Lua worker.
        for signal, callback in (
            (self.service.log, self.recorder.log),
            (self.service.case, self.recorder.case),
            (self.service.done, self.recorder.done),
        ):
            signal.connect(callback, Qt.DirectConnection)
        self.report = {}
        self.job = None
        self.connections = {}
        ctx.window.activity.serial_closed.connect(self._closed)

    def _connections(self):
        pages = self.ctx.window.activity.pages
        return {
            slot: key
            for slot in SLOTS
            if slot in pages and (key := pages[slot].connection_key()) is not None
        }

    def _closed(self, slot):
        if self.service.plan is not None and slot in self.connections:
            self.service.host.stop()

    def resolve(self, args):
        if "suite" not in args:
            return args
        if "cases" in args:
            raise ToolError("Choose suite or cases")
        plan = self.ctx.window.activity.suites.get(args["suite"])
        if plan is None:
            raise ToolError("Unknown suite. Call bench_list.")
        return {**plan, **{k: v for k, v in args.items() if k != "suite"}}

    def page(self, args):
        report = self.report
        if not report or args.get("job_id", report["job_id"]) != report["job_id"]:
            raise ToolError("No matching test report")
        offset = max(0, args.get("offset", 0))
        limit = min(32, max(1, args.get("limit", 20)))
        end = offset + limit
        return {
            **{k: v for k, v in report.items() if k != "samples"},
            "rows": report["rows"][offset:end],
            "next_offset": end if end < len(report["rows"]) else None,
        }

    def start(self, config, cases, *, name="", remote=False):
        if self.service.running or not self.service.host.wait(0):
            raise ToolError("A script is already running")
        if getattr(self.ctx.window, "_close_approved", False) or self.ctx.window.workflow_active:
            raise ToolError("Workbench busy")
        total = len(cases) * config.get("repeat", 1)
        connections = self._connections()
        self.ctx.sessions.reserve("*")
        try:
            job = self.ctx.jobs.start(
                "lua_plan" if remote else "desktop_plan",
                name or "Lua test plan",
                lambda job: self._run(job, config, cases, remote),
                exclusive=True,
            )
        except Exception:
            self.ctx.sessions.release("*")
            raise
        # Worker enters the GUI queue before running its first case.
        self.connections = connections
        self.job = self.service.plan = job
        self.report = dict(
            job_id=job.id,
            suite=name,
            planned=total,
            rows=[],
            state="running",
            started_utc=datetime.now(timezone.utc).isoformat(),
        )
        self.changed.emit()
        return {"job_id": job.id, "planned": total}

    def _run(self, job, config, cases, remote):
        total = len(cases) * config.get("repeat", 1)
        timeout = config.get("timeout_s", 10)
        rows = []
        summary = {}
        error = ""
        timeline = self.ctx.window.activity.timeline

        def launch():
            if job.cancelled or self.service.plan is not job:
                return None
            if remote:
                self.ctx.require_control()
            if self._connections() != self.connections:
                raise ToolError("Serial connection changed. Restart the suite.")
            self.recorder.start(expected)
            mark = timeline.seq
            start = time.monotonic()
            self.service.host.run_script(source, flash_writes=False)
            return mark, start

        def deliver():
            changed = self._connections() != self.connections
            if changed and not row["timed_out"]:
                row["ok"] = False
                row["message"] = row["message"] or "Serial connection changed"
            row["through_seq"] = timeline.seq
            self.report["rows"].append(row)
            self.changed.emit()
            return changed

        def finish():
            self.report.update(summary)
            self.report["state"] = "failed" if error else "cancelled" if job.cancelled else "done"
            if error:
                self.report["error"] = error
            self.service.plan = None
            self.changed.emit()

        try:
            for index in range(total):
                if job.cancelled:
                    break
                label, source, expected = cases[index % len(cases)]
                job.update(index * 100 // total, f"{index + 1}/{total} {label}")
                launched = self.ctx.gui(launch)
                if launched is None:
                    break
                mark, start = launched
                timed_out = False
                while not self.service.host.wait(0.025):
                    timed_out = time.monotonic() - start >= timeout
                    if remote and not self.ctx._control_allowed():
                        job.cancel_event.set()
                    if timed_out or job.cancelled:
                        self.service.host.stop()
                        # Keep ownership until the worker and any running TX have
                        # settled. This blocks only the job thread, never Qt.
                        self.service.host.wait()
                        break
                if job.cancelled:
                    break
                elapsed = (self.recorder.ended or time.monotonic()) - start
                timed_out = timed_out or elapsed > timeout
                checks = self.recorder.summary()
                output, truncated = self.recorder.output()
                ran, message = self.recorder.finished or (False, "still running")
                if timed_out:
                    message = "Timed out"
                elif ran:
                    message = checks["last_failure"] or (
                        "" if self.recorder.matched else "Expected output missing"
                    )
                ok = ran and not timed_out and not checks["failed"] and self.recorder.matched
                row = dict(
                    index=index + 1,
                    label=label,
                    ok=ok,
                    timed_out=timed_out,
                    duration_ms=round(elapsed * 1000, 2),
                    message=message[:256],
                    output=output[-180:],
                    checks=checks,
                    output_truncated=truncated or len(output) > 180,
                    after_seq=mark,
                )
                rows.append(row)
                changed = self.ctx.gui(deliver)
                if changed or timed_out or (not ok and config.get("fail_fast")):
                    break
        except Exception as exc:
            error = str(exc) or type(exc).__name__
            raise
        finally:
            passed = sum(r["ok"] for r in rows)
            durations = sorted(r["duration_ms"] for r in rows)
            summary = dict(
                planned=total,
                passed=passed,
                failed=len(rows) - passed,
                skipped=total - len(rows),
                ok=passed == total and not job.cancelled and not error,
                samples=([r for r in rows if not r["ok"]] or rows)[:16],
                checks={
                    key: sum(row["checks"][key] for row in rows) for key in ("total", "failed")
                },
                mean_run_ms=round(sum(durations) / len(rows), 2) if rows else None,
                p95_run_ms=durations[math.ceil(len(rows) * 0.95) - 1] if rows else None,
            )
            try:
                self.ctx.gui(finish)
            finally:
                self.ctx.sessions.release("*")
        return summary
