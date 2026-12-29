"""Where an MCP agent may read and write files.

An agent must never be able to read an arbitrary file on the machine (SSH keys,
config with secrets) or overwrite one. Inputs are limited to a few directories
and to file types the tools understand; outputs go to one dedicated folder.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from etools.core.mcp_server import ToolError

#: File types each tool kind accepts. Anything else is refused even inside a root.
KIND_EXTENSIONS: dict[str, frozenset[str]] = {
    "proto": frozenset({".proto"}),
    "capture": frozenset({".etlog"}),
    "firmware": frozenset({".hex", ".bin", ".elf", ".axf", ".out", ".srec", ".s19", ".s37"}),
    "elf": frozenset({".elf", ".axf", ".out"}),
    "dbc": frozenset({".dbc"}),
    "eds": frozenset({".eds", ".dcf"}),
    "svd": frozenset({".svd", ".xml"}),
    "script": frozenset({".lua"}),
    "transfer": frozenset({".bin", ".hex", ".txt", ".csv", ".json", ".log", ".dat", ".img"}),
}

#: Extensions an agent may create.
OUTPUT_EXTENSIONS = frozenset({".bin", ".hex", ".txt", ".csv", ".json", ".log", ".dat", ".etlog"})

MAX_INPUT_BYTES = 128 * 1024 * 1024
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class PathPolicy:
    """Resolves agent-supplied paths against the allowed roots."""

    def __init__(
        self,
        out_dir: Path,
        extra_dirs: Callable[[], Iterable[str]] | None = None,
        sibling_of: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self.out_dir = Path(out_dir)
        self._extra_dirs = extra_dirs or (lambda: ())
        self._sibling_of = sibling_of or (lambda: ())

    # -- roots ----------------------------------------------------------

    def roots(self) -> list[Path]:
        """Directories whose whole tree is readable."""
        roots = [self.out_dir]
        for raw in self._extra_dirs():
            text = str(raw).strip()
            if text:
                roots.append(Path(text).expanduser())
        return [_real(p) for p in roots]

    def sibling_dirs(self) -> list[Path]:
        """Directories of files the user picked in the UI (e.g. the firmware).

        Only files directly inside them are readable, not their subfolders.
        """
        out: list[Path] = []
        for raw in self._sibling_of():
            text = str(raw).strip()
            if text:
                out.append(_real(Path(text).expanduser().parent))
        return out

    def describe(self) -> dict[str, list[str]]:
        return {
            "output_dir": [str(self.out_dir)],
            "readable_trees": [str(p) for p in self.roots()],
            "readable_folders": [str(p) for p in self.sibling_dirs()],
        }

    # -- inputs ---------------------------------------------------------

    def resolve_input(self, path: str, kind: str) -> Path:
        """Return a safe, existing file for *path* or raise :class:`ToolError`."""
        text = str(path or "").strip()
        if not text:
            raise ToolError("a file path is required")
        allowed = KIND_EXTENSIONS.get(kind)
        if allowed is None:
            raise ToolError(f"internal error: unknown file kind {kind}")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = self.out_dir / candidate
        real = _real(candidate)
        if real.suffix.lower() not in allowed:
            raise ToolError(
                f"'{real.name}' is not a {kind} file ({', '.join(sorted(allowed))} accepted)"
            )
        if not self._inside(real):
            raise ToolError(
                f"'{real}' is outside the folders ETools lets agents read. Copy the file into "
                f"{self.out_dir} or ask the user to add its folder on the MCP page."
            )
        if not real.is_file():
            raise ToolError(f"file not found: {real}")
        if kind != "capture" and real.stat().st_size > MAX_INPUT_BYTES:
            raise ToolError(f"file is larger than {MAX_INPUT_BYTES // (1024 * 1024)} MiB")
        return real

    def _inside(self, real: Path) -> bool:
        for root in self.roots():
            if _is_within(real, root):
                return True
        return real.parent in self.sibling_dirs()

    # -- outputs --------------------------------------------------------

    def output_path(self, name: str, default_suffix: str = ".bin") -> Path:
        """A fresh file inside the output folder; an existing name gets a time suffix."""
        raw = Path(str(name or "").replace("\\", "/")).name
        if not raw:
            raise ToolError("a file name is required")
        cleaned = _SAFE_NAME.sub("_", raw).strip("._")
        if not cleaned:
            raise ToolError(f"'{name}' is not a usable file name")
        stem, dot, ext = cleaned.rpartition(".")
        suffix = f".{ext.lower()}" if dot else ""
        if not dot:
            stem, suffix = cleaned, default_suffix
        if suffix not in OUTPUT_EXTENSIONS:
            raise ToolError(f"output files may only be {', '.join(sorted(OUTPUT_EXTENSIONS))}")
        self.out_dir.mkdir(parents=True, exist_ok=True)
        target = self.out_dir / f"{stem}{suffix}"
        if target.exists():
            target = self.out_dir / f"{stem}-{time.strftime('%H%M%S')}{suffix}"
            counter = 1
            while target.exists():
                target = self.out_dir / f"{stem}-{time.strftime('%H%M%S')}-{counter}{suffix}"
                counter += 1
        return target


def _real(path: Path) -> Path:
    try:
        return Path(os.path.realpath(path))
    except OSError:
        return path.absolute()


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
