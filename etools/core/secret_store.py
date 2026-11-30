"""Passwords the user chose to remember.

They live in their own file (``secrets.json`` in the config directory, owner-only
permissions), never in ``config.json``: that file is exported, copied into project
profiles and shared. The file is plain text protected by file permissions, the same
protection ``~/.ssh`` keys and the MCP token get, so the UI only stores a password
when the user ticks "remember password" for that connection.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any

from etools import config as _config

log = logging.getLogger("etools.secrets")

_FILE = "secrets.json"
_lock = threading.Lock()


def secret_key(kind: str, user: str, host: str, port: str | int) -> str:
    """Stable identity for one login, e.g. ``ssh:pi@192.168.1.5:22``."""
    return f"{kind}:{user.strip()}@{host.strip()}:{str(port).strip()}"


def _path():
    return _config.get_config_dir() / _FILE


def _read() -> dict[str, str]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("cannot read %s: %s", _path(), exc)
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, str)}


def _write(data: dict[str, Any]) -> None:
    path = _path()
    if not data:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    # Create the file owner-only from the start so the secret is never world-readable.
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def get_secret(key: str) -> str:
    with _lock:
        return _read().get(key, "")


def set_secret(key: str, value: str) -> None:
    """Remember *value*; an empty value forgets the entry."""
    if not value:
        delete_secret(key)
        return
    with _lock:
        data = _read()
        data[key] = value
        try:
            _write(data)
        except OSError as exc:
            log.warning("cannot save the password: %s", exc)


def delete_secret(key: str) -> None:
    with _lock:
        data = _read()
        if key in data:
            del data[key]
            try:
                _write(data)
            except OSError as exc:
                log.warning("cannot update %s: %s", _path(), exc)
