"""Offline DFP library and read-only lookup of pyOCD's managed index."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from packaging.version import Version

from etools.config import get_config_dir

BUNDLED = Path(__file__).resolve().parents[1] / "packs"
MAX_PACK = 256 << 20


@dataclass(frozen=True)
class Part:
    name: str
    core: str
    flash: int
    ram: int
    pack: str


@dataclass(frozen=True)
class Archive:
    path: Path
    family: str
    version: str
    parts: tuple[Part, ...]

    @property
    def filename(self):
        return f"{self.family}.{self.version}.pack"


def library():
    return get_config_dir() / "packs"


def _size(value):
    try:
        return int(str(value), 0)
    except ValueError:
        return 0


def _memory(memories, part=""):
    flash = ram = 0
    seen = set()
    for name, attrs in memories:
        name = name.upper()
        # Nordic DFP maps QSPI as IROM2 and nRF52 RAM twice via the code bus.
        if part.lower().startswith("nrf") and (
            name == "IROM2" or (name == "IRAM2" and _size(attrs.get("start")) == 0x00800000)
        ):
            continue
        if attrs.get("alias") or (
            attrs.get("default") in (False, "0", "false")
            and not name.startswith(("SRAM", "IRAM", "CCMRAM"))
        ):
            continue
        size = _size(attrs.get("size"))
        key = (_size(attrs.get("start")), size)
        if key in seen:
            continue
        seen.add(key)
        if "RAM" in name or "w" in attrs.get("access", ""):
            ram += size
        elif "ROM" in name or "FLASH" in name or "x" in attrs.get("access", ""):
            flash += size
    return flash, ram


def _spec(device, pack):
    # pyOCD merges inherited family, subfamily and variant elements here.
    info = device._info
    cores = dict.fromkeys(p.get("Dcore") for p in info.processors if p.get("Dcore"))
    flash, ram = _memory(
        ((m.get("name") or m.get("id", ""), m) for m in info.memories), device.part_number
    )
    return Part(device.part_number, " + ".join(cores), flash, ram, pack)


def inspect_pack(path: Path) -> Archive:
    stat = path.stat()
    return _inspect(path, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=48)
def _inspect(path, mtime, size):
    from pyocd.target.pack.cmsis_pack import CmsisPack

    if size > MAX_PACK:
        raise ValueError("Pack > 256 MiB")
    with ZipFile(path) as z:
        files = z.infolist()
        pdsc = [f for f in files if f.filename.lower().endswith(".pdsc")]
        if (
            len(pdsc) != 1
            or pdsc[0].file_size > 16 << 20
            or sum(f.file_size for f in files) > 1 << 30
        ):
            raise ValueError("Invalid or oversized CMSIS-Pack")
        xml = z.read(pdsc[0])
        if b"<!DOCTYPE" in xml.upper():
            raise ValueError("Unsupported PDSC")
        root = ElementTree.fromstring(xml)
        release = root.find("releases/release")
        fields = [
            root.findtext("vendor"),
            root.findtext("name"),
            release.get("version") if release is not None else "",
        ]
        if not all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,100}", x or "") for x in fields):
            raise ValueError("Missing or invalid vendor, name or version")
        vendor, name, version = fields
        family = f"{vendor}.{name}"
        parts = tuple(_spec(d, f"{family}.{version}") for d in CmsisPack(z).devices)
        if not parts:
            raise ValueError("No MCU targets")
        return Archive(path, family, version, parts)


def _atomic(path, write):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        write(tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def activate(pack: Archive):
    marker = library() / (pack.family + ".active")
    _atomic(marker, lambda tmp: tmp.write_text(pack.filename, encoding="utf-8"))


def import_pack(path: Path):
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder) / "import.pack"
        if path.stat().st_size > MAX_PACK:
            raise ValueError("Pack > 256 MiB")
        shutil.copyfile(path, tmp)
        pack = inspect_pack(tmp)
        with ZipFile(tmp) as archive:
            if archive.testzip():
                raise ValueError("Pack CRC error")
        dest = library() / pack.filename
        existing = next((a for a in inventory()[0] if a.filename == pack.filename), None)
        if existing:
            if digest(tmp) != digest(existing.path):
                raise ValueError("Different content for the same Pack version")
        else:
            _atomic(dest, lambda p: shutil.copyfile(tmp, p))
        activate(pack)
        return pack.filename


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def export_pack(source: Path, dest: Path):
    if source.resolve() == dest.resolve():
        return
    if dest.resolve().is_relative_to(library().resolve()):
        raise ValueError("Choose a destination outside the Pack library")
    _atomic(dest, lambda tmp: shutil.copyfile(source, tmp))


def inventory():
    from cmsis_pack_manager import Cache

    # Retain older versions even if the online index moved to a new release.
    managed = Path(Cache(True, True).data_path)
    archives = {}
    errors = []
    for folder, pattern in [(BUNDLED, "*.pack"), (managed, "*/*/*.pack"), (library(), "*.pack")]:
        for path in sorted(folder.glob(pattern)):
            try:
                pack = inspect_pack(path)
                archives[pack.filename] = pack
            except Exception as exc:
                errors.append(f"{path.name}: {exc}")
    active = {}
    for pack in archives.values():
        marker = library() / (pack.family + ".active")
        chosen = marker.read_text(encoding="utf-8") if marker.is_file() else ""
        if chosen in archives and archives[chosen].family == pack.family:
            active[pack.family] = archives[chosen]
        else:
            current = active.get(pack.family)
            if not current or _order(pack.version) > _order(current.version):
                active[pack.family] = pack
    return list(archives.values()), list(active.values()), errors


def _order(value):
    try:
        return Version(value)
    except ValueError:
        return Version("0")


def active_parts(active):
    from pyocd.target import normalise_target_type_name

    return {normalise_target_type_name(d.name): (d, pack) for pack in active for d in pack.parts}


def prepare_target(target):
    """Register just the requested part. pyOCD otherwise caches all versions globally."""
    from pyocd.target import TARGET, normalise_target_type_name
    from pyocd.target.builtin import BUILTIN_TARGETS
    from pyocd.target.pack.cmsis_pack import CmsisPack
    from pyocd.target.pack.pack_target import PackTargets

    key = normalise_target_type_name(target)
    if key in BUILTIN_TARGETS:
        return
    archives, active, _ = inventory()
    match = active_parts(active).get(key)
    if not match and key in active_parts(archives):
        raise ValueError(f"{target} is not provided by the active Pack version")
    if match:
        part, pack = match
        device = next(d for d in CmsisPack(pack.path).devices if d.part_number == part.name)
        TARGET.pop(key, None)
        PackTargets.populate_device(device)
        if key not in TARGET:
            raise ValueError(f"Cannot load {part.name} from {pack.filename}")


@lru_cache(maxsize=1)
def presets():
    return json.loads((BUNDLED / "gd32.json").read_text(encoding="utf-8"))


def install_preset(name):
    item = presets()[name]
    url = "https://gd32mcu.com/data/documents/pack/" + name
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder) / name
        with urllib.request.urlopen(url, timeout=30) as response, tmp.open("wb") as out:
            for chunk in iter(lambda: response.read(65536), b""):
                if out.tell() + len(chunk) > MAX_PACK:
                    raise ValueError("Pack > 256 MiB")
                out.write(chunk)
        if digest(tmp) != item["sha256"]:
            raise ValueError("GD32 Pack SHA-256 mismatch")
        return import_pack(tmp)


def search(query):
    from cmsis_pack_manager import Cache
    from pyocd.target.pack.cmsis_pack import CmsisPackDescription

    query = query.strip().casefold()
    if len(query) < 2:
        raise ValueError("Enter at least 2 characters")
    cache = Cache(True, True)
    results = {}
    descriptions = {}
    keys = sorted(
        (k for k in cache.index if query in k.casefold()),
        key=lambda k: (not k.casefold().startswith(query), len(k), k),
    )
    for name in keys[:300]:
        dev = cache.index[name]
        (ref,) = cache.packs_for_devices([dev])
        pack = str(ref)
        if pack not in descriptions:
            try:
                with cache.pdsc_from_cache(dev) as f:
                    devices = CmsisPackDescription(None, f).devices
                    descriptions[pack] = {d.part_number: _spec(d, pack) for d in devices}
            except Exception:
                descriptions[pack] = {}
        fallback = Part(name, "", *_memory(dev.get("memories", {}).items(), name), pack)
        results[name.lower()] = descriptions[pack].get(name, fallback)
    for filename, info in presets().items():
        for name, spec in info["parts"].items():
            if query in name.lower():
                results.setdefault(name.lower(), Part(name, *spec, filename[:-5]))
    for pack in inventory()[1]:
        for part in pack.parts:
            if query in part.name.lower():
                results.setdefault(part.name.lower(), part)
    return list(results.values())[:300]


def latest_engine():
    with urllib.request.urlopen("https://pypi.org/pypi/pyocd/json", timeout=12) as r:
        return str(Version(json.loads(r.read(4 << 20))["info"]["version"]))


def has_index():
    from cmsis_pack_manager import Cache

    return bool(Cache(True, True).index)
