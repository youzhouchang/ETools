"""Background jobs for MCP calls that outlive one request (flash, erase, big reads).

A tool starts a job, waits a while for it, and hands back the job id if it is still
running. The agent then polls ``job_status`` instead of holding an HTTP request open.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from etools.core.mcp_server import ToolError
from etools.logger import get_logger

log = get_logger("mcp.jobs")

RUNNING = "running"
DONE = "done"
FAILED = "failed"
CANCELLED = "cancelled"

_KEEP_FINISHED = 20


@dataclass
class Job:
    id: str
    kind: str
    label: str
    exclusive: bool
    state: str = RUNNING
    percent: int = -1
    message: str = ""
    result: Any = None
    error: str = ""
    started: float = field(default_factory=time.time)
    finished: float = 0.0
    cancel_event: threading.Event = field(default_factory=threading.Event)
    _done: threading.Event = field(default_factory=threading.Event)

    def update(self, percent: int | None = None, message: str | None = None) -> None:
        if percent is not None:
            self.percent = max(-1, min(100, int(percent)))
        if message is not None:
            self.message = message

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def snapshot(self, *, with_result: bool = True) -> dict[str, Any]:
        end = self.finished or time.time()
        out: dict[str, Any] = {
            "job_id": self.id,
            "kind": self.kind,
            "label": self.label,
            "state": self.state,
            "percent": self.percent,
            "message": self.message,
            "elapsed_s": round(end - self.started, 1),
        }
        if self.error:
            out["error"] = self.error
        if (
            with_result
            and (self.state == DONE or (self.state == CANCELLED and self.kind == "lua_plan"))
            and self.result is not None
        ):
            out["result"] = self.result
        return out


class JobManager:
    """Runs jobs on daemon threads and remembers the latest outcomes."""

    def __init__(self) -> None:
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._counter = itertools.count(1)

    def start(
        self,
        kind: str,
        label: str,
        fn: Callable[[Job], Any],
        *,
        exclusive: bool = False,
    ) -> Job:
        with self._lock:
            if exclusive:
                for other in self._jobs.values():
                    if other.exclusive and other.state == RUNNING:
                        raise ToolError(
                            f"job {other.id} ({other.label}) is still running; wait for it "
                            "or cancel it with job_cancel"
                        )
            job = Job(f"j{next(self._counter)}", kind, label, exclusive)
            self._jobs[job.id] = job
            self._prune()
        thread = threading.Thread(
            target=self._run, args=(job, fn), name=f"mcp-{job.id}", daemon=True
        )
        thread.start()
        return job

    def _run(self, job: Job, fn: Callable[[Job], Any]) -> None:
        try:
            job.result = fn(job)
            job.state = CANCELLED if job.cancelled else DONE
            if job.state == DONE:
                job.percent = 100
        except ToolError as exc:
            job.state, job.error = FAILED, str(exc)
        except Exception as exc:  # noqa: BLE001
            log.exception("job %s failed", job.id)
            job.state, job.error = FAILED, f"{type(exc).__name__}: {exc}"
        finally:
            job.finished = time.time()
            job._done.set()

    def wait(self, job: Job, timeout: float) -> bool:
        return job._done.wait(timeout)

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ToolError(f"unknown job '{job_id}'. Use job_list.")
        return job

    def all(self) -> list[Job]:
        with self._lock:
            return list(self._jobs.values())

    def running(self) -> list[Job]:
        return [job for job in self.all() if job.state == RUNNING]

    def cancel(self, job_id: str) -> Job:
        job = self.get(job_id)
        if job.state == RUNNING:
            job.cancel_event.set()
        return job

    def _prune(self) -> None:
        finished = [job for job in self._jobs.values() if job.state != RUNNING]
        for job in sorted(finished, key=lambda j: j.finished)[:-_KEEP_FINISHED]:
            self._jobs.pop(job.id, None)
