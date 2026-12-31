"""Device manager pack install and list stay off the GUI thread."""

from __future__ import annotations

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _wait_until(qapp, predicate, seconds: float = 3) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_pack_install_runs_off_the_gui_thread(qapp, monkeypatch) -> None:
    from etools.i18n import tr
    from etools.ui.widgets import device_manager as dm

    gui = threading.get_ident()
    started = threading.Event()
    release = threading.Event()
    seen: dict[str, int] = {}

    def slow_install(pack_id: str) -> tuple[bool, str]:
        seen["thread"] = threading.get_ident()
        started.set()
        release.wait(2)
        return True, f"done {pack_id}"

    monkeypatch.setattr(dm, "install_pack", slow_install)
    panel = dm.DeviceManagerPanel()
    panel.pack_edit.setText("Vendor::Part")
    panel._on_install_pack()

    assert panel.install_pack_btn.isEnabled() is False
    assert started.wait(2)
    assert seen["thread"] != gui
    qapp.processEvents()
    assert tr("devices.pack_installing", pack="Vendor::Part") in panel.hint.text()

    release.set()
    assert _wait_until(qapp, lambda: panel.install_pack_btn.isEnabled())
    assert tr("devices.pack_ok", msg="done Vendor::Part") in panel.hint.text()
    panel.shutdown()
    panel.close()


def test_pack_list_runs_off_the_gui_thread(qapp, monkeypatch) -> None:
    from etools.i18n import tr
    from etools.ui.widgets import device_manager as dm

    gui = threading.get_ident()
    seen: dict[str, int] = {}

    def slow_list() -> list[str]:
        seen["thread"] = threading.get_ident()
        return ["Keil.STM32F1xx_DFP.2.4.0"]

    monkeypatch.setattr(dm, "list_installed_packs", slow_list)
    panel = dm.DeviceManagerPanel()
    panel._on_list_packs()
    assert _wait_until(qapp, lambda: panel.install_pack_btn.isEnabled())
    assert seen["thread"] != gui
    assert panel.device_tree.topLevelItemCount() == 1
    assert "STM32F1" in panel.device_tree.topLevelItem(0).text(1)
    assert tr("devices.pack_count", n=1) in panel.hint.text()
    panel.shutdown()
    panel.close()


def test_shutdown_drops_a_pack_result_after_close(qapp, monkeypatch) -> None:
    from etools.ui.widgets import device_manager as dm

    release = threading.Event()

    def slow_install(_pack_id: str) -> tuple[bool, str]:
        assert release.wait(2)
        return False, "late"

    monkeypatch.setattr(dm, "install_pack", slow_install)
    panel = dm.DeviceManagerPanel()
    panel.pack_edit.setText("Vendor::Part")
    panel._on_install_pack()
    panel.shutdown()
    panel.close()
    release.set()
    assert _wait_until(qapp, lambda: not dm._LIVE_JOBS)


@pytest.fixture(autouse=True)
def isolated_catalog(monkeypatch):
    from etools.core import targets

    monkeypatch.setattr(targets, "has_pack_index", lambda: False)
    monkeypatch.setattr(targets, "scan_pack_targets", lambda: ())
    before = targets.pack_targets
    yield
    targets.set_pack_targets(before)


def test_update_refreshes_pack_targets_and_preserves_typed_target(qapp, monkeypatch):
    from etools.core import targets
    from etools.ui.widgets import device_manager as dm
    from etools.ui.widgets.probe_panel import ProbePanel

    monkeypatch.setattr(targets, "update_pack_index", lambda: 42)
    monkeypatch.setattr(targets, "scan_pack_targets", lambda: ("stm32g474retx",))
    panel = dm.DeviceManagerPanel()
    probe = ProbePanel()
    monkeypatch.setattr(probe, "_remember_knobs", lambda: None)
    probe.target_combo.setEditText("stm32g474retx")
    assert probe.build_target_info().target_override == "stm32g474retx"
    panel.catalog_changed.connect(probe.reload_targets)
    panel.update_pack_btn.click()
    assert _wait_until(qapp, lambda: panel.update_pack_btn.isEnabled())
    assert "42" in panel.hint.text()
    panel.filter_edit.setText("StM32G474rEtX")
    row = panel.device_tree.topLevelItem(0)
    assert [row.text(i) for i in range(3)] == ["STM32G474RETX", "STM32G474RETX", "Pack"]
    panel.device_tree.setCurrentItem(row)
    assert panel._selected_target_name() == "stm32g474retx"
    assert probe.target_combo.currentData() == "stm32g474retx"
    panel.shutdown()
    panel.close()
    probe.close()


def test_install_resolves_one_pack_and_rejects_ambiguous_or_missing(monkeypatch):
    import cmsis_pack_manager as cpm
    from pyocd.target.pack.pack_target import ManagedPacks

    from etools.core.targets import install_pack

    cache = cpm.Cache(True, True)
    pack = {"vendor": "Keil", "pack": "STM32G4xx_DFP", "version": "2.2.0"}
    cache._index = {
        "STM32G474RETx": {"from_pack": pack},
        "STM32G474VETx": {"from_pack": pack},
        "STM32F103RC": {"from_pack": dict(pack, pack="STM32F1xx_DFP")},
    }
    downloaded = []
    monkeypatch.setattr(cpm, "Cache", lambda *_: cache)
    monkeypatch.setattr(cache, "download_pack_list", downloaded.extend)
    monkeypatch.setattr(ManagedPacks, "get_installed_packs", lambda _: downloaded)
    assert not install_pack("STM32")[0]
    assert not install_pack("unknown")[0]
    assert not downloaded
    assert install_pack("stm32g474") == (True, "Keil.STM32G4xx_DFP.2.2.0")
    assert len(downloaded) == 1


def test_search_list_and_engine_actions(qapp, monkeypatch):
    from etools.core import device_packs as packs
    from etools.ui.widgets import device_manager as dm

    panel = dm.DeviceManagerPanel()
    panel.filter_edit.setText("stm32g474retx")
    panel.actions["search"].click()
    assert _wait_until(qapp, lambda: not panel.busy)
    row = panel.device_tree.topLevelItem(0)
    assert [row.text(i) for i in range(4)] == ["STM32G474RETX", "Cortex-M4", "512 KiB", "128 KiB"]
    panel.device_tree.setCurrentItem(row)
    assert panel.pack_edit.text().lower() == "stm32g474retx"
    panel.list_pack_btn.click()
    assert _wait_until(qapp, lambda: not panel.busy)
    panel.device_tree.setCurrentItem(panel.device_tree.topLevelItem(0))
    assert panel.actions["export"].isEnabled()
    assert panel.actions["activate"].isEnabled()
    monkeypatch.setattr(packs, "latest_engine", lambda: "99.0.0")
    panel.actions["check"].click()
    assert _wait_until(qapp, lambda: not panel.busy)
    assert "99.0.0" in panel.hint.text()
    panel.shutdown()
    panel.close()


def test_project_target_support_changes_after_install(qapp, monkeypatch):
    from etools.core import targets
    from etools.ui.widgets.probe_panel import ProbePanel

    panel = ProbePanel()
    monkeypatch.setattr(panel, "_remember_knobs", lambda: None)
    panel.restore_target("test_new_part")
    assert not panel.missing_pack.isHidden()
    assert panel.build_target_info().target_override == "test_new_part"
    targets.set_pack_targets(("test_new_part",))
    panel.reload_targets()
    assert panel.missing_pack.isHidden()
    assert panel.target_combo.currentData() == "test_new_part"
    panel.close()


def test_generic_display_preserves_pyocd_target(qapp, monkeypatch):
    from etools.ui.widgets import device_manager as dm

    monkeypatch.setattr(
        dm,
        "group_targets_by_vendor",
        lambda: {
            "Generic": [("cortex_m", "Generic Cortex-M")],
        },
    )
    panel = dm.DeviceManagerPanel()
    emitted = []
    panel.target_selected.connect(emitted.append)
    assert panel.minimumSizeHint().width() <= 750
    assert panel.custom_name.isHidden()
    panel.management["add_custom"].trigger()
    assert not panel.custom_name.isHidden()
    panel.management["add_custom"].trigger()
    assert panel.custom_name.isHidden()
    for query in ("Generic", "Cortex_M"):
        panel.filter_edit.setText(query)
        row = panel.device_tree.topLevelItem(0)
        assert (row.text(0), row.text(1)) == ("Generic", "Cortex_M")
        panel.device_tree.setCurrentItem(row)
        assert panel._selected_target_name() == "cortex_m"
        panel.use_target.click()
    assert emitted == ["cortex_m", "cortex_m"]
    panel.shutdown()
    panel.close()
