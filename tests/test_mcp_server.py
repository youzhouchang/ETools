"""MCP protocol dispatcher and HTTP transport (no Qt)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from etools.core.mcp_config import CLIENT_FORMATS, client_snippet
from etools.core.mcp_server import (
    ACCESS_CONTROL,
    McpHttpServer,
    McpProtocol,
    McpTool,
    ToolError,
    ToolRegistry,
)


def _registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.add(
        McpTool(
            "echo",
            "Echo text.",
            lambda a: {"echo": a["text"]},
            {"text": {"type": "string"}},
            ("text",),
        )
    )
    reg.add(McpTool("boom", "Always fails.", lambda a: 1 / 0))
    reg.add(
        McpTool("refuse", "Expected failure.", lambda a: (_ for _ in ()).throw(ToolError("no")))
    )
    reg.add(McpTool("poke", "Needs control.", lambda a: "poked", access=ACCESS_CONTROL))
    reg.add(McpTool("big", "Huge result.", lambda a: "x" * 100_000))
    reg.add(
        McpTool(
            "num",
            "Typed.",
            lambda a: a,
            {"n": {"type": ["integer", "string"]}, "mode": {"type": "string", "enum": ["a", "b"]}},
        )
    )
    return reg


def _protocol(**kw) -> McpProtocol:
    return McpProtocol(_registry(), version="9.9", **kw)


def _call(proto: McpProtocol, name: str, args: dict | None = None) -> dict:
    reply = proto.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args or {}},
        }
    )
    assert reply is not None
    return reply


def test_initialize_negotiates_known_version_and_falls_back():
    proto = _protocol(instructions="hello")
    ok = proto.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        }
    )["result"]
    assert ok["protocolVersion"] == "2024-11-05"
    assert ok["serverInfo"]["version"] == "9.9"
    assert ok["instructions"] == "hello"
    assert "tools" in ok["capabilities"]
    new = proto.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"},
        }
    )["result"]
    assert new["protocolVersion"] == "2025-06-18"


def test_notifications_get_no_reply_and_ping_works():
    proto = _protocol()
    assert proto.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert proto.handle({"jsonrpc": "2.0", "id": 3, "method": "ping"})["result"] == {}


def test_unknown_method_and_malformed_messages():
    proto = _protocol()
    assert proto.handle({"jsonrpc": "2.0", "id": 1, "method": "nope"})["error"]["code"] == -32601
    assert proto.handle({"id": 1})["error"]["code"] == -32600
    assert proto.handle([1])["error"]["code"] == -32600


def test_tools_list_describes_schema_and_access():
    tools = {
        t["name"]: t
        for t in _protocol().handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"][
            "tools"
        ]
    }
    assert tools["echo"]["inputSchema"]["required"] == ["text"]
    assert tools["echo"]["annotations"]["readOnlyHint"] is True
    assert tools["poke"]["annotations"]["readOnlyHint"] is False
    assert "control permission" in tools["poke"]["description"]


def test_tool_call_success_and_errors_are_tool_results_not_rpc_errors():
    proto = _protocol()
    ok = _call(proto, "echo", {"text": "hi"})["result"]
    assert ok["isError"] is False
    assert json.loads(ok["content"][0]["text"]) == {"echo": "hi"}
    for name, expected in (("boom", "ZeroDivisionError"), ("refuse", "no")):
        result = _call(proto, name)["result"]
        assert result["isError"] is True
        assert expected in result["content"][0]["text"]


def test_argument_validation():
    proto = _protocol()
    assert (
        "missing required argument 'text'" in _call(proto, "echo")["result"]["content"][0]["text"]
    )
    assert "must be string" in _call(proto, "echo", {"text": 5})["result"]["content"][0]["text"]
    assert (
        "unknown argument"
        in _call(proto, "echo", {"text": "a", "x": 1})["result"]["content"][0]["text"]
    )
    assert _call(proto, "num", {"n": 5})["result"]["isError"] is False
    assert _call(proto, "num", {"n": "0x10"})["result"]["isError"] is False
    assert _call(proto, "num", {"n": True})["result"]["isError"] is True
    assert "one of" in _call(proto, "num", {"mode": "z"})["result"]["content"][0]["text"]
    assert _call(proto, "missing")["error"]["code"] == -32602


def test_control_tools_are_refused_without_permission():
    allowed = {"control": False}

    def authorize(tool):
        if tool.access == ACCESS_CONTROL and not allowed["control"]:
            return "control is off"
        return ""

    proto = _protocol(authorize=authorize)
    refused = _call(proto, "poke")["result"]
    assert refused["isError"] and "control is off" in refused["content"][0]["text"]
    allowed["control"] = True
    assert _call(proto, "poke")["result"]["isError"] is False


def test_large_results_are_truncated_and_calls_are_reported():
    seen = []
    proto = _protocol(on_call=seen.append)
    text = _call(proto, "big")["result"]["content"][0]["text"]
    assert len(text) < 61_000 and "truncated" in text
    _call(proto, "boom")
    assert [(r.tool, r.ok) for r in seen] == [("big", True), ("boom", False)]


# ---- HTTP -------------------------------------------------------------------


@pytest.fixture
def server():
    srv = McpHttpServer(_protocol())
    srv.start(port=0, token="secret")
    yield srv
    srv.stop()


def _post(srv, body, *, token="secret", headers=None, path="/mcp"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}{path}", data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_http_round_trip_and_notification_status(server):
    status, body = _post(server, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert status == 200
    assert {t["name"] for t in json.loads(body)["result"]["tools"]} >= {"echo", "poke"}
    status, body = _post(server, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert (status, body) == (202, b"")


def test_http_batch(server):
    status, body = _post(
        server,
        [
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ],
    )
    assert status == 200
    assert [r["id"] for r in json.loads(body)] == [1]


def test_http_rejects_missing_or_wrong_token(server):
    assert _post(server, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="")[0] == 401
    assert _post(server, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="nope")[0] == 401


def test_http_rejects_foreign_origin_and_host(server):
    msg = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert _post(server, msg, headers={"Origin": "https://evil.example"})[0] == 403
    assert _post(server, msg, headers={"Origin": "http://localhost:3000"})[0] == 200
    assert _post(server, msg, headers={"Host": "evil.example"})[0] == 403


def test_http_bad_json_unknown_path_and_get(server):
    status, body = _post(server, b"{not json")
    assert status == 400 and json.loads(body)["error"]["code"] == -32700
    assert _post(server, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, path="/other")[0] == 404
    req = urllib.request.Request(
        f"http://127.0.0.1:{server.port}/mcp", headers={"Authorization": "Bearer secret"}
    )
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=5)
    assert err.value.code == 405


def test_server_without_token_accepts_local_calls_and_can_stop_and_restart():
    srv = McpHttpServer(_protocol())
    srv.start(port=0)
    assert _post(srv, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, token="")[0] == 200
    port = srv.port
    srv.stop()
    assert not srv.running
    srv.start(port=port)
    assert srv.running
    srv.stop()


def test_starting_on_a_taken_port_raises_oserror():
    first = McpHttpServer(_protocol())
    first.start(port=0)
    try:
        second = McpHttpServer(_protocol())
        with pytest.raises(OSError):
            second.start(port=first.port)
    finally:
        first.stop()


def test_stdio_bridge_relays_and_reports_unreachable_server(server):
    from etools.mcp_stdio import relay

    url = server.url()
    reply = relay(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}), url, "secret")
    assert json.loads(reply) == {"jsonrpc": "2.0", "id": 7, "result": {}}
    assert (
        relay(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}), url, "secret")
        is None
    )
    bad = relay(json.dumps({"jsonrpc": "2.0", "id": 8, "method": "ping"}), url, "wrong")
    assert json.loads(bad)["error"]["code"] == -32000
    dead = relay(
        json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}),
        "http://127.0.0.1:1/mcp",
        timeout=1,
    )
    assert "cannot reach" in json.loads(dead)["error"]["message"]


def test_client_snippets_are_valid_and_carry_the_token():
    url = "http://127.0.0.1:8765/mcp"
    cursor = json.loads(client_snippet("cursor", url, "tok"))
    assert cursor["mcpServers"]["etools"] == {
        "url": url,
        "headers": {"Authorization": "Bearer tok"},
    }
    assert "headers" not in json.loads(client_snippet("cursor", url))["mcpServers"]["etools"]
    stdio = json.loads(client_snippet("stdio", url, "tok"))["mcpServers"]["etools"]
    assert stdio["args"][3].endswith("mcp_stdio.py")
    assert stdio["env"]["ETOOLS_MCP_TOKEN"] == "tok"
    assert "claude mcp add" in client_snippet("claude_code", url, "tok")
    assert "tools/list" in client_snippet("curl", url, "tok")
    for key, _label in CLIENT_FORMATS:
        client_snippet(key, url, "")
    with pytest.raises(ValueError):
        client_snippet("other", url)


def test_generated_stdio_from_another_directory(server, tmp_path):
    import os
    import subprocess

    config = json.loads(client_snippet("stdio", server.url(), "secret"))["mcpServers"]["etools"]
    calls = [
        {"id": 1, "method": "initialize", "params": {}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "echo", "arguments": {"text": "调试"}},
        },
    ]
    lines = "".join(json.dumps({"jsonrpc": "2.0", **c}) + "\n" for c in calls)
    proc = subprocess.run(
        [config["command"], *config["args"]],
        cwd=tmp_path,
        env={**os.environ, **config["env"]},
        input=lines,
        capture_output=True,
        encoding="utf-8",
        timeout=10,
        check=True,
    )
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3]
    assert replies[-1]["result"]["structuredContent"] == {"echo": "调试"}


def test_invalid_empty_array_arguments():
    reply = _protocol().handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "poke", "arguments": []},
        }
    )
    assert reply["error"]["code"] == -32602
