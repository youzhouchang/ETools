"""A bounded, ordered serial writer. Only the GUI thread owns the pending list."""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass

from PySide6.QtCore import QObject, Qt, Signal, Slot

from etools.core.serial_link import SerialLink


@dataclass(eq=False)
class WriteRequest:
    data: bytes
    epoch: int
    echo: bool
    result: Future[int]


class SerialWriter(QObject):
    """One worker per session. Retired workers can only write their original handle."""

    failed = Signal(str)
    _completed = Signal(object, str)
    MAX_BYTES = 1024 * 1024
    MAX_REQUESTS = 256

    def __init__(self, parent: QObject, link: SerialLink, record: Callable[[bytes, bool], int]):
        super().__init__(parent)
        self.link = link
        self.record = record
        self.pending: dict[WriteRequest, None] = {}
        self.size = 0
        self._queue = None
        self._completed.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    def submit(self, data: bytes, *, echo: bool = False) -> Future[int]:
        if len(self.pending) >= self.MAX_REQUESTS or self.size + len(data) > self.MAX_BYTES:
            raise BufferError("serial TX queue full")
        if self._queue is None:
            self._queue = queue.Queue()
            threading.Thread(target=self._pump, args=(self._queue,), daemon=True).start()
        req = WriteRequest(bytes(data), self.link.epoch, echo, Future())
        self.pending[req] = None
        self.size += len(data)
        self._queue.put(req)
        return req.result

    def _pump(self, jobs) -> None:
        while (req := jobs.get()) is not None:
            if req.result.done() and not req.result.cancelled():
                continue
            error = ""
            try:
                # Claim the request before touching the driver. A cancelled
                # queued write must still release its GUI-side byte budget.
                if req.result.set_running_or_notify_cancel():
                    self.link.write(req.data, epoch=req.epoch)
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            try:
                self._completed.emit(req, error)
            except RuntimeError:
                return
            if error:
                return

    @Slot(object, str)
    def _finish(self, req: WriteRequest, error: str) -> None:
        if req not in self.pending:
            return
        if req.epoch != self.link.epoch:
            self.cancel()
            return
        if error:
            self.cancel(error)
            self.failed.emit(error)
            return
        del self.pending[req]
        self.size -= len(req.data)
        if req.result.cancelled():
            return
        try:
            seq = self.record(req.data, req.echo)
        except Exception as exc:
            req.result.set_exception(exc)
            raise
        req.result.set_result(seq)

    def cancel(self, reason: str = "serial session closed") -> None:
        jobs, self._queue = self._queue, None
        if jobs is not None:
            jobs.put(None)
        pending, self.pending = self.pending, {}
        self.size = 0
        for req in pending:
            try:
                req.result.set_exception(RuntimeError(reason))
            except InvalidStateError:
                # The caller cancelled this Future before the queue drained.
                pass
