"""Address-to-symbol lookup, source lines and typed variable decoding for ELF files.

Built on ``pyelftools``. It is used by the MCP tools to turn a raw PC or LR into
``function+offset (file:line)`` and to read a global variable by name.
"""

from __future__ import annotations

import bisect
import struct
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from etools.core.elf import ElfImage, ElfVariable, load_elf


@dataclass(frozen=True)
class SymbolHit:
    name: str
    address: int
    size: int
    offset: int
    kind: str  # "function" | "object"
    #: True when the symbol has no size and was picked as the nearest one before the address.
    approximate: bool = False


@dataclass(frozen=True)
class LineHit:
    file: str
    line: int


_NEAREST_LIMIT = 0x10000


class ElfSymbolTable:
    """Functions, data objects, variables and (lazily) the line table of one ELF."""

    def __init__(self, path: str | Path) -> None:
        from elftools.elf.elffile import ELFFile
        from elftools.elf.sections import SymbolTableSection

        self.path = Path(path)
        self._image: ElfImage = load_elf(self.path)
        self._lock = threading.Lock()
        self._lines: tuple[list[int], list[tuple[int, str, int]]] | None = None
        funcs: list[tuple[int, int, str, str]] = []
        with self.path.open("rb") as stream:
            elf = ELFFile(stream)
            for section in elf.iter_sections():
                if not isinstance(section, SymbolTableSection):
                    continue
                for symbol in section.iter_symbols():
                    name = symbol.name
                    if isinstance(name, bytes):
                        name = name.decode("utf-8", errors="replace")
                    kind = symbol["st_info"]["type"]
                    if not name or kind not in ("STT_FUNC", "STT_OBJECT"):
                        continue
                    address = int(symbol["st_value"] or 0)
                    if kind == "STT_FUNC":
                        address &= ~1  # Thumb marker bit
                    if address <= 0 or address >= 0x1_0000_0000:
                        continue
                    funcs.append(
                        (
                            address,
                            int(symbol["st_size"] or 0),
                            str(name),
                            "function" if kind == "STT_FUNC" else "object",
                        )
                    )
        funcs.sort()
        self._symbols = funcs
        self._starts = [item[0] for item in funcs]
        self._by_name: dict[str, ElfVariable] = {}
        for variable in self._image.variables:
            self._by_name.setdefault(variable.name, variable)

    # -- properties -----------------------------------------------------

    @property
    def has_dwarf(self) -> bool:
        return self._image.has_dwarf

    @property
    def little_endian(self) -> bool:
        return self._image.little_endian

    @property
    def variables(self) -> tuple[ElfVariable, ...]:
        return self._image.variables

    def variable(self, name: str) -> ElfVariable | None:
        return self._by_name.get(name)

    def variables_named(self, name: str) -> list[ElfVariable]:
        """Every variable called *name* (static variables can repeat across files)."""
        return [v for v in self._image.variables if v.name == name]

    def find_variables(self, text: str, limit: int = 50) -> list[ElfVariable]:
        needle = text.lower()
        found = [v for v in self._image.variables if needle in v.name.lower()]
        return found[:limit]

    # -- address lookup -------------------------------------------------

    def lookup(self, address: int) -> SymbolHit | None:
        """Symbol containing *address*, or the nearest earlier sizeless one."""
        address &= 0xFFFFFFFF
        index = bisect.bisect_right(self._starts, address) - 1
        # Several symbols can share a start (aliases); walk back over the cluster.
        best: SymbolHit | None = None
        while index >= 0:
            start, size, name, kind = self._symbols[index]
            if size and start <= address < start + size:
                return SymbolHit(name, start, size, address - start, kind)
            if not size and best is None and address - start <= _NEAREST_LIMIT:
                best = SymbolHit(name, start, 0, address - start, kind, approximate=True)
            if address - start > _NEAREST_LIMIT:
                break
            index -= 1
        return best

    def line_for(self, address: int) -> LineHit | None:
        """Source file and line of a code address (needs DWARF)."""
        if not self._image.has_dwarf:
            return None
        table = self._line_table()
        starts, rows = table
        if not starts:
            return None
        address &= 0xFFFFFFFE
        index = bisect.bisect_right(starts, address) - 1
        if index < 0:
            return None
        start, file, line = rows[index]
        if line == 0:  # end_sequence marker
            return None
        return LineHit(file, line)

    def _line_table(self) -> tuple[list[int], list[tuple[int, str, int]]]:
        with self._lock:
            if self._lines is not None:
                return self._lines
            self._lines = _build_line_table(self.path)
            return self._lines


def _build_line_table(path: Path) -> tuple[list[int], list[tuple[int, str, int]]]:
    from elftools.elf.elffile import ELFFile

    rows: list[tuple[int, str, int]] = []
    with path.open("rb") as stream:
        elf = ELFFile(stream)
        if not elf.has_dwarf_info():
            return [], []
        dwarf = elf.get_dwarf_info()
        for cu in dwarf.iter_CUs():
            try:
                program = dwarf.line_program_for_CU(cu)
            except Exception:  # noqa: BLE001
                continue
            if program is None:
                continue
            names = _file_names(program)
            for entry in program.get_entries():
                state = entry.state
                if state is None:
                    continue
                if state.end_sequence:
                    rows.append((int(state.address), "", 0))
                    continue
                rows.append((int(state.address), names.get(state.file, "?"), int(state.line)))
    rows.sort(key=lambda item: item[0])
    # Keep the last row for equal addresses; an end marker must not hide a following start.
    cleaned: list[tuple[int, str, int]] = []
    for row in rows:
        if cleaned and cleaned[-1][0] == row[0]:
            if row[2] == 0 and cleaned[-1][2] != 0:
                continue
            cleaned[-1] = row
        else:
            cleaned.append(row)
    return [r[0] for r in cleaned], cleaned


def _file_names(program: Any) -> dict[int, str]:
    header = program.header
    version = int(header["version"])
    directories = header["include_directory"]
    files = header["file_entry"]
    base = 0 if version >= 5 else 1
    out: dict[int, str] = {}
    for position, entry in enumerate(files):
        name = entry.name
        if isinstance(name, bytes):
            name = name.decode("utf-8", errors="replace")
        directory = ""
        dir_index = int(getattr(entry, "dir_index", 0) or 0)
        dir_base = 0 if version >= 5 else 1
        if dir_index - dir_base >= 0 and dir_index - dir_base < len(directories):
            raw_dir = directories[dir_index - dir_base]
            directory = (
                raw_dir.decode("utf-8", errors="replace")
                if isinstance(raw_dir, bytes)
                else str(raw_dir)
            )
        out[position + base] = (
            f"{directory}/{name}" if directory and not str(name).startswith("/") else str(name)
        )
    return out


# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------

_CACHE: dict[str, tuple[tuple[float, int], ElfSymbolTable]] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_LIMIT = 4


def load_symbols(path: str | Path) -> ElfSymbolTable:
    """Parse *path* once; the result is reused until the file changes."""
    real = Path(path).resolve()
    stat = real.stat()
    stamp = (stat.st_mtime, stat.st_size)
    key = str(real)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
    table = ElfSymbolTable(real)
    with _CACHE_LOCK:
        _CACHE[key] = (stamp, table)
        while len(_CACHE) > _CACHE_LIMIT:
            _CACHE.pop(next(iter(_CACHE)))
    return table


# ---------------------------------------------------------------------------
# Typed decoding
# ---------------------------------------------------------------------------

_SIGNED_ENCODINGS = {"5", "6", "DW_ATE_signed", "DW_ATE_signed_char", "signed"}
_CHAR_ENCODINGS = {"6", "8", "DW_ATE_signed_char", "DW_ATE_unsigned_char"}
_BOOL_ENCODINGS = {"2", "DW_ATE_boolean"}
_MAX_DEPTH = 4
_MAX_ELEMENTS = 256


def decode_type(
    raw: bytes, info: dict[str, Any] | None, *, little: bool = True, depth: int = 0
) -> Any:
    """Decode *raw* by its DWARF type description into JSON-friendly values."""
    if info is None:
        return raw.hex(" ").upper()
    kind = info.get("kind", "integer")
    size = int(info.get("size", len(raw)) or len(raw))
    data = raw[:size] if size else raw
    order = "little" if little else "big"
    if kind == "array":
        return _decode_array(data, info, little, depth)
    if kind == "struct":
        return _decode_struct(data, info, little, depth)
    if kind == "pointer":
        return f"0x{int.from_bytes(data, order):0{max(2, len(data) * 2)}X}"
    if kind == "float":
        fmt = (">" if not little else "<") + {2: "e", 4: "f", 8: "d"}.get(len(data), "")
        if len(fmt) == 2:
            try:
                return struct.unpack(fmt, data)[0]
            except struct.error:
                pass
        return data.hex(" ").upper()
    encoding = str(info.get("encoding", "unsigned"))
    if not data:
        return None
    value = int.from_bytes(data, order, signed=_is_signed(encoding))
    if encoding in _BOOL_ENCODINGS:
        return bool(value)
    return value


def _is_signed(encoding: str) -> bool:
    return encoding in _SIGNED_ENCODINGS


def _decode_array(data: bytes, info: dict[str, Any], little: bool, depth: int) -> Any:
    element = info.get("target") or {}
    elem_size = int(element.get("size", 0) or 0)
    count = int(info.get("count", 0) or 0)
    if elem_size <= 0:
        return data.hex(" ").upper()
    if not count:
        count = len(data) // elem_size
    if (
        element.get("kind") == "integer"
        and elem_size == 1
        and str(element.get("encoding")) in _CHAR_ENCODINGS
    ):
        text = data[: count * elem_size].split(b"\0", 1)[0]
        return text.decode("utf-8", errors="replace")
    if depth >= _MAX_DEPTH:
        return data.hex(" ").upper()
    values = [
        decode_type(
            data[i * elem_size : (i + 1) * elem_size], element, little=little, depth=depth + 1
        )
        for i in range(min(count, _MAX_ELEMENTS))
        if (i + 1) * elem_size <= len(data)
    ]
    if count > _MAX_ELEMENTS:
        values.append(f"… {count - _MAX_ELEMENTS} more")
    return values


def _decode_struct(data: bytes, info: dict[str, Any], little: bool, depth: int) -> Any:
    members = info.get("members") or []
    if not members or depth >= _MAX_DEPTH:
        return data.hex(" ").upper()
    out: dict[str, Any] = {}
    for member in members:
        mtype = member.get("type") or {}
        offset = int(member.get("offset", 0))
        size = int(mtype.get("size", 0) or 0)
        if size <= 0 or offset + size > len(data):
            continue
        out[str(member.get("name", "?"))] = decode_type(
            data[offset : offset + size], mtype, little=little, depth=depth + 1
        )
    return out


def scalar_from_name(raw: bytes, type_name: str, *, little: bool = True) -> Any:
    """Decode with an explicit C-like type name, e.g. ``u32``, ``i16``, ``f32``, ``string``."""
    name = type_name.strip().lower()
    order = "little" if little else "big"
    ints = {
        "u8": (1, False), "i8": (1, True), "u16": (2, False), "i16": (2, True),
        "u32": (4, False), "i32": (4, True), "u64": (8, False), "i64": (8, True),
    }  # fmt: skip
    if name in ints:
        width, signed = ints[name]
        if len(raw) < width:
            raise ValueError(f"need {width} bytes for {name}, have {len(raw)}")
        return int.from_bytes(raw[:width], order, signed=signed)
    if name in ("f32", "f64"):
        width = 4 if name == "f32" else 8
        if len(raw) < width:
            raise ValueError(f"need {width} bytes for {name}, have {len(raw)}")
        return struct.unpack(("<" if little else ">") + ("f" if width == 4 else "d"), raw[:width])[
            0
        ]
    if name == "string":
        return raw.split(b"\0", 1)[0].decode("utf-8", errors="replace")
    if name == "bytes":
        return raw.hex(" ").upper()
    raise ValueError(
        f"unknown type '{type_name}' (u8 i8 u16 i16 u32 i32 u64 i64 f32 f64 string bytes)"
    )


TYPE_NAMES = ("u8", "i8", "u16", "i16", "u32", "i32", "u64", "i64", "f32", "f64", "string", "bytes")


def resolve_member_path(variable: ElfVariable, path: str) -> tuple[int, int, dict[str, Any] | None]:
    """Offset, size and DWARF type of ``var.member[3].field`` inside *variable*.

    Pointers are not followed. Raises ``ValueError`` for a path that does not exist.
    """
    import re

    info = variable.type_info
    offset = 0
    size = variable.size
    tokens = re.findall(r"\.([A-Za-z_]\w*)|\[(\d+)\]", path or "")
    consumed = "".join((f".{m}" if m else f"[{i}]") for m, i in tokens)
    if (path or "").replace(" ", "") != consumed:
        raise ValueError(f"cannot parse member path '{path}' (use .name and [index])")
    for member, index in tokens:
        if info is None:
            raise ValueError("this variable has no type information (build with -g)")
        if member:
            if info.get("kind") != "struct":
                raise ValueError(f"'.{member}' used on a non-struct ({info.get('name')})")
            found = next((m for m in info.get("members", []) if m.get("name") == member), None)
            if found is None:
                names = ", ".join(str(m.get("name")) for m in info.get("members", [])[:30])
                raise ValueError(f"no member '{member}'. Members: {names}")
            offset += int(found.get("offset", 0))
            info = found.get("type")
        else:
            if info.get("kind") != "array":
                raise ValueError(f"'[{index}]' used on a non-array ({info.get('name')})")
            element = info.get("target") or {}
            width = int(element.get("size", 0) or 0)
            count = int(info.get("count", 0) or 0)
            if width <= 0 or (count and int(index) >= count):
                raise ValueError(f"index {index} is outside the array (length {count})")
            offset += int(index) * width
            info = element
        size = int((info or {}).get("size", 0) or 0)
    return offset, size, info
