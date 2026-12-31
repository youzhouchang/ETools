import pytest
from test_workbench_lab import window as window

from etools.core.proto_codec import wrap_detex
from etools.core.timeline import Event
from etools.core.timeline_capture import read_capture
from etools.core.transactions import Transactions


def test_port_sequences_and_failures(tmp_path):
    path = tmp_path / "small.proto"
    path.write_text("""syntax="proto3";package detex.light.v1;
    message Request {uint32 seq=1;}
    message Reply {uint32 seq=1;int32 error=2;}
    message DeviceMessage {Reply response=1;}""")
    m = Transactions(50)
    m.configure(path)
    tx = wrap_detex(b"\x08\x01")
    rx = wrap_detex(b"\x0a\x02\x08\x01")

    def add(us, dev, data, way="RX"):
        return m.feed(Event(us, us, "", "serial", way, dev, data))

    for dev in ["a", "b"]:
        add(10, dev, tx, "TX")
    add(20, "b", rx[:4])
    add(21, "a", rx[:-1] + bytes([rx[-1] ^ 1]))
    assert add(4020, "b", rx[4:]) == [{"b.payload.response.seq": 1.0}]
    assert m.stats["b"].p95 == 4.01
    m.advance(60000)
    assert m.stats["a"].loss == 100 and m.stats["a"].crc == 1
    add(61000, "a", tx, "TX")
    add(62000, "a", wrap_detex(b"\x0a\x04\x08\x01\x10\x02"))
    assert m.stats["a"].failed == 1 and m.stats["a"].loss == 50
    add(63000, "b", rx)
    add(64000, "b", tx, "TX")
    assert m.stats["b"].reordered == 1 and m.stats["b"].matched == 2
    add(65000, "b", tx, "TX")
    m.disconnect("b")
    assert m.stats["b"].timeout == 1
    assert m.session_totals("b").matched == 0
    add(66000, "b", tx, "TX")
    add(70000, "b", rx)
    current = m.session_totals("b")
    assert current.matched == 1 and current.timeout == 0 and current.p95 == 4
    assert m.stats["b"].matched == 3 and m.stats["b"].timeout == 1


def test_fleet_and_recording(window, tmp_path):
    w = window
    w.fleet.add_btn.click()
    extra = w.fleet.sessions()[0]
    extra.work_tabs.setCurrentIndex(1)
    assert w.fleet.snapshot() == {"serial2": 1}
    assert w.activity.pages["serial2"] == extra
    file = tmp_path / "all.etlog"
    w.activity.start_recording(file)
    t = w.activity.timeline
    w.serial_page.traffic.packet.emit("RX", "A", b"a")
    extra.traffic.packet.emit("TX", "B", b"b")
    writer = w.activity.stop_recording()
    writer.thread.join(2)
    w.activity._check_disk()
    assert not writer.thread.is_alive()
    a, b = list(read_capture(file))
    assert (a.peer, b.peer) == ("A", "B")
    assert b.elapsed_us - a.elapsed_us == t.events[-1].elapsed_us - t.events[-2].elapsed_us
    extra._retry_port = "B"
    assert w.fleet.claimed(w.serial_page, "B")
    extra._retry_port = ""


def test_units(window):
    from etools.ui.widgets.signal_setup import SignalSetup, defaults

    lab = window._activity_dialog.lab
    spec = defaults("dev.rpm")
    form = SignalSetup(lab, spec)
    for key, value in dict(
        offset="2", scale=".01", unit="Hz", warn_high="10", crit_high="9"
    ).items():
        form.inputs[key].setText(value)
    form.apply()
    assert not form.result()
    form.inputs["crit_high"].setText("20")
    form.apply()
    assert form.result()
    dash = window.dashboard_page
    dash._items.append(form.spec)
    dash.lua_source("protocol")
    dash._rebuild()
    lab.rebuild()
    window.activity.timeline.add("serial", "RX", "dev", bytes.fromhex("AA 55 E8 03 00 00"))
    window.activity.flush_dashboard()
    assert dash._last_frame["dev.rpm"] == 1000
    assert lab.trace.series["dev.rpm"][-1][1] == 12
    assert lab.trace.levels["dev.rpm"] == "warn"


def test_editor(window, tmp_path):
    from etools.ui.widgets.message_editor import MessageEditor

    page = window._activity_dialog.proto
    path = tmp_path / "editor.proto"
    path.write_text("""syntax="proto3";message Root {
    enum Mode {OFF=0;ON=1;} message Child {Mode mode=1;bytes id=2;}
    oneof arg {int32 a=1; Child b=2;}
    repeated int32 nums=3;map<string,int32> counts=4;}""")
    page.path.setText(str(path))
    page.message.setText("Root")
    page.text.setPlainText('a:1 nums:8 counts {key:"port" value:5}')
    ed = MessageEditor(page)
    child = ed.tree.topLevelItem(1)
    child.setExpanded(True)
    ed.tree.itemWidget(child.child(0), 2).setCurrentText("ON")
    ed.tree.itemWidget(child.child(1), 2).setText("AB CD")
    nums = ed.tree.topLevelItem(2)
    ed.tree.setCurrentItem(nums)
    ed.add()
    ed.tree.itemWidget(nums.child(1), 2).setText("9")
    ed.apply()
    assert ed.result(), ed.status.text()
    text = page.text.toPlainText()
    assert "a:" not in text and "mode: ON" in text and "nums: 9" in text and "value: 5" in text


def test_batch_errors():
    from etools.core.lua_host import LuaHost

    host = LuaHost()
    if not host.available():
        pytest.skip("Lua unavailable")
    rows = []
    host.case_hook = lambda *a: rows.append(a)
    host.run_script(
        """
    local t=etools.test
    t.case("ok",function() return true end)
    t.case("bad",function() error("bad checksum") end)
    t.case("false",function() return false end)
    t.case("summary",function() return t.summary().failed==2 end)
    """,
        flash_writes=False,
    )
    assert host.wait(4)
    assert [r[2] for r in rows] == [True, False, False, True]


def test_parallel_serial_entry_only_in_start_menu(window):
    from PySide6.QtWidgets import QPushButton

    from etools.i18n import tr

    window.shell.set_current_tool("serial")
    menus = [a.menu() for a in window.menuBar().actions() if a.menu()]
    assert menus[0].title() == tr("menu.start")
    label = tr("bench.fleet")
    actions = [a for m in menus for a in m.actions() if a.text() == label]
    assert len(actions) == 1 and actions[0] in menus[0].actions()
    assert actions[0].shortcut().toString() == "Ctrl+Shift+U"
    assert not any(b.text() == label for b in window.serial_page.findChildren(QPushButton))
    actions[0].trigger()
    assert window.fleet.isVisible() and len(window.fleet.sessions()) == 1
