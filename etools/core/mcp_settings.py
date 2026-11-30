"""MCP server settings and access token storage."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from etools import config as _config
from etools.config import get_config, save_config
from etools.core.mcp_server import DEFAULT_PORT

_CONFIG_KEY = "mcp"


@dataclass
class McpSettings:
    """User choices, persisted in the app config."""

    port: int = DEFAULT_PORT
    autostart: bool = False
    #: Without this, only read-only tools run. Never saved: always off after a restart.
    allow_control: bool = False
    #: Erase, program and option-byte tools. Needs ``allow_control`` too, and every call
    #: still asks the user in a dialog.
    allow_dangerous: bool = False
    #: Never saved: the token check is always back on after a restart.
    require_token: bool = True
    #: Extra folders agents may read files from (firmware, DBC, SVD, scripts).
    extra_dirs: list[str] = field(default_factory=list)

    @classmethod
    def load(cls) -> McpSettings:
        raw = (get_config().extra or {}).get(_CONFIG_KEY)
        out = cls()
        if isinstance(raw, dict):
            port = raw.get("port")
            if isinstance(port, int) and 1024 <= port <= 65535:
                out.port = port
            out.autostart = bool(raw.get("autostart", out.autostart))
            # allow_control / allow_dangerous are session-only: after a restart an agent
            # must not be able to drive hardware until the user switches them on again.
            dirs = raw.get("extra_dirs")
            if isinstance(dirs, list):
                out.extra_dirs = [str(d) for d in dirs if str(d).strip()]
        return out

    def save(self) -> None:
        cfg = get_config()
        extra = dict(cfg.extra or {})
        extra[_CONFIG_KEY] = {
            "port": self.port,
            "autostart": self.autostart,
            "extra_dirs": list(self.extra_dirs),
        }
        cfg.extra = extra
        save_config()


def token_path() -> Path:
    # Kept out of config.json: that file is exported and shared in project profiles.
    return _config.get_config_dir() / "mcp_token"


def load_token(*, create: bool = True) -> str:
    path = token_path()
    try:
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return text
    except OSError:
        pass
    return new_token() if create else ""


def new_token() -> str:
    """Create and store a fresh access token."""
    token = secrets.token_urlsafe(24)
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(token, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass  # not meaningful on Windows
    return token
