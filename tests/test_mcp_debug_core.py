"""Core helpers behind the MCP debugging tools (no GUI, no hardware)."""

from __future__ import annotations

import logging
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from etools.core import canopen, modbus
from etools.core.diag_rules import diagnose_connection
from etools.core.error_ring import ErrorRing, classify
from etools.core.fault_hints import describe_address, explain_fault
from etools.core.log_tail import search_log
from etools.core.mcp_jobs import CANCELLED, DONE, FAILED, JobManager
from etools.core.mcp_paths import PathPolicy
from etools.core.mcp_server import ToolError
from etools.core.mem_policy import Region, check_write, region_for
from etools.core.models import ConnectionState
from etools.core.svd_index import (
    SvdError,
    SvdIndex,
    apply_fields,
    decode_fields,
    load_svd_file,
)

# ---------------------------------------------------------------------------
# PathPolicy
# ---------------------------------------------------------------------------


def _policy(tmp_path: Path, extra: list[str] | None = None, sibling: str = "") -> PathPolicy:
    return PathPolicy(
        tmp_path / "out",
        extra_dirs=lambda: extra or [],
        sibling_of=lambda: [sibling] if sibling else [],
    )


def test_path_policy_reads_only_allowed_roots_and_types(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "app.hex").write_text(":00000001FF\n")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "app.hex").write_text(":00000001FF\n")
    (out / "notes.pem").write_text("secret")
    policy = _policy(tmp_path)

    assert policy.resolve_input("app.hex", "firmware") == (out / "app.hex").resolve()
    with pytest.raises(ToolError, match="outside"):
        policy.resolve_input(str(outside / "app.hex"), "firmware")
    with pytest.raises(ToolError, match="not a firmware"):
        policy.resolve_input("notes.pem", "firmware")
    with pytest.raises(ToolError, match="not found"):
        policy.resolve_input("missing.hex", "firmware")


def test_path_policy_blocks_traversal_and_symlink_escape(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    secret = tmp_path / "secret.bin"
    secret.write_bytes(b"x")
    policy = _policy(tmp_path)

    with pytest.raises(ToolError, match="outside"):
        policy.resolve_input("../secret.bin", "firmware")
    link = out / "link.bin"
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ToolError, match="outside"):
        policy.resolve_input(str(link), "firmware")


def test_path_policy_extra_dirs_and_sibling_files(tmp_path: Path) -> None:
    extra = tmp_path / "proj"
    (extra / "sub").mkdir(parents=True)
    (extra / "sub" / "fw.elf").write_bytes(b"\x7fELF")
    picked = tmp_path / "picked"
    picked.mkdir()
    (picked / "fw.hex").write_text(":00000001FF\n")
    (picked / "sub").mkdir()
    (picked / "sub" / "deep.hex").write_text(":00000001FF\n")
    policy = _policy(tmp_path, [str(extra)], str(picked / "fw.hex"))

    assert policy.resolve_input(str(extra / "sub" / "fw.elf"), "elf").name == "fw.elf"
    # The folder of the user's chosen firmware is readable, but only directly inside it.
    assert policy.resolve_input(str(picked / "fw.hex"), "firmware").name == "fw.hex"
    with pytest.raises(ToolError, match="outside"):
        policy.resolve_input(str(picked / "sub" / "deep.hex"), "firmware")
    assert str(extra.resolve()) in policy.describe()["readable_trees"]


def test_path_policy_output_names_are_sanitised_and_unique(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    first = policy.output_path("../../etc/passwd.txt")
    assert first.parent == (tmp_path / "out")
    assert first.name == "passwd.txt"
    first.write_text("a")
    second = policy.output_path("passwd.txt")
    assert second != first and second.parent == first.parent
    assert policy.output_path("dump").suffix == ".bin"
    with pytest.raises(ToolError, match="may only be"):
        policy.output_path("evil.exe")


# ---------------------------------------------------------------------------
# mem_policy
# ---------------------------------------------------------------------------

_REGIONS = [
    Region(0x0800_0000, 0x0810_0000, is_flash=True, name="flash"),
    Region(0x2000_0000, 0x2002_0000, is_ram=True, name="sram"),
]


def test_memory_writes_allow_ram_and_ordinary_peripherals() -> None:
    assert check_write(_REGIONS, "stm32f407vg", 0x2000_0000, 16) == ""
    assert check_write(_REGIONS, "stm32f407vg", 0x4002_0014, 4) == ""  # GPIOA ODR


def test_memory_writes_refuse_flash_and_flash_controller() -> None:
    assert "flash" in check_write(_REGIONS, "stm32f407vg", 0x0800_0000, 4)
    assert "flash controller" in check_write(_REGIONS, "stm32f407vg", 0x4002_3C00, 4)
    assert "system" in check_write(_REGIONS, "stm32f407vg", 0xE000_ED00, 4)
    assert "not RAM" in check_write(_REGIONS, "stm32f407vg", 0x1000_0000, 4)
    assert "leaves" in check_write(_REGIONS, "stm32f407vg", 0xFFFF_FFFC, 8)


def test_unknown_chip_family_may_only_write_ram() -> None:
    assert check_write(_REGIONS, "mystery_mcu", 0x2000_0000, 4) == ""
    assert "known chip family" in check_write(_REGIONS, "mystery_mcu", 0x4000_0000, 4)


def test_region_for_requires_whole_range() -> None:
    assert region_for(_REGIONS, 0x0800_0000, 0x1000, flash=True) is not None
    assert region_for(_REGIONS, 0x080F_FFFF, 4, flash=True) is None
    assert region_for(_REGIONS, 0x2000_0000, 4, flash=True) is None


# ---------------------------------------------------------------------------
# SVD
# ---------------------------------------------------------------------------

_SVD = """<?xml version="1.0" encoding="utf-8"?>
<device schemaVersion="1.3" xmlns:xs="http://www.w3.org/2001/XMLSchema-instance">
  <name>TESTCHIP</name><version>1.0</version><addressUnitBits>8</addressUnitBits><width>32</width>
  <peripherals>
    <peripheral>
      <name>GPIOA</name><baseAddress>0x40020000</baseAddress>
      <registers>
        <register>
          <name>MODER</name><addressOffset>0x0</addressOffset><size>32</size>
          <access>read-write</access><resetValue>0x0</resetValue>
          <fields>
            <field><name>MODER0</name><bitOffset>0</bitOffset><bitWidth>2</bitWidth>
              <enumeratedValues><enumeratedValue><name>Output</name><value>1</value>
              </enumeratedValue></enumeratedValues></field>
            <field><name>MODER1</name><bitOffset>2</bitOffset><bitWidth>2</bitWidth></field>
          </fields>
        </register>
        <register>
          <name>ODR</name><addressOffset>0x14</addressOffset><size>32</size>
          <access>read-write</access><resetValue>0x0</resetValue>
        </register>
      </registers>
    </peripheral>
  </peripherals>
</device>
"""


@pytest.fixture
def svd_index(tmp_path: Path) -> SvdIndex:
    path = tmp_path / "test.svd"
    path.write_text(_SVD)
    return SvdIndex(load_svd_file(path))


def test_svd_lookup_is_case_insensitive_and_reports_addresses(svd_index: SvdIndex) -> None:
    assert svd_index.device_name == "TESTCHIP"
    assert svd_index.peripheral_names() == ["GPIOA"]
    ref = svd_index.register("gpioa", "odr")
    assert ref.address == 0x4002_0014 and ref.full_name == "GPIOA.ODR"
    found = svd_index.find_address(0x4002_0014)
    assert found is not None and found.name == "ODR"
    assert svd_index.find_address(0x4003_0000) is None


def test_svd_errors_list_what_exists(svd_index: SvdIndex) -> None:
    with pytest.raises(SvdError, match="GPIOA"):
        svd_index.peripheral("NOPE")
    with pytest.raises(SvdError, match="MODER"):
        svd_index.register("GPIOA", "NOPE")


def test_svd_fields_decode_and_apply(svd_index: SvdIndex) -> None:
    ref = svd_index.register("GPIOA", "MODER")
    fields = {f["name"]: f for f in decode_fields(ref, 0b0101)}
    assert fields["MODER0"]["value"] == 1 and fields["MODER0"]["meaning"] == "Output"
    assert fields["MODER1"]["value"] == 1
    assert apply_fields(ref, 0b1111, {"MODER0": 0}) == 0b1100
    with pytest.raises(SvdError, match="does not fit"):
        apply_fields(ref, 0, {"MODER0": 4})
    with pytest.raises(SvdError, match="unknown field"):
        apply_fields(ref, 0, {"NOPE": 1})


# ---------------------------------------------------------------------------
# Jobs and the error ring
# ---------------------------------------------------------------------------


def test_job_runs_to_done_and_reports_result() -> None:
    jobs = JobManager()
    job = jobs.start("t", "label", lambda j: {"answer": 42})
    assert jobs.wait(job, 2)
    assert job.state == DONE and job.snapshot()["result"] == {"answer": 42}
    assert jobs.get(job.id) is job
    with pytest.raises(ToolError, match="unknown job"):
        jobs.get("nope")


def test_job_failure_and_tool_error_are_reported() -> None:
    jobs = JobManager()

    def boom(_job) -> None:
        raise ToolError("nope")

    job = jobs.start("t", "x", boom)
    jobs.wait(job, 2)
    assert job.state == FAILED and job.error == "nope"
    other = jobs.start("t", "y", lambda j: 1 / 0)
    jobs.wait(other, 2)
    assert other.state == FAILED and "ZeroDivisionError" in other.error


def test_exclusive_jobs_do_not_overlap_and_can_be_cancelled() -> None:
    jobs = JobManager()
    release = threading.Event()

    def slow(job) -> str:
        while not release.is_set() and not job.cancelled:
            time.sleep(0.01)
        return "stopped"

    first = jobs.start("flash", "first", slow, exclusive=True)
    with pytest.raises(ToolError, match="still running"):
        jobs.start("flash", "second", slow, exclusive=True)
    jobs.cancel(first.id)
    assert jobs.wait(first, 2) and first.state == CANCELLED
    again = jobs.start("flash", "third", lambda j: "ok", exclusive=True)
    assert jobs.wait(again, 2)


def test_error_ring_classifies_and_filters() -> None:
    ring = ErrorRing(capacity=3)
    logger = logging.getLogger("etools.probe.test")
    logger.propagate = False
    logger.addHandler(ring)
    logger.setLevel(logging.DEBUG)
    try:
        logger.info("ignored")
        logger.warning("Could not unlock target: no ACK, target not responding")
        logger.error("something else")
        records = ring.recent(10)
        assert [r.level for r in records] == ["WARNING", "ERROR"]
        assert records[0].category and records[0].suggestion
        assert ring.recent(10, min_level="ERROR")[0].message == "something else"
        newest = ring.last_seq
        assert ring.recent(10, after_seq=newest) == []
        for index in range(5):
            logger.error("e%d", index)
        assert len(ring.recent(50)) == 3
    finally:
        logger.removeHandler(ring)


def test_classify_returns_none_for_unknown_text() -> None:
    assert classify("everything is fine") is None


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------


def _codes(result: dict) -> list[str]:
    return [f["code"] for f in result["findings"]]


def test_diagnosis_flags_serial_dtr_rts_when_probe_cannot_connect() -> None:
    result = diagnose_connection(
        {
            "probe_connected": False,
            "probes_found": 1,
            "serial": {"open": True, "port": "COM3", "dtr": True, "rts": True},
            "recent_errors": [],
        }
    )
    assert "serial_dtr_rts" in " ".join(_codes(result)) or any(
        "DTR" in f["message"] for f in result["findings"]
    )
    assert result["verdict"] != "connected"


def test_diagnosis_reports_missing_probe_and_busy_work() -> None:
    result = diagnose_connection({"probe_connected": False, "probes_found": 0})
    assert "no_probe" in _codes(result)
    busy = diagnose_connection(
        {"probe_connected": True, "busy_with": ["MCP job j1 (read)"], "core_state": "halted"}
    )
    assert {"probe_busy", "connected", "core_halted"} <= set(_codes(busy))


def test_fault_explanations_name_the_cause() -> None:
    lines = explain_fault(
        ["HFSR.FORCED", "BFSR.PRECISERR"],
        bfar=0x0,
        stacked_pc_symbol="parse+0x12",
        lr=0xFFFFFFF9,
    )
    text = "\n".join(lines)
    assert "NULL pointer" in text and "parse+0x12" in text and "MSP" in text
    assert "imprecise" in "\n".join(explain_fault(["BFSR.IMPRECISERR"], stacked_pc_symbol="f+0x1"))
    assert "No fault bits" in explain_fault([])[0]
    assert "peripheral" in describe_address(0x4000_1000)


# ---------------------------------------------------------------------------
# Protocol helpers
# ---------------------------------------------------------------------------


def test_modbus_response_length_waits_for_a_full_frame() -> None:
    frame = modbus.frame_rtu(1, bytes([0x03, 0x04, 0x00, 0x0A, 0x00, 0x0B]))
    assert modbus.response_length(frame[:2]) is None
    assert modbus.response_length(frame[:3]) == len(frame)
    assert modbus.response_length(modbus.frame_rtu(1, bytes([0x83, 0x02]))) == 5
    tcp = modbus.frame_tcp(1, bytes([0x03, 0x02, 0x00, 0x01]))
    assert modbus.response_length(tcp[:5], modbus.MODE_TCP) is None
    assert modbus.response_length(tcp, modbus.MODE_TCP) == len(tcp)
    ascii_frame = modbus.frame_ascii(1, bytes([0x03, 0x02, 0x00, 0x01]))
    assert modbus.response_length(ascii_frame[:-1], modbus.MODE_ASCII) is None
    assert modbus.response_length(ascii_frame, modbus.MODE_ASCII) == len(ascii_frame)


def test_modbus_write_coils_pdu_packs_bits() -> None:
    pdu = modbus.build_pdu_write_coils(
        0x0013, [True, False, True, True, False, False, True, True, True]
    )
    assert pdu == bytes([0x0F, 0x00, 0x13, 0x00, 0x09, 0x02, 0xCD, 0x01])


def test_canopen_segmented_upload_helpers() -> None:
    cob, request = canopen.sdo_upload_segment_request(5, 1)
    assert cob == 0x605 and request[0] == 0x70
    segmented, size, _data = canopen.parse_sdo_upload_initiate(
        bytes([0x41, 0x08, 0x10, 0x00]) + struct.pack("<I", 9)
    )
    assert segmented and size == 9
    expedited = canopen.parse_sdo_upload_initiate(bytes([0x43, 0x00, 0x10, 0x00, 1, 2, 3, 4]))
    assert expedited == (False, 4, bytes([1, 2, 3, 4]))
    first = canopen.parse_sdo_segment(bytes([0x00]) + b"ABCDEFG")
    assert first.ok and first.data == b"ABCDEFG" and not first.last and first.toggle == 0
    last = canopen.parse_sdo_segment(bytes([0x10 | (5 << 1) | 1]) + b"HI" + bytes(5))
    assert last.ok and last.data == b"HI" and last.last and last.toggle == 1
    abort = canopen.parse_sdo_segment(bytes([0x80, 0, 0, 0]) + struct.pack("<I", 0x06020000))
    assert not abort.ok and abort.error


# ---------------------------------------------------------------------------
# Lua
# ---------------------------------------------------------------------------


def _lua_host():
    pytest.importorskip("lupa")
    from etools.core.lua_host import LuaHost

    host = LuaHost()
    logs: list[str] = []
    host.set_log_hook(logs.append)
    done: list[tuple[bool, str]] = []
    host.set_done_hook(lambda ok, msg: done.append((ok, msg)))
    return host, logs, done


def test_lua_check_syntax_reports_line_numbers() -> None:
    pytest.importorskip("lupa")
    from etools.core.lua_host import LuaHost

    assert LuaHost.check_syntax("local x = 1\nreturn x") == ""
    message = LuaHost.check_syntax("local x = \nif then")
    assert "script:" in message and message


def test_lua_print_goes_to_the_log_hook() -> None:
    host, logs, done = _lua_host()
    host.run_script("print('a', 1, true)")
    assert host.wait(3)
    assert logs == ["a\t1\ttrue"] and done[0][0] is True


def test_lua_stop_interrupts_a_busy_loop() -> None:
    host, _logs, done = _lua_host()
    host.run_script("while true do end")
    time.sleep(0.2)
    assert host.running
    host.stop()
    assert host.wait(5)
    assert done and done[0][0] is False and "stopped" in done[0][1]


def test_lua_restricted_flash_table_cannot_erase() -> None:
    host, logs, done = _lua_host()
    host.run_script(
        "etools.app.log(tostring(etools.flash.read_mem)); "
        "local ok, err = pcall(etools.flash.erase_all); "
        "etools.app.log(tostring(ok)); etools.app.log(tostring(err))",
        flash_writes=False,
    )
    assert host.wait(3)
    assert logs[0] != "nil" and logs[1] == "false"
    assert "allow_flash" in logs[2]
    host.run_script("etools.app.log(tostring(etools.flash.erase_all))", flash_writes=True)
    assert host.wait(3)
    assert logs[-1] != "nil"


# ---------------------------------------------------------------------------
# Log search
# ---------------------------------------------------------------------------


def test_search_log_filters_by_text_regex_level_and_logger(tmp_path: Path) -> None:
    now = time.strftime("%Y-%m-%d %H:%M:%S") + ",123"
    old = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 7200)) + ",001"
    log = tmp_path / "etools.log"
    log.write_text(
        f"{old} [INFO] etools.probe: old connect\n"
        f"{now} [INFO] etools.serial: opened COM3\n"
        f"{now} [ERROR] etools.probe: connect failed 0x1f\n"
        "Traceback (most recent call last):\n  boom\n"
        f"{now} [WARNING] etools.probe: slow reply\n",
        encoding="utf-8",
    )
    assert len(search_log(log, "connect")) == 2
    assert search_log(log, "connect", since_s=600)[0].endswith(
        "connect failed 0x1f\nTraceback (most recent call last):\n  boom"
    )
    assert len(search_log(log, r"0x[0-9a-f]+", regex=True)) == 1
    assert len(search_log(log, "", level="WARNING")) == 2
    assert len(search_log(log, "", logger="serial")) == 1


# ---------------------------------------------------------------------------
# ELF symbols
# ---------------------------------------------------------------------------

_C_SOURCE = """
struct pair { unsigned char a; short b; };
struct config { unsigned int magic; struct pair p; char name[8]; float gain; };
volatile struct config g_config = { 0xCAFEBABE, { 7, -2 }, "etools", 1.5f };
volatile unsigned int g_counter = 5;
volatile unsigned short g_table[4] = { 1, 2, 3, 4 };
int add(int x, int y) { return x + y; }
int main(void) { return add(g_counter, 1); }
"""


@pytest.fixture(scope="module")
def elf_path(tmp_path_factory) -> Path:
    gcc = shutil.which("arm-none-eabi-gcc")
    if gcc is None:
        pytest.skip("arm-none-eabi-gcc not installed")
    work = tmp_path_factory.mktemp("elf")
    source = work / "demo.c"
    source.write_text(_C_SOURCE)
    out = work / "demo.elf"
    cmd = [
        gcc, "-mcpu=cortex-m4", "-mthumb", "-g", "-O0", "-nostdlib", "-nostartfiles",
        "-Wl,-Ttext=0x08000000", "-Wl,-Tdata=0x20000000", "-Wl,-e,main",
        str(source), "-o", str(out),
    ]  # fmt: skip
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        pytest.skip(f"cannot build the test ELF: {result.stderr[:200]}")
    return out


def test_elf_lookup_line_and_variable_types(elf_path: Path) -> None:
    from etools.core.elf_symbols import decode_type, load_symbols, resolve_member_path

    table = load_symbols(elf_path)
    assert load_symbols(elf_path) is table  # cached by mtime
    add = table.lookup(next(s for s in table._symbols if s[2] == "add")[0] + 2)
    assert add is not None and add.name == "add" and add.offset == 2 and add.kind == "function"
    line = table.line_for(add.address)
    assert line is not None and line.file.endswith("demo.c") and line.line > 0

    config = table.variable("g_config")
    assert config is not None and config.address >= 0x2000_0000
    assert table.variables_named("g_counter")[0].size == 4
    assert [v.name for v in table.find_variables("g_cou")] == ["g_counter"]

    raw = bytes(
        struct.pack("<I", 0xCAFEBABE) + bytes([7, 0]) + struct.pack("<h", -2)
        + b"etools\0\0" + struct.pack("<f", 1.5)
    )  # fmt: skip
    value = decode_type(raw.ljust(config.size, b"\0"), config.type_info)
    assert value["magic"] == 0xCAFEBABE
    assert value["p"] == {"a": 7, "b": -2}
    assert value["name"] == "etools"
    assert value["gain"] == pytest.approx(1.5)

    offset, size, info = resolve_member_path(config, ".p.b")
    assert (offset, size) == (config.size - config.size + offset, 2) and info is not None
    table_var = table.variable("g_table")
    offset, size, _info = resolve_member_path(table_var, "[2]")
    assert (offset, size) == (4, 2)
    with pytest.raises(ValueError, match="no member"):
        resolve_member_path(config, ".missing")
    with pytest.raises(ValueError, match="outside the array"):
        resolve_member_path(table_var, "[9]")
    with pytest.raises(ValueError, match="cannot parse"):
        resolve_member_path(config, "..p")


# ---------------------------------------------------------------------------
# Driver helpers with a fake target
# ---------------------------------------------------------------------------


class _FakeTarget:
    def __init__(self, memory: dict[int, int]) -> None:
        self.memory = memory
        self.writes: list[tuple[str, int, object]] = []

    def read_memory_block8(self, address: int, size: int) -> list[int]:
        return [self.memory.get(address + i, 0xFF) for i in range(size)]

    def read32(self, address: int) -> int:
        return int.from_bytes(bytes(self.read_memory_block8(address, 4)), "little")

    def write_memory_block8(self, address: int, data: bytes) -> None:
        self.writes.append(("b8", address, bytes(data)))

    def write16(self, address: int, value: int) -> None:
        self.writes.append(("w16", address, value))

    def write32(self, address: int, value: int) -> None:
        self.writes.append(("w32", address, value))


def _driver(target: _FakeTarget):
    from etools.core.pyocd_driver import PyOCDDriver

    driver = PyOCDDriver()
    driver._session = SimpleNamespace(target=target)
    driver._set_state(ConnectionState.CONNECTED)
    return driver


def test_compare_segments_reports_mismatching_ranges() -> None:
    memory = {0x0800_0000 + i: i for i in range(16)}
    memory[0x0800_0004] = 0xEE
    memory[0x0800_0005] = 0xEE
    driver = _driver(_FakeTarget(memory))
    segment = (0x0800_0000, bytes(range(16)))

    report = driver.compare_segments([segment])
    assert report["match"] is False and report["bytes_different"] == 2
    assert report["mismatches"][0]["address"] == "0x08000004"
    assert report["mismatches"][0]["length"] == 2
    memory[0x0800_0004], memory[0x0800_0005] = 4, 5
    assert driver.compare_segments([segment])["match"] is True


def test_write_memory_bytes_uses_the_requested_width() -> None:
    target = _FakeTarget({})
    driver = _driver(target)
    driver.write_memory_bytes(0x2000_0000, b"\x01\x02", width=8)
    driver.write_memory_bytes(0x2000_0010, struct.pack("<HH", 0x1234, 0x5678), width=16)
    driver.write_memory_bytes(0x4002_0014, struct.pack("<I", 0xA5A5A5A5), width=32)
    assert target.writes == [
        ("b8", 0x2000_0000, b"\x01\x02"),
        ("w16", 0x2000_0010, 0x1234),
        ("w16", 0x2000_0012, 0x5678),
        ("w32", 0x4002_0014, 0xA5A5A5A5),
    ]
    with pytest.raises(ValueError, match="multiples"):
        driver.write_memory_bytes(0x2000_0001, b"\x00\x00\x00\x00", width=32)
    with pytest.raises(ValueError, match="width"):
        driver.write_memory_bytes(0x2000_0000, b"\x00", width=64)
    words = driver.read_memory_words(0x4002_0014, 1)
    assert words == [0xFFFFFFFF]
    with pytest.raises(ValueError, match="aligned"):
        driver.read_memory_words(0x4002_0015, 1)


def test_erase_range_goes_through_flash_eraser(monkeypatch) -> None:
    """``target.flash`` does not exist in current pyOCD; the eraser works from the memory map."""
    import pyocd.flash.eraser as eraser_mod

    calls: list[object] = []

    class _Eraser:
        Mode = eraser_mod.FlashEraser.Mode

        def __init__(self, session, mode) -> None:
            calls.append(mode)

        def erase(self, addresses=None) -> None:
            calls.append(addresses)

    monkeypatch.setattr(eraser_mod, "FlashEraser", _Eraser)

    class _Map:
        regions: list = []

        def get_region_for_address(self, address: int):
            # Two flash banks with a hole between 0x0810_0000 and 0x0812_0000.
            if 0x0800_0000 <= address < 0x0810_0000:
                return SimpleNamespace(is_flash=True, start=0x0800_0000, length=0x10_0000)
            if 0x0812_0000 <= address < 0x0820_0000:
                return SimpleNamespace(is_flash=True, start=0x0812_0000, length=0xE_0000)
            return SimpleNamespace(is_flash=False) if address < 0x4000_0000 else None

    target = _FakeTarget({})
    target.memory_map = _Map()
    driver = _driver(target)
    result = driver.erase_range(0x080E_0000, 0x2_0000)
    assert result.ok, result.message
    assert calls == [_Eraser.Mode.SECTOR, [(0x080E_0000, 0x0810_0000)]]
    calls.clear()
    # RAM is not flash: the eraser would only log a warning and report success.
    assert not driver.erase_range(0x2000_0000, 0x1000).ok
    # Both ends are flash, but the middle is a hole.
    assert not driver.erase_range(0x080F_0000, 0x0004_0000).ok
    assert calls == []


def test_contiguous_flash_span_joins_banks() -> None:
    from etools.core.pyocd_driver import contiguous_span

    banks = [(0x0800_0000, 0x10_0000), (0x0810_0000, 0x10_0000)]
    assert contiguous_span(banks, 0x0800_0000, 0x10_0000) == (0x0800_0000, 0x20_0000)
    # Starting from the upper bank still reports the whole flash.
    assert contiguous_span(banks, 0x0810_0000, 0x10_0000) == (0x0800_0000, 0x20_0000)
    assert contiguous_span(banks[:1], 0x0800_0000, 0x10_0000) == (0x0800_0000, 0x10_0000)
    # A bank that is not adjacent (external flash, option bytes) is left out.
    far = banks[:1] + [(0x9000_0000, 0x1000)]
    assert contiguous_span(far, 0x0800_0000, 0x10_0000) == (0x0800_0000, 0x10_0000)
