"""Shared UI-thread-safe background job helpers.

All long-running work should go through :class:`OpRunner` so completion
handlers stay on the GUI thread (never connect bare closures to worker
signals without a QObject slot receiver).
"""

from __future__ import annotations

import inspect
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, Qt, QThread, Signal

from etools.errors import describe_error, is_expected_error
from etools.logger import get_logger

log = get_logger("ui.runtime")


class Worker(QObject):
    """Runs a callable on a QThread; emits finished/failed from that thread."""

    finished = Signal(object)
    cancelled = Signal()
    failed = Signal(str)
    result: Any = None
    error: str | None = None

    def __init__(self, fn: Callable[..., Any], cancel_event: threading.Event | None = None) -> None:
        super().__init__()
        self._fn = fn
        self.cancel_event = cancel_event or threading.Event()

    def _invoke(self) -> Any:
        """Call fn, injecting cancel_event only when the signature wants it.

        Never probe by catching TypeError — that would retry on TypeErrors
        raised inside the worker body and hide the real error.
        Never inject into an arbitrary positional slot (e.g. address/size),
        which would silently corrupt arguments.
        """
        fn = self._fn
        try:
            params = list(inspect.signature(fn).parameters.values())
        except (TypeError, ValueError):
            return fn()
        for p in params:
            if p.kind not in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                continue
            name = p.name.lower()
            if "cancel" in name or name in {"event", "stop", "abort", "stop_event"}:
                if p.kind is inspect.Parameter.POSITIONAL_ONLY:
                    if p is params[0]:
                        return fn(self.cancel_event)
                    continue
                return fn(**{p.name: self.cancel_event})
        if any(p.kind is inspect.Parameter.VAR_POSITIONAL for p in params):
            return fn(self.cancel_event)
        return fn()

    def run(self) -> None:
        try:
            self.result = self._invoke()
            if self.cancel_event.is_set():
                self.cancelled.emit()
            else:
                self.finished.emit(self.result)
        except Exception as exc:  # noqa: BLE001
            if self.cancel_event.is_set():
                self.cancelled.emit()
                return
            if is_expected_error(exc):
                # Refused connection, missing port, silent probe: one line, no traceback.
                log.warning("operation failed: %s", describe_error(exc))
            else:
                log.exception("worker error")
            self.error = describe_error(exc)
            self.failed.emit(self.error)


class _Operation(QThread):
    """Run only the callable off-thread. Both Qt objects live on the GUI thread."""

    def __init__(self, parent: QObject, worker: Worker):
        super().__init__(parent)
        self.worker = worker

    def run(self):
        self.worker.run()


class OpRunner(QObject):
    """Owns one background QThread at a time.

    ``busy_changed`` fires on the GUI thread when a job starts or finishes.
    Completion handlers must be QObject slots living on the GUI thread.
    Connecting QueuedConnection to a bare Python closure is unreliable
    (no receiver thread affinity) and can run cleanup on the worker
    thread, then QThread.wait() on itself.
    """

    busy_changed = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: Worker | None = None
        self._on_ok: Callable[[Any], None] | None = None
        self._on_err: Callable[[str], None] | None = None
        self._on_cancel: Callable[[], None] | None = None

    @property
    def busy(self) -> bool:
        return self._thread is not None

    def start(
        self,
        fn: Callable[[], Any],
        on_ok: Callable[[Any], None],
        on_err: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        on_cancel: Callable[[], None] | None = None,
    ) -> bool:
        if self.busy:
            return False
        self._on_ok = on_ok
        self._on_err = on_err
        self._on_cancel = on_cancel

        worker = Worker(fn, cancel_event)
        thread = _Operation(self, worker)
        thread.finished.connect(self._complete, Qt.ConnectionType.QueuedConnection)
        self._thread = thread
        self._worker = worker
        thread.start()
        self.busy_changed.emit(True)
        return True

    def _complete(self) -> None:
        # shutdown() can retire a job before its queued notification arrives.
        worker = self._worker
        if worker is None or self.sender() is not self._thread:
            return
        if worker.cancel_event.is_set():
            callback, args = self._on_cancel, ()
        elif worker.error is not None:
            callback, args = self._on_err, (worker.error,)
        else:
            callback, args = self._on_ok, (worker.result,)
        # A busy_changed subscriber may start the next job synchronously.
        self._on_ok = self._on_err = self._on_cancel = None
        self._teardown()
        if callback is not None:
            callback(*args)

    def cancel(self) -> None:
        if self._worker is not None:
            self._worker.cancel_event.set()

    def _teardown(self) -> None:
        thread, self._thread = self._thread, None
        worker, self._worker = self._worker, None
        if thread is not None:
            thread.deleteLater()
        if worker is not None:
            worker.deleteLater()
        self.busy_changed.emit(False)

    def shutdown(self) -> bool:
        thread = self._thread
        worker = self._worker
        self._on_ok = self._on_err = self._on_cancel = None
        if worker is not None:
            worker.cancel_event.set()
        if thread is not None:
            if thread.isRunning():
                thread.quit()
                if not thread.wait(3000):
                    # Keep the running thread owned until its completion signal is handled.
                    return False
            thread.deleteLater()
        if worker is not None:
            worker.deleteLater()
        self._thread = self._worker = None
        return True


@dataclass
class TaskInfo:
    task_id: str
    runner: OpRunner
    cancel_event: threading.Event


class TaskManager(QObject):
    """Run multiple named background tasks concurrently."""

    task_started = Signal(str)
    task_finished = Signal(str, object)
    task_failed = Signal(str, str)
    task_cancelled = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._tasks: dict[str, TaskInfo] = {}

    def is_running(self, task_id: str) -> bool:
        info = self._tasks.get(task_id)
        return bool(info and info.runner.busy)

    def start(self, task_id: str, fn: Callable[..., Any]) -> bool:
        if self.is_running(task_id):
            return False
        runner = OpRunner(self)
        cancel = threading.Event()
        info = TaskInfo(task_id, runner, cancel)
        self._tasks[task_id] = info

        def ok(result):
            self._tasks.pop(task_id, None)
            self.task_finished.emit(task_id, result)
            runner.deleteLater()

        def fail(message):
            self._tasks.pop(task_id, None)
            self.task_failed.emit(task_id, message)
            runner.deleteLater()

        def cancelled():
            self._tasks.pop(task_id, None)
            self.task_cancelled.emit(task_id)
            runner.deleteLater()

        runner.start(fn, ok, fail, cancel, cancelled)
        self.task_started.emit(task_id)
        return True

    def running_ids(self) -> list[str]:
        return [key for key, info in self._tasks.items() if info.runner.busy]

    def any_running(self) -> bool:
        return any(info.runner.busy for info in self._tasks.values())

    def cancel_all(self) -> None:
        for info in list(self._tasks.values()):
            info.cancel_event.set()

    def cancel(self, task_id: str) -> bool:
        info = self._tasks.get(task_id)
        if not info or not info.runner.busy:
            return False
        info.cancel_event.set()
        return True

    def shutdown(self) -> None:
        for info in list(self._tasks.values()):
            info.cancel_event.set()
            info.runner.shutdown()
        self._tasks.clear()


class SignalRelay(QObject):
    """Marshal callbacks from worker threads onto the UI thread via Signal."""

    progressed = Signal(object)

    def push(self, info) -> None:
        self.progressed.emit(info)
