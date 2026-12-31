"""Device support runs offline in tests and never contacts a probe."""

from pathlib import Path
from zipfile import BadZipFile, ZipFile

import pytest

from etools.core import device_packs as packs


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from cmsis_pack_manager import Cache

    monkeypatch.setattr(packs, "get_config_dir", lambda: tmp_path / "cfg")
    folder = str(tmp_path / "cmsis")
    cache = Cache(True, True, json_path=folder, data_path=folder)
    monkeypatch.setattr("cmsis_pack_manager.Cache", lambda *a: cache)
    return cache


def demo(path, version, part="TestM4"):
    with ZipFile(path, "w") as z:
        z.writestr(
            "Test.Demo.pdsc",
            f"""<package><vendor>Test</vendor><name>Demo</name>
        <releases><release version="{version}"/></releases><devices>
        <family Dfamily="Demo" Dvendor="Test:1">
        <processor Dcore="Cortex-M4" Dendian="Little-endian"/>
        <memory id="IRAM1" start="0x20000000" size="0x4000"/>
        <device Dname="{part}"/></family></devices></package>""",
        )
    return path


def test_bundled_search_and_registration(monkeypatch):
    from pyocd.target import TARGET

    (part,) = packs.search("stm32g474retx")
    assert (part.core, part.flash, part.ram) == ("Cortex-M4", 512 << 10, 128 << 10)
    assert any("nRF_DeviceFamilyPack" in a.filename for a in packs.inventory()[1])
    monkeypatch.setitem(TARGET, "stm32g474retx", None)
    packs.prepare_target("STM32G474RETX")
    assert TARGET["stm32g474retx"] is not None
    nordic, = packs.search("nrf52840_xxaa")
    assert (nordic.flash, nordic.ram) == (1024 << 10, 256 << 10)
    assert packs.search("GD32F303CB")[0].core == "Cortex-M4"


def test_offline_roundtrip_switch_and_conflict(tmp_path):
    first = demo(tmp_path / "a.pack", "1.0")
    second = demo(tmp_path / "b.pack", "2.0")
    for item in (first, second):
        packs.import_pack(item)
    all_packs, active, errors = packs.inventory()
    assert not errors
    assert packs.active_parts(active)["testm4"][1].version == "2.0"
    old = next(a for a in all_packs if a.family == "Test.Demo" and a.version == "1.0")
    packs.activate(old)
    assert packs.active_parts(packs.inventory()[1])["testm4"][1].version == "1.0"
    dest = tmp_path / "backup.pack"
    packs.export_pack(old.path, dest)
    assert dest.read_bytes() == first.read_bytes()
    with pytest.raises(ValueError):
        packs.import_pack(demo(tmp_path / "conflict.pack", "1.0", "Other"))
    assert old.path.read_bytes() == first.read_bytes()


def test_reject_invalid_pack(tmp_path):
    path = tmp_path / "invalid.pack"
    path.write_text("invalid")
    with pytest.raises(BadZipFile):
        packs.import_pack(path)
    with pytest.raises(ValueError):
        packs.import_pack(demo(path, "../escape"))
    assert not packs.library().exists()


def test_search_reads_cached_pdsc(isolated, tmp_path):
    isolated._index = {
        "TestM4": {"from_pack": {"vendor": "Test", "pack": "Demo", "version": "1.0"}}
    }
    folder = Path(isolated.data_path)
    folder.mkdir()
    with ZipFile(demo(tmp_path / "a.pack", "1.0")) as z:
        (folder / "Test.Demo.1.0.pdsc").write_bytes(z.read("Test.Demo.pdsc"))
    (part,) = packs.search("TeStM4")
    assert part.core == "Cortex-M4"
    assert part.ram == 16384


def test_reject_wrong_gd32_content(monkeypatch):
    from io import BytesIO

    monkeypatch.setattr(packs.urllib.request, "urlopen", lambda *a, **kw: BytesIO(b"bad"))
    with pytest.raises(ValueError, match="SHA-256"):
        packs.install_preset(next(iter(packs.presets())))
    assert not packs.library().exists()
