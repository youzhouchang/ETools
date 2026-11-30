"""Ready-to-paste client configuration for the ETools MCP server."""

from __future__ import annotations

import json
import shlex
import sys

#: ``(key, label)`` of the client formats the MCP page offers.
CLIENT_FORMATS = (
    ("cursor", "Cursor (mcp.json)"),
    ("claude_code", "Claude Code (command)"),
    ("stdio", "stdio clients (Claude Desktop …)"),
    ("curl", "curl (smoke test)"),
)


def _python() -> str:
    # A frozen ETools.exe cannot run ``-m``; fall back to whatever python is on PATH.
    return "python" if getattr(sys, "frozen", False) else sys.executable


def client_snippet(kind: str, url: str, token: str = "") -> str:
    """Config text for *kind* (a key of :data:`CLIENT_FORMATS`)."""
    if kind == "cursor":
        entry: dict = {"url": url}
        if token:
            entry["headers"] = {"Authorization": f"Bearer {token}"}
        return json.dumps({"mcpServers": {"etools": entry}}, indent=2)
    if kind == "claude_code":
        parts = ["claude", "mcp", "add", "--transport", "http", "etools", url]
        if token:
            parts += ["--header", f"Authorization: Bearer {token}"]
        return " ".join(shlex.quote(p) for p in parts)
    if kind == "stdio":
        entry = {
            "command": _python(),
            "args": ["-m", "etools.mcp_stdio", "--url", url],
        }
        if token:
            entry["env"] = {"ETOOLS_MCP_TOKEN": token}
        return json.dumps({"mcpServers": {"etools": entry}}, indent=2)
    if kind == "curl":
        auth = f" -H {shlex.quote(f'Authorization: Bearer {token}')}" if token else ""
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        return (
            f"curl -s {shlex.quote(url)}{auth} -H 'Content-Type: application/json' "
            f"-d {shlex.quote(body)}"
        )
    raise ValueError(f"unknown client format: {kind}")
