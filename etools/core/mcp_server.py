"""Model Context Protocol server (Streamable HTTP, JSON-RPC 2.0).

ETools exposes its probe, serial, network, CAN and MQTT tools to AI agents
through this module. It has no third-party dependency: the transport is a
loopback ``ThreadingHTTPServer`` and the protocol is a small JSON-RPC
dispatcher, which keeps the frozen (PyInstaller) build simple.

The module knows nothing about Qt or the UI. Tools are plain callables
registered in a :class:`ToolRegistry`; the UI layer decides what they do and
which thread they run on.
"""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from etools.logger import get_logger

log = get_logger("mcp")

SERVER_NAME = "etools"
#: Newest first. The client's version is echoed when we support it.
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")

#: Tool results are cut here so one call cannot flood the agent's context.
MAX_RESULT_CHARS = 60_000
MAX_BODY_BYTES = 1_048_576
DEFAULT_PORT = 8765
ENDPOINT = "/mcp"

ACCESS_READ = "read"
ACCESS_CONTROL = "control"
#: Erases, programs or reconfigures the chip. Needs control permission, the separate
#: "dangerous" switch, and a confirmation dialog on every call.
ACCESS_DANGEROUS = "dangerous"

# JSON-RPC error codes
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class ToolError(Exception):
    """An expected tool failure. The message is returned to the agent as-is."""


@dataclass(frozen=True)
class McpTool:
    """One callable the agent can invoke."""

    name: str
    description: str
    handler: Callable[[dict[str, Any]], Any]
    #: JSON Schema ``properties``; keys listed in ``required`` must be present.
    properties: dict[str, dict[str, Any]] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    access: str = ACCESS_READ

    def descriptor(self) -> dict[str, Any]:
        """The ``tools/list`` entry."""
        note = {
            ACCESS_READ: "",
            ACCESS_CONTROL: " [needs control permission]",
            ACCESS_DANGEROUS: " [dangerous: needs control + dangerous permission and the "
            "user confirms each call in ETools]",
        }.get(self.access, "")
        schema: dict[str, Any] = {
            "type": "object",
            "properties": self.properties,
            "additionalProperties": False,
        }
        if self.required:
            schema["required"] = list(self.required)
        return {
            "name": self.name,
            "description": self.description + note,
            "inputSchema": schema,
            "annotations": {
                "readOnlyHint": self.access == ACCESS_READ,
                "destructiveHint": self.access == ACCESS_DANGEROUS,
            },
        }


class ToolRegistry:
    """Ordered collection of tools."""

    def __init__(self) -> None:
        self._tools: dict[str, McpTool] = {}

    def add(self, tool: McpTool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> McpTool | None:
        return self._tools.get(name)

    def all(self) -> list[McpTool]:
        return list(self._tools.values())

    def __len__(self) -> int:
        return len(self._tools)


_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def _matches(type_name: str, value: Any) -> bool:
    if type_name in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, _TYPES[type_name])


def validate_arguments(tool: McpTool, args: dict[str, Any]) -> str:
    """Return an error message, or ``""`` when *args* fit the tool's schema."""
    for key in tool.required:
        if key not in args:
            return f"missing required argument '{key}'"
    for key, value in args.items():
        spec = tool.properties.get(key)
        if spec is None:
            return f"unknown argument '{key}'"
        want = spec.get("type")
        wanted = [want] if isinstance(want, str) else list(want or [])
        known = [name for name in wanted if name in _TYPES]
        if known and not any(_matches(name, value) for name in known):
            return f"argument '{key}' must be {' or '.join(known)}"
        options = spec.get("enum")
        if options and value not in options:
            return f"argument '{key}' must be one of {', '.join(map(str, options))}"
    return ""


def _render(result: Any) -> str:
    if isinstance(result, str):
        text = result
    else:
        text = json.dumps(result, ensure_ascii=False, indent=1, default=str)
    if len(text) > MAX_RESULT_CHARS:
        cut = len(text) - MAX_RESULT_CHARS
        text = text[:MAX_RESULT_CHARS] + f"\n… [truncated {cut} characters]"
    return text


def _tool_result(text: str, *, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": error}


@dataclass
class CallRecord:
    """One finished tool call, for the activity log."""

    time: float
    tool: str
    ok: bool
    ms: int
    arguments: str
    summary: str
    agent: str = "main"


class McpProtocol:
    """JSON-RPC dispatcher for the MCP methods ETools implements."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        version: str = "0",
        instructions: str = "",
        authorize: Callable[[McpTool], str] | None = None,
        on_call: Callable[[CallRecord], None] | None = None,
    ) -> None:
        self.registry = registry
        self.version = version
        self.instructions = instructions
        #: Returns ``""`` to allow a call, otherwise the refusal message.
        self.resolve_session = None
        self._authorize = authorize
        self._on_call = on_call

    # -- entry point ----------------------------------------------------

    def handle(self, message: Any) -> dict[str, Any] | None:
        """Process one JSON-RPC message. ``None`` means no response is due."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return self._error(None, INVALID_REQUEST, "invalid JSON-RPC message")
        method = message.get("method")
        has_id = "id" in message
        if method is None:
            return None  # a response to a request we never sent
        if not isinstance(method, str):
            return self._error(message.get("id"), INVALID_REQUEST, "method must be a string")
        params = message.get("params", {})
        if not isinstance(params, dict):
            return self._error(message.get("id"), INVALID_PARAMS, "params must be an object")
        if not has_id:
            return None  # notification (initialized, cancelled, ...)
        rid = message["id"]
        try:
            result = self._dispatch(method, params)
        except _RpcError as exc:
            return self._error(rid, exc.code, exc.message)
        except Exception as exc:  # noqa: BLE001 — never let a bug kill the transport
            log.exception("mcp %s failed", method)
            return self._error(rid, INTERNAL_ERROR, f"internal error: {exc}")
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    # -- methods --------------------------------------------------------

    def _dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "initialize":
            return self._initialize(params)
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [t.descriptor() for t in self.registry.all()]}
        if method == "tools/call":
            return self._call_tool(params)
        if method in ("resources/list", "resources/templates/list"):
            key = "resources" if method == "resources/list" else "resourceTemplates"
            return {key: []}
        if method == "prompts/list":
            return {"prompts": []}
        raise _RpcError(METHOD_NOT_FOUND, f"method not found: {method}")

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        asked = params.get("protocolVersion")
        version = asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        out: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "ETools", "version": self.version},
        }
        if self.instructions:
            out["instructions"] = self.instructions
        return out

    def _call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        args = params.get("arguments", {})
        if not isinstance(name, str):
            raise _RpcError(INVALID_PARAMS, "tool name is required")
        if not isinstance(args, dict):
            raise _RpcError(INVALID_PARAMS, "arguments must be an object")
        tool = self.registry.get(name)
        if tool is None:
            raise _RpcError(INVALID_PARAMS, f"unknown tool: {name}")

        started = time.monotonic()
        ok = False
        summary = ""
        try:
            problem = validate_arguments(tool, args)
            if problem:
                summary = problem
                return _tool_result(problem, error=True)
            if self._authorize is not None:
                refusal = self._authorize(tool)
                if refusal:
                    summary = refusal
                    return _tool_result(refusal, error=True)
            try:
                value = tool.handler(args)
            except ToolError as exc:
                summary = str(exc)
                return _tool_result(summary, error=True)
            except Exception as exc:  # noqa: BLE001
                log.exception("tool %s failed", name)
                summary = f"{type(exc).__name__}: {exc}"
                return _tool_result(summary, error=True)
            text = _render(value)
            ok = True
            summary = text[:120].replace("\n", " ")
            reply = _tool_result(text)
            if isinstance(value, dict) and len(text) <= MAX_RESULT_CHARS:
                reply["structuredContent"] = json.loads(text)
            return reply
        finally:
            if self._on_call is not None:
                try:
                    self._on_call(
                        CallRecord(
                            time=time.time(),
                            tool=name,
                            ok=ok,
                            ms=int((time.monotonic() - started) * 1000),
                            arguments=json.dumps(args, ensure_ascii=False, default=str)[:200],
                            summary=summary,
                        )
                    )
                except Exception:  # noqa: BLE001
                    log.debug("activity hook failed", exc_info=True)

    @staticmethod
    def _error(rid: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


class _RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# HTTP transport
# ---------------------------------------------------------------------------

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def _host_only(value: str) -> str:
    """Strip the port from a ``Host`` header value."""
    value = value.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[: end + 1] if end != -1 else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process share the port.
    allow_reuse_address = os.name != "nt"
    protocol: McpProtocol
    token: str


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"
    server_version = "ETools-MCP"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D102
        log.debug("http %s", fmt % args)

    # -- helpers --------------------------------------------------------

    def _send(self, status: int, body: bytes = b"", ctype: str = "application/json") -> None:
        self.send_response(status)
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if status == 405:
            self.send_header("Allow", "POST")
        if status == 401:
            self.send_header("WWW-Authenticate", 'Bearer realm="etools"')
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_json(self, status: int, payload: Any) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    def _guard(self) -> bool:
        """Reject non-local callers. Returns True when the request may go on."""
        peer = str(self.client_address[0]) if self.client_address else ""
        if peer.removeprefix("::ffff:") not in {"127.0.0.1", "::1"}:
            self._send(403)
            return False
        if _host_only(self.headers.get("Host", "")) not in _LOOPBACK_HOSTS:
            # Defeats DNS rebinding: a web page cannot reach us under its own name.
            self._send(403)
            return False
        origin = self.headers.get("Origin")
        if origin:
            host = urlparse(origin).hostname or ""
            if host not in {"127.0.0.1", "localhost", "::1"}:
                self._send(403)
                return False
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path not in (ENDPOINT, "/"):
            self._send(404)
            return False
        self.protocol = self.server.protocol
        token = self.server.token
        if token:
            header = self.headers.get("Authorization", "")
            given = header[7:].strip() if header.lower().startswith("bearer ") else ""
            if not hmac.compare_digest(given.encode(), token.encode()):
                resolve = self.protocol.resolve_session
                scoped = resolve(given) if resolve else None
                if scoped is None:
                    self._send(401)
                    return False
                self.protocol = scoped
        return True

    # -- verbs ----------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802
        if not self._guard():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            self._send(413 if length > 0 else 400)
            return
        raw = self.rfile.read(length) if length else b""
        try:
            message = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": PARSE_ERROR, "message": "parse error"},
                },
            )
            return
        proto = self.protocol
        if isinstance(message, list):
            replies = [r for r in (proto.handle(m) for m in message) if r is not None]
            if replies:
                self._send_json(200, replies)
            else:
                self._send(202)
            return
        reply = proto.handle(message)
        if reply is None:
            self._send(202)
        else:
            self._send_json(200, reply)

    def do_GET(self) -> None:  # noqa: N802
        # No server-initiated stream: tell the client to use POST only.
        if self._guard():
            self._send(405)

    def do_DELETE(self) -> None:  # noqa: N802
        if self._guard():
            self._send(405)

    def do_OPTIONS(self) -> None:  # noqa: N802
        # No CORS: browsers must not be able to script this endpoint.
        self._send(405)


class McpHttpServer:
    """Owns the listening socket and its serving thread."""

    def __init__(self, protocol: McpProtocol) -> None:
        self.protocol = protocol
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._server is not None

    @property
    def port(self) -> int:
        server = self._server
        return int(server.server_address[1]) if server else 0

    def url(self, host: str = "127.0.0.1") -> str:
        return f"http://{host}:{self.port}{ENDPOINT}"

    def start(self, port: int = DEFAULT_PORT, token: str = "", host: str = "127.0.0.1") -> None:
        """Listen on loopback. Raises ``OSError`` when the port is taken."""
        with self._lock:
            if self._server is not None:
                raise RuntimeError("MCP server already running")
            server = _Server((host, int(port)), _Handler)
            server.protocol = self.protocol
            server.token = token
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.2},
                name="etools-mcp",
                daemon=True,
            )
            thread.start()
            self._server, self._thread = server, thread
        log.info("MCP server listening on %s", self.url(host))

    def stop(self) -> None:
        with self._lock:
            server, thread = self._server, self._thread
            self._server = self._thread = None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if thread is not None:
            thread.join(timeout=2.0)
        log.info("MCP server stopped")
