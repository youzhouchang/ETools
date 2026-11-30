"""stdio bridge for MCP clients that cannot speak HTTP.

Some agents (for example Claude Desktop) only launch stdio servers. This
module relays their JSON-RPC lines to the ETools MCP page, which must already
be running::

    python -m etools.mcp_stdio --url http://127.0.0.1:8765/mcp --token <token>

It only needs the standard library, so any Python 3.10+ works.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, TextIO

DEFAULT_URL = "http://127.0.0.1:8765/mcp"


def relay(line: str, url: str, token: str = "", timeout: float = 120.0) -> str | None:
    """Forward one JSON-RPC line. Returns the reply line, or ``None`` for none."""
    request_id: Any = None
    is_request = False
    try:
        parsed = json.loads(line)
        if isinstance(parsed, dict):
            request_id = parsed.get("id")
            is_request = "id" in parsed and "method" in parsed
    except json.JSONDecodeError:
        pass
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=line.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — loopback URL
            body = resp.read().decode("utf-8")
            if resp.status == 202 or not body.strip():
                return None
            return " ".join(body.split("\n"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        if body.strip().startswith("{"):
            return " ".join(body.split("\n"))
        detail = f"ETools MCP returned HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        detail = f"cannot reach ETools MCP at {url}: {exc}. Start the server on the MCP page."
    if not is_request:
        return None
    return json.dumps(
        {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": detail}}
    )


def serve(url: str, token: str, stdin: TextIO, stdout: TextIO) -> None:
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        reply = relay(line, url, token)
        if reply is not None:
            stdout.write(reply + "\n")
            stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Relay MCP stdio to the ETools MCP server")
    parser.add_argument("--url", default=os.environ.get("ETOOLS_MCP_URL", DEFAULT_URL))
    parser.add_argument("--token", default=os.environ.get("ETOOLS_MCP_TOKEN", ""))
    args = parser.parse_args(argv)
    serve(args.url, args.token, sys.stdin, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
