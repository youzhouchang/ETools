"""Which target memory an agent may write through the debug probe.

Writing is limited to RAM and ordinary peripheral registers. Flash, option
bytes, system memory and the core's own debug/system area are refused, and so
are the flash controller register blocks (writing them can unlock, erase or
reprogram the flash behind the user's back). Chips whose flash controller
location is not known only accept RAM writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: Cortex-M peripheral window (device peripherals live here).
PERIPHERAL_START = 0x4000_0000
PERIPHERAL_END = 0x6000_0000

_STM32_FLASH_CONTROLLERS = (
    (0x4002_2000, 0x4002_2400),  # F0 F1 F3 G0 G4 L0 L4 L5 U5 WB WL C0 H5
    (0x4002_3C00, 0x4002_4000),  # F2 F4 F7 L1
    (0x5200_2000, 0x5200_2400),  # H7
    (0x5800_4000, 0x5800_4400),  # H7 (D3 domain alias)
)
_NRF_FLASH_CONTROLLERS = (
    (0x4001_E000, 0x4001_F000),  # nRF51 / nRF52 NVMC
    (0x4003_9000, 0x4003_A000),  # nRF53 / nRF91 NVMC (non-secure)
    (0x5003_9000, 0x5003_A000),  # nRF53 / nRF91 NVMC (secure)
)

_FAMILIES: dict[str, tuple[tuple[int, int], ...]] = {
    "stm32": _STM32_FLASH_CONTROLLERS,
    "gd32": _STM32_FLASH_CONTROLLERS,
    "at32": _STM32_FLASH_CONTROLLERS,
    "nrf": _NRF_FLASH_CONTROLLERS,
}


@dataclass(frozen=True)
class Region:
    start: int
    end: int
    is_ram: bool = False
    is_flash: bool = False
    name: str = ""


def regions_of(target: Any) -> list[Region]:
    """Memory map of a pyOCD target as plain regions."""
    out: list[Region] = []
    try:
        items = list(getattr(target, "memory_map", None) or [])
    except TypeError:
        return out
    for item in items:
        try:
            start = int(item.start)
            end = start + int(item.length)
        except Exception:  # noqa: BLE001
            continue
        out.append(
            Region(
                start,
                end,
                bool(getattr(item, "is_ram", False)),
                bool(getattr(item, "is_flash", False)),
                str(getattr(item, "name", "") or ""),
            )
        )
    return out


def family_of(target_name: str) -> str:
    name = (target_name or "").strip().lower()
    for prefix in _FAMILIES:
        if name.startswith(prefix):
            return prefix
    return ""


def check_write(regions: list[Region], target_name: str, address: int, size: int) -> str:
    """Return ``""`` when the write is allowed, otherwise the reason it is not."""
    if size <= 0:
        return "nothing to write"
    end = address + size
    if address < 0 or end > 0x1_0000_0000:
        return "the range leaves the 32-bit address space"
    for region in regions:
        if region.start < end and address < region.end and region.is_flash:
            return (
                f"0x{address:08X}+{size} touches flash ({region.name or 'flash'}). Agents cannot "
                "write flash through memory writes; use the confirmed flash tools."
            )
    for region in regions:
        if region.is_ram and region.start <= address and end <= region.end:
            return ""
    if address >= PERIPHERAL_START and end <= PERIPHERAL_END:
        controllers = _FAMILIES.get(family_of(target_name))
        if controllers is None:
            return (
                f"peripheral writes need a known chip family; '{target_name or 'unknown'}' is "
                "not one of them, so only RAM can be written"
            )
        for lo, hi in controllers:
            if lo < end and address < hi:
                return (
                    f"0x{address:08X}+{size} overlaps the flash controller (0x{lo:08X}-"
                    f"0x{hi:08X}); writing it could unlock, erase or reprogram flash"
                )
        return ""
    if address >= 0xE000_0000:
        return "the core's system / debug area (0xE0000000+) is not writable by agents"
    return "address is not RAM and not a peripheral register"


def region_for(regions: list[Region], address: int, size: int, *, flash: bool) -> Region | None:
    """The flash (or RAM) region containing the whole range."""
    end = address + size
    for region in regions:
        kind = region.is_flash if flash else region.is_ram
        if kind and region.start <= address and end <= region.end:
            return region
    return None
