"""Release regressions for bus identity, reservations and paged capture reads."""

from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from etools.core import canopen, modbus
from etools.core.capture_buffer import CaptureBuffer
from etools.core.mcp_server import ToolError
from etools.core.mcp_sessions import Sessions
from etools.core.timeline import Event
from etools.core.timeline_capture import CaptureIndex, Recorder, read_capture
from etools.ui.mcp_tools_links import register


@pytest.mark.parametrize("mode", modbus.MODES)
def test_wrong_device_and_echo_are_not_success(mode):
    query = modbus.build_read_holding(1, 12, 1, mode)
    matcher = modbus.ReplyMatcher(query, mode)
    noise = b"".join(
        modbus.frame(mode, unit, pdu)
        for unit, pdu in [(2, b"\x03\x02\x00\x01"), (1, b"\x04\x02\x00\x01"), (1, b"\x03\x01\x01")]
    )
    good = modbus.frame(mode, 1, b"\x03\x02\x00\x05")
    assert not matcher(noise + good[:3])
    assert matcher(noise + good)
    assert matcher.response["data"] == b"\x00\x05"
    write = modbus.build_write_register(1, 4, 42, mode)
    with pytest.raises(ValueError):
        modbus.match_response(write, modbus.build_write_register(1, 5, 42, mode), mode)
    assert modbus.match_response(write, write, mode)["value"] == 42


def test_modbus_ignores_other_peers_and_old_transactions():
    buf = CaptureBuffer()

    def send(raw, peer):
        tid = int.from_bytes(raw[:2], "big")
        assert peer == "A"
        for label, transaction, value in [("B", tid, 42), ("A", tid - 1, 43), ("A", tid, 44)]:
            buf.add("rx", modbus.frame_tcp(1, bytes([3, 2, 0, value]), transaction), peer=label)

    page = SimpleNamespace(
        is_open=True, mcp_status=lambda: {"mode": "server", "peers": ["A", "B"]}, mcp_send=send
    )
    ctx = SimpleNamespace(page=lambda s: page, gui=lambda f: f(), buffer=lambda s: buf)
    tools = {}
    register(ctx, lambda name, desc, fn, *args, **kw: tools.update({name: fn}))
    args = dict(mode="tcp", source="ethernet", address=0)
    with pytest.raises(ToolError):
        tools["modbus_read"](args)
    assert tools["modbus_read"]({**args, "peer": "A"})["values"] == [44]


def test_sdo_checks_object_and_command():
    _, query = canopen.sdo_write_request(1, 0x2000, 0, b"\x01")
    key = query[1:4]
    for wrong in ("6001200100000000", "6000200100000000", "4300200000000000", "60002000"):
        assert not canopen.matches_sdo(query, bytes.fromhex(wrong), key)
    assert canopen.matches_sdo(query, bytes.fromhex("6000200000000000"), key)
    _, segment = canopen.sdo_upload_segment_request(1, 1)
    assert not canopen.matches_sdo(segment, bytes(8), key)


def test_timed_out_rpc_does_not_release_pending_write():
    sessions = Sessions()
    future = Future()
    sessions.reserve("serial")
    sessions.track_write("serial", future)
    sessions.release("serial")
    for source in ("serial", "*"):
        with pytest.raises(ToolError):
            sessions.reserve(source)
    sessions.reserve("serial2")
    future.set_result(1)
    sessions.reserve("serial")


def test_replay_checkpoints_and_overwrite(tmp_path, monkeypatch):
    from etools.core import timeline_capture as capture
    from etools.core.mcp_paths import PathPolicy

    path = tmp_path / "test.etlog"

    def record(n):
        writer = Recorder(path)
        for i in range(1, n + 1):
            writer.push(Event(i, i, "", "serial", "RX", "A", b"data"))
        writer.close()
        assert not writer.error

    record(20)
    index = CaptureIndex()
    assert len(list(read_capture(path, index=index))) == 20
    count = 0
    loads = capture.json.loads

    def counted(line):
        nonlocal count
        count += 1
        return loads(line)

    monkeypatch.setattr(capture.json, "loads", counted)
    assert [e.seq for e in read_capture(path, index=index, after=18)] == [19, 20]
    assert count == 2
    record(2)
    assert not list(read_capture(path, index=index, after=18))
    assert count == 4
    with path.open("ab") as f:
        f.truncate(129 * 1024 * 1024)
    assert PathPolicy(tmp_path).resolve_input(str(path), "capture") == path


def test_mismatched_ack_cannot_confirm_sdo_write():
    buf = CaptureBuffer()

    def send(*args):
        buf.add("rx", bytes.fromhex("6001200100000000"), peer="581")
        return True

    page = SimpleNamespace(is_open=True, lua_send_frame=send)
    ctx = SimpleNamespace(page=lambda s: page, gui=lambda f: f(), buffer=lambda s: buf)
    tools = {}
    register(ctx, lambda name, desc, fn, *args, **kw: tools.update({name: fn}))
    with pytest.raises(ToolError, match="No matching SDO"):
        tools["canopen_sdo_write"](dict(node=1, index=0x2000, subindex=0, value=1, timeout_ms=100))


def test_slow_disk_does_not_block_gui_stop():
    from threading import Event as Flag

    from etools.ui.activity import ActivityCenter

    writer = SimpleNamespace(done=Flag(), thread=SimpleNamespace(is_alive=lambda: True))
    writer.request_stop = writer.done.set
    center = SimpleNamespace(
        recorder=writer,
        recording_changed=SimpleNamespace(emit=lambda text: None),
        check_disk=SimpleNamespace(start=lambda ms: None),
    )
    center._check_disk = lambda: ActivityCenter._check_disk(center)
    assert ActivityCenter.stop_recording(center) is writer
    assert writer.done.is_set() and center.recorder is writer
