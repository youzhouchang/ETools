"""Read the end of ETools' rotating log file as whole entries."""

from __future__ import annotations

import re
import time
from pathlib import Path

#: A log entry starts with ``2026-11-30 08:35:04,816 [LEVEL] logger: message``.
_ENTRY = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}[,.]\d+ \[(\w+)\]")
_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}

#: Only the end of the file is read, so a 5 MB log stays cheap.
_TAIL_BYTES = 512 * 1024


def tail_log(
    path: Path,
    lines: int = 100,
    level: str = "DEBUG",
    contains: str = "",
) -> list[str]:
    """Newest *lines* entries at or above *level* that contain *contains*.

    A traceback belongs to the entry above it, so entries are never split.
    """
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > _TAIL_BYTES:
                handle.seek(size - _TAIL_BYTES)
                handle.readline()  # drop the partial first line
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return []

    entries: list[tuple[int, str]] = []
    for line in text.splitlines():
        match = _ENTRY.match(line)
        if match:
            entries.append((_LEVELS.get(match.group(1).upper(), 20), line))
        elif entries:
            rank, head = entries[-1]
            entries[-1] = (rank, f"{head}\n{line}")
    floor = _LEVELS.get(level.upper(), 10)
    needle = contains.lower()
    picked = [
        body for rank, body in entries if rank >= floor and (not needle or needle in body.lower())
    ]
    return picked[-max(1, int(lines)) :]


_STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")


def _entry_time(entry: str) -> float | None:
    match = _STAMP.match(entry)
    if match is None:
        return None
    try:
        return time.mktime(time.strptime(match.group(1), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def search_log(
    path: Path,
    query: str = "",
    *,
    regex: bool = False,
    level: str = "DEBUG",
    since_s: float = 0.0,
    limit: int = 100,
    logger: str = "",
) -> list[str]:
    """Newest matching entries, optionally limited to the last *since_s* seconds.

    *query* is plain text (case-insensitive) or, with ``regex``, a regular expression.
    *logger* keeps only entries of one logger name (substring of ``etools.<name>``).
    """
    pattern = re.compile(query, re.IGNORECASE) if regex and query else None
    entries = tail_log(path, lines=100_000, level=level, contains="" if pattern else query)
    now = time.time()
    out: list[str] = []
    for entry in entries:
        if pattern is not None and not pattern.search(entry):
            continue
        if logger and f"{logger.lower()}" not in entry.split("\n", 1)[0].lower():
            continue
        if since_s:
            stamp = _entry_time(entry)
            if stamp is not None and now - stamp > since_s:
                continue
        out.append(entry)
    return out[-max(1, int(limit)) :]
