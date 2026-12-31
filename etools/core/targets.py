"""Target catalog: curated, built-in, custom, and CMSIS-Pack helpers."""

from __future__ import annotations

from functools import lru_cache

from etools.config import get_config, save_config
from etools.core import device_packs

# Curated shortlist shown first (multi-vendor). UI still lists every built-in target.
CURATED_TARGETS: list[tuple[str, str]] = [
    ("cortex_m", "Generic Cortex-M"),
    # ST
    ("stm32f051", "ST · STM32F051"),
    ("stm32f103rc", "ST · STM32F103RC"),
    ("stm32f429xi", "ST · STM32F429XI"),
    ("stm32f767zi", "ST · STM32F767ZI"),
    ("stm32h743xx", "ST · STM32H743XX"),
    ("stm32l432kc", "ST · STM32L432KC"),
    # Nordic
    ("nrf51", "Nordic · nRF51"),
    ("nrf52832", "Nordic · nRF52832"),
    ("nrf52840", "Nordic · nRF52840"),
    # Raspberry Pi
    ("rp2040", "RPi · RP2040"),
    ("rp2350", "RPi · RP2350"),
    # NXP
    ("lpc1768", "NXP · LPC1768"),
    ("lpc55s69", "NXP · LPC55S69"),
    ("k22f", "NXP · K22F"),
    # GigaDevice / HDSC / Maxim / TI / Cypress
    ("gd32f103", "GD · GD32F103"),
    ("hc32f460", "HDSC · HC32F460"),
    ("hc32l136", "HDSC · HC32L136"),
    ("max32625", "Maxim · MAX32625"),
    ("cc3220sf", "TI · CC3220SF"),
    ("cy8c6xx7", "Cypress · PSoC6 CY8C6xx7"),
]

VENDOR_ORDER = [
    "ST",
    "Nordic",
    "RPi",
    "NXP",
    "GigaDevice",
    "WCH",
    "Artery",
    "MindMotion",
    "HDSC",
    "Air",
    "Maxim",
    "TI",
    "Cypress",
    "Microchip",
    "SiliconLabs",
    "FMD",
    "Custom",
    "Other",
]


def vendor_of(name: str) -> str:
    n = (name or "").lower()
    if n.startswith("stm32"):
        return "ST"
    if n.startswith(("nrf", "nrf91")):
        return "Nordic"
    if n.startswith("rp2") or n.startswith("raspi"):
        return "RPi"
    if n.startswith("hc32"):
        return "HDSC"
    if n.startswith("air"):
        return "Air"
    if n.startswith("lpc") or n.startswith(("k20", "k22", "k32", "mimx", "imx")):
        return "NXP"
    if n.startswith("max326"):
        return "Maxim"
    if n.startswith("sam"):
        return "Microchip"
    if n.startswith("at32"):
        return "Artery"
    if n.startswith("ch32"):
        return "WCH"
    if n.startswith("gd32"):
        return "GigaDevice"
    if n.startswith("mm32"):
        return "MindMotion"
    if n.startswith(("cy8", "cypress")):
        return "Cypress"
    if n.startswith("cc"):
        return "TI"
    if n.startswith("efm"):
        return "SiliconLabs"
    if n.startswith("fm"):
        return "FMD"
    return "Other"


def custom_targets() -> list[dict]:
    raw = get_config().custom_targets or []
    out = []
    for item in raw:
        if isinstance(item, dict) and item.get("name"):
            out.append(
                {
                    "name": str(item["name"]),
                    "label": str(item.get("label") or item["name"]),
                    "vendor": str(item.get("vendor") or "Custom"),
                }
            )
    return out


def add_custom_target(name: str, label: str = "", vendor: str = "Custom") -> bool:
    name = (name or "").strip()
    if not name:
        return False
    cfg = get_config()
    items = [t for t in (cfg.custom_targets or []) if isinstance(t, dict)]
    if any(str(t.get("name", "")).lower() == name.lower() for t in items):
        return False
    items.append(
        {
            "name": name,
            "label": (label or name).strip(),
            "vendor": (vendor or "Custom").strip() or "Custom",
        }
    )
    cfg.custom_targets = items
    save_config()
    invalidate_target_cache()
    return True


def remove_custom_target(name: str) -> bool:
    cfg = get_config()
    items = [t for t in (cfg.custom_targets or []) if isinstance(t, dict)]
    new = [t for t in items if str(t.get("name", "")) != name]
    if len(new) == len(items):
        return False
    cfg.custom_targets = new
    save_config()
    invalidate_target_cache()
    return True


def invalidate_target_cache() -> None:
    list_target_choices.cache_clear()
    group_targets_by_vendor.cache_clear()


def builtin_target_names() -> list[str]:
    try:
        from pyocd.target.builtin import BUILTIN_TARGETS

        return sorted(BUILTIN_TARGETS.keys())
    except Exception:
        return []


def hidden_targets() -> set[str]:
    raw = get_config().hidden_targets or []
    return {str(x) for x in raw if x}


def hide_target(name: str) -> bool:
    """Hide a built-in (or curated) target from the catalog."""
    name = (name or "").strip()
    if not name:
        return False
    cfg = get_config()
    hidden = [str(x) for x in (cfg.hidden_targets or [])]
    if name in hidden:
        return False
    hidden.append(name)
    cfg.hidden_targets = hidden
    save_config()
    invalidate_target_cache()
    return True


def unhide_target(name: str) -> bool:
    cfg = get_config()
    hidden = [str(x) for x in (cfg.hidden_targets or []) if str(x) != name]
    if len(hidden) == len(cfg.hidden_targets or []):
        return False
    cfg.hidden_targets = hidden
    save_config()
    invalidate_target_cache()
    return True


def unhide_all_targets() -> None:
    cfg = get_config()
    cfg.hidden_targets = []
    cfg.hidden_vendors = []
    save_config()
    invalidate_target_cache()


def hidden_vendors() -> set[str]:
    raw = get_config().hidden_vendors or []
    return {str(x) for x in raw if x}


def hide_vendor(vendor: str) -> bool:
    """Hide every target of a vendor from the catalog."""
    vendor = (vendor or "").strip()
    if not vendor or vendor in ("全部", "All", "Generic"):
        return False
    cfg = get_config()
    vendors = [str(x) for x in (cfg.hidden_vendors or [])]
    if vendor in vendors:
        return False
    vendors.append(vendor)
    cfg.hidden_vendors = vendors
    save_config()
    invalidate_target_cache()
    return True


def unhide_vendor(vendor: str) -> bool:
    cfg = get_config()
    vendors = [str(x) for x in (cfg.hidden_vendors or []) if str(x) != vendor]
    if len(vendors) == len(cfg.hidden_vendors or []):
        return False
    cfg.hidden_vendors = vendors
    save_config()
    invalidate_target_cache()
    return True


def vendor_of_label(label: str, name: str) -> str:
    if name == "cortex_m":
        return "Generic"
    if " · " in label:
        return label.split(" · ", 1)[0]
    return vendor_of(name)


@lru_cache(maxsize=1)
def list_target_choices() -> list[tuple[str, str]]:
    """Return (target_override, display) — custom + curated first, then built-ins."""
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    hidden = hidden_targets()
    hid_v = hidden_vendors()

    def add(name: str, label: str) -> None:
        if not name or name in seen or name in hidden:
            return
        if vendor_of_label(label, name) in hid_v:
            return
        seen.add(name)
        out.append((name, label))

    for t in custom_targets():
        add(t["name"], f"{t['vendor']} · {t['label']}")
    for name, label in CURATED_TARGETS:
        add(name, label)
    for name in (*builtin_target_names(), *pack_targets):
        add(name, f"{vendor_of(name)} · {name}")
    return out


@lru_cache(maxsize=1)
def group_targets_by_vendor() -> dict[str, list[tuple[str, str]]]:
    """Group all known targets by vendor for the device manager UI."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for name, label in list_target_choices():
        if name == "cortex_m":
            vendor = "Generic"
        elif label.startswith("Custom ·"):
            vendor = "Custom"
        else:
            vendor = vendor_of(name)
            # prefer label vendor prefix if present
            if " · " in label:
                vendor = label.split(" · ", 1)[0]
        groups.setdefault(vendor, []).append((name, label))
    return groups


# Replaced on the GUI thread only, after the worker has parsed local DFPs.
pack_targets: tuple[str, ...] = ()


def set_pack_targets(names: tuple[str, ...]) -> None:
    global pack_targets
    pack_targets = names
    invalidate_target_cache()


def has_pack_index() -> bool:
    return device_packs.BUNDLED.is_dir() or device_packs.library().is_dir()


def scan_pack_targets() -> tuple[str, ...]:
    return tuple(sorted(device_packs.active_parts(device_packs.inventory()[1])))


def list_installed_packs() -> list[str]:
    return sorted(p.filename[:-5] for p in device_packs.inventory()[0])


def update_pack_index() -> int:
    from cmsis_pack_manager import Cache

    Cache(True, True).cache_descriptors()
    count = len(Cache(True, True).index)
    if not count:
        raise RuntimeError("Empty CMSIS-Pack index")
    return count


def install_pack(pack_id: str) -> tuple[bool, str]:
    """Resolve a part number or unique family prefix in pyOCD's own cache."""
    from cmsis_pack_manager import Cache

    part = pack_id.strip().split("::")[-1].strip().casefold()
    if len(part) < 4:
        return False, "Enter a more specific MCU part number"
    cache = Cache(True, True)
    if part.startswith("gd32"):
        matches = [
            n
            for n, item in device_packs.presets().items()
            if any(k.lower().startswith(part) for k in item["parts"])
        ]
        indexed = [k for k in cache.index if k.casefold().startswith(part)]
        if len(matches) == 1 and (
            not indexed
            or all(
                f"{ref}.pack" == matches[0]
                for ref in cache.packs_for_devices([cache.index[k] for k in indexed])
            )
        ):
            return True, device_packs.install_preset(matches[0])
        if len(matches) > 1:
            return False, "Multiple packs — enter a full part number"
    if not cache.index:
        local = device_packs.active_parts(device_packs.inventory()[1])
        if part in local:
            return True, local[part][1].filename
        update_pack_index()
        cache = Cache(True, True)
    matches = [k for k in cache.index if k.casefold().startswith(part)]
    exact = [k for k in matches if k.casefold() == part]
    packs = cache.packs_for_devices([cache.index[k] for k in exact or matches])
    if not packs:
        return False, f"{pack_id} — no match. Update the CMSIS-Pack index."
    if len(packs) != 1:
        return False, f"{len(packs)} packs — enter a full part number"
    cache.download_pack_list(packs)
    from pyocd.target.pack.pack_target import ManagedPacks

    if packs[0] not in ManagedPacks.get_installed_packs(cache):
        return False, f"{packs[0]} — download failed"
    from pathlib import Path

    path = Path(cache.data_path) / packs[0].get_pack_name()
    if path.is_file():
        archive = device_packs.inspect_pack(path)
        if not any(d.name.casefold().startswith(part) for d in archive.parts):
            return False, f"{pack_id} — no matching device in downloaded Pack"
        device_packs.activate(archive)
    return True, str(packs[0])


# Back-compat alias
KNOWN_TARGETS = CURATED_TARGETS
