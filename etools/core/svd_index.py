"""Peripheral and register lookup on top of a CMSIS-SVD device description."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any


class SvdError(Exception):
    """Unknown peripheral / register, or no SVD available."""


@dataclass(frozen=True)
class RegisterRef:
    peripheral: str
    name: str
    address: int
    size_bits: int
    access: str
    description: str
    fields: tuple[Any, ...]

    @property
    def full_name(self) -> str:
        return f"{self.peripheral}.{self.name}"


def _reserved(item: Any) -> bool:
    """pyOCD exposes ``is_reserved`` as a method on some model classes and a flag on others."""
    flag = getattr(item, "is_reserved", False)
    return bool(flag() if callable(flag) else flag)


def load_svd_file(path: str | Path) -> Any:
    """Parse an SVD file into a pyOCD ``SVDDevice``."""
    from pyocd.debug.svd.parser import SVDParser

    return SVDParser.for_xml_file(str(path)).get_device()


class SvdIndex:
    """Case-insensitive access to the peripherals of one SVD device."""

    def __init__(self, device: Any) -> None:
        self.device = device
        self._peripherals: dict[str, Any] = {}
        for peripheral in getattr(device, "peripherals", None) or []:
            self._peripherals[str(peripheral.name).upper()] = peripheral

    @property
    def device_name(self) -> str:
        return str(getattr(self.device, "name", "") or "")

    def peripheral_names(self) -> list[str]:
        return sorted(p.name for p in self._peripherals.values())

    def peripheral(self, name: str) -> Any:
        found = self._peripherals.get(name.strip().upper())
        if found is None:
            raise SvdError(f"unknown peripheral '{name}'. Known: {self._hint()}")
        return found

    def _hint(self) -> str:
        names = self.peripheral_names()
        shown = ", ".join(names[:30])
        return shown + (f", … ({len(names)} total)" if len(names) > 30 else "")

    def registers(self, peripheral: str) -> list[RegisterRef]:
        item = self.peripheral(peripheral)
        base = int(item.base_address)
        out: list[RegisterRef] = []
        for register in item.registers or []:
            if _reserved(register):
                continue
            out.append(
                RegisterRef(
                    peripheral=str(item.name),
                    name=str(register.name),
                    address=base + int(register.address_offset),
                    size_bits=int(getattr(register, "size", 32) or 32),
                    access=str(getattr(register, "access", "") or ""),
                    description=str(getattr(register, "description", "") or "").strip(),
                    fields=tuple(getattr(register, "fields", None) or ()),
                )
            )
        return out

    def register(self, peripheral: str, name: str) -> RegisterRef:
        wanted = name.strip().upper()
        regs = self.registers(peripheral)
        for ref in regs:
            if ref.name.upper() == wanted:
                return ref
        raise SvdError(
            f"unknown register '{name}' in {peripheral}. Known: "
            + ", ".join(r.name for r in regs[:40])
        )

    def find_address(self, address: int) -> RegisterRef | None:
        """The register at *address*, if any peripheral defines one there."""
        for peripheral in self._peripherals.values():
            base = int(peripheral.base_address)
            if not base <= address < base + 0x1000:
                continue
            for ref in self.registers(str(peripheral.name)):
                width = max(1, ref.size_bits // 8)
                if ref.address <= address < ref.address + width:
                    return ref
        return None


def decode_fields(ref: RegisterRef, value: int) -> list[dict[str, Any]]:
    """Bit fields of *value* with their enumerated meaning when the SVD gives one."""
    out: list[dict[str, Any]] = []
    for field in sorted(ref.fields, key=lambda f: -int(f.bit_offset)):
        if _reserved(field):
            continue
        offset = int(field.bit_offset)
        width = int(field.bit_width)
        raw = (value >> offset) & ((1 << width) - 1)
        row: dict[str, Any] = {
            "name": str(field.name),
            "bits": f"[{offset + width - 1}:{offset}]" if width > 1 else f"[{offset}]",
            "value": raw,
        }
        for enum in getattr(field, "enumerated_values", None) or []:
            if getattr(enum, "value", None) == raw:
                row["meaning"] = str(enum.name)
                break
        out.append(row)
    return out


def find_field(ref: RegisterRef, name: str) -> Any:
    wanted = name.strip().upper()
    for field in ref.fields:
        if str(field.name).upper() == wanted:
            return field
    raise SvdError(
        f"unknown field '{name}' in {ref.full_name}. Known: "
        + ", ".join(str(f.name) for f in ref.fields[:40])
    )


def apply_fields(ref: RegisterRef, current: int, values: dict[str, int]) -> int:
    """Return *current* with the named bit fields replaced."""
    result = current
    for name, new in values.items():
        field = find_field(ref, name)
        offset = int(field.bit_offset)
        width = int(field.bit_width)
        mask = (1 << width) - 1
        if not 0 <= int(new) <= mask:
            raise SvdError(f"{ref.full_name}.{field.name} is {width} bits; {new} does not fit")
        result = (result & ~(mask << offset)) | (int(new) << offset)
    return result
