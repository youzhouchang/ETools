"""Application-wide logging setup."""

from __future__ import annotations

import logging
import logging.handlers
import sys

from etools.config import get_log_dir
from etools.errors import describe_error, is_expected_error

_FMT = "%(asctime)s [%(levelname)-5s] %(name)s: %(message)s"
_DATEFMT = "%H:%M:%S"
_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_BACKUPS = 3


class ExpectedErrorFilter(logging.Filter):
    """Log an environment failure as one line instead of a traceback.

    ``log.exception(...)`` is right for a bug, but a refused connection or an unplugged
    probe is routine. The record keeps its message, gains the readable reason and loses
    the stack.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        info = record.exc_info
        if info and info[1] is not None and is_expected_error(info[1]):
            reason = describe_error(info[1])
            record.msg = f"{record.getMessage()}: {reason}"
            record.args = ()
            record.exc_info = None
            record.exc_text = None
        return True


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure root logger with console + rotating file handlers."""
    root = logging.getLogger()
    if root.handlers:
        return logging.getLogger("etools")

    root.setLevel(level)
    formatter = logging.Formatter(_FMT, datefmt=_DATEFMT)

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(formatter)
    console.addFilter(ExpectedErrorFilter())
    root.addHandler(console)

    log_dir = get_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "etools.log",
        maxBytes=_LOG_MAX_BYTES,
        backupCount=_LOG_BACKUPS,
        encoding="utf-8",
    )
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    file_handler.addFilter(ExpectedErrorFilter())
    root.addHandler(file_handler)

    return logging.getLogger("etools")


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"etools.{name}")
