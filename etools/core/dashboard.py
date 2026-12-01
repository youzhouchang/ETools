"""Dashboard project: widget specs bound to a frame index or a JSON key."""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass

WIDGET_TYPES = ("value", "gauge", "bar", "lamp", "plot", "multiplot", "attitude3d")
ATTITUDE_MODES = ("euler", "quat")
ATTITUDE_SHAPES = ("aircraft", "quad", "cube", "horizon")
# Look of a widget kind. The first entry is the default.
STYLES: dict[str, tuple[str, ...]] = {
    "gauge": ("arc", "half", "ring"),
    "bar": ("horizontal", "vertical"),
}
HISTORY_MIN = 10
HISTORY_MAX = 2000
MAX_DECIMALS = 8
LEVELS = ("ok", "warn", "crit")
_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
# A fine grid: 12 columns, each row 24 px. Version 1 projects used 4 columns
# and 200 px rows; those coordinates are scaled on load.
GRID_COLUMNS = 12
MAX_ROW_SPAN = 32
CELL_HEIGHT = 24
LEGACY_COL_SCALE = 3
LEGACY_ROW_SCALE = 8


@dataclass
class DashWidget:
    type: str = "value"
    title: str = ""
    unit: str = ""
    minimum: float = 0.0
    maximum: float = 100.0
    bind: str = "1"
    # Only used by "attitude3d": whether `bind` holds roll,pitch,yaw degrees
    # or a w,x,y,z quaternion, and which model draws that orientation.
    mode: str = "euler"
    shape: str = "aircraft"
    # Negative row/col means "not placed yet". The canvas snaps to GRID_COLUMNS.
    row: int = -1
    col: int = -1
    row_span: int = 1
    col_span: int = 1
    # Appearance and behaviour. Every field is optional: an old project file without
    # them loads with these defaults and looks like it always did, only newer.
    #: Digits after the point; -1 picks a compact format automatically.
    decimals: int = -1
    #: Shown value = raw * scale + offset (unit conversion, ADC counts to volts, ...).
    scale: float = 1.0
    offset: float = 0.0
    #: "#RRGGBB" accent; empty uses the theme accent.
    color: str = ""
    #: Gauge: arc / half / ring. Bar: horizontal / vertical. Empty is the default look.
    style: str = ""
    #: Alert limits. A value at or beyond a limit turns the card amber (warn) or red (crit).
    warn_low: float | None = None
    warn_high: float | None = None
    crit_low: float | None = None
    crit_high: float | None = None
    #: Value card: draw the recent history behind the number.
    sparkline: bool = True
    history: int = 120
    #: Lamp captions; empty uses the translated "ON" / "OFF".
    on_text: str = ""
    off_text: str = ""
    #: Gauge: draw the scale ticks.
    ticks: bool = True

    def binds(self) -> list[str]:
        return [part.strip() for part in self.bind.split(",") if part.strip()]


def lookup(frame: dict[str, float], bind: str) -> float | None:
    """Digit binds are 1-based positions. Anything else is a JSON key."""
    text = str(bind or "").strip()
    if not text or not frame:
        return None
    if text.isdigit():
        index = int(text) - 1
        values = list(frame.values())
        if 0 <= index < len(values):
            value = float(values[index])
            return value if math.isfinite(value) else None
        return None
    if text in frame:
        value = float(frame[text])
        return value if math.isfinite(value) else None
    return None


def normalize_color(text: object) -> str:
    """Return ``#rrggbb`` for a valid hex colour, otherwise an empty string."""
    raw = str(text or "").strip()
    if not _COLOR_RE.match(raw):
        return ""
    if len(raw) == 4:
        raw = "#" + "".join(ch * 2 for ch in raw[1:])
    return raw.lower()


def effective_style(spec: DashWidget) -> str:
    """The style actually drawn: the chosen one when valid for the kind, else the default."""
    options = STYLES.get(spec.type)
    if not options:
        return ""
    return spec.style if spec.style in options else options[0]


def transform(spec: DashWidget, raw: float) -> float | None:
    """Apply the widget's scale and offset; None when the result is not a finite number."""
    value = raw * spec.scale + spec.offset
    return value if math.isfinite(value) else None


def assess(spec: DashWidget, value: float) -> tuple[str, str]:
    """``(level, direction)``: level is ok / warn / crit, direction is high / low / "".

    The direction lets the card show an arrow, so the alert is not only a colour.
    """
    if not math.isfinite(value):
        return "ok", ""
    if spec.crit_high is not None and value >= spec.crit_high:
        return "crit", "high"
    if spec.crit_low is not None and value <= spec.crit_low:
        return "crit", "low"
    if spec.warn_high is not None and value >= spec.warn_high:
        return "warn", "high"
    if spec.warn_low is not None and value <= spec.warn_low:
        return "warn", "low"
    return "ok", ""


def format_value(spec: DashWidget, value: float) -> str:
    if not math.isfinite(value):
        return "—"
    if spec.decimals >= 0:
        return f"{value:.{min(spec.decimals, MAX_DECIMALS)}f}"
    return f"{value:.4g}"


def zones(spec: DashWidget) -> list[tuple[float, float, str]]:
    """Alert bands as ``(start, end, level)`` fractions of the min..max range, in order."""
    span = spec.maximum - spec.minimum
    if span == 0 or not math.isfinite(span):
        return []

    def frac(limit: float) -> float:
        return max(0.0, min(1.0, (limit - spec.minimum) / span))

    out: list[tuple[float, float, str]] = []
    if spec.crit_low is not None:
        out.append((0.0, frac(spec.crit_low), "crit"))
    if spec.warn_low is not None:
        start = frac(spec.crit_low) if spec.crit_low is not None else 0.0
        out.append((start, frac(spec.warn_low), "warn"))
    if spec.warn_high is not None:
        end = frac(spec.crit_high) if spec.crit_high is not None else 1.0
        out.append((frac(spec.warn_high), end, "warn"))
    if spec.crit_high is not None:
        out.append((frac(spec.crit_high), 1.0, "crit"))
    return [(a, b, level) for a, b, level in out if b - a > 1e-9]


def project_to_json(widgets: list[DashWidget]) -> str:
    payload = {"version": 3, "widgets": [asdict(item) for item in widgets]}
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def project_from_json(text: str) -> list[DashWidget]:
    raw = json.loads(text or "{}")
    items = raw.get("widgets", []) if isinstance(raw, dict) else []
    legacy = not isinstance(raw, dict) or _as_int(raw.get("version"), 1) < 2
    widgets: list[DashWidget] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "value")
        if kind not in WIDGET_TYPES:
            kind = "value"
        minimum_raw = item.get("minimum", 0)
        maximum_raw = item.get("maximum", 100)
        minimum = float(0 if minimum_raw is None else minimum_raw)
        maximum = float(100 if maximum_raw is None else maximum_raw)
        if not math.isfinite(minimum) or not math.isfinite(maximum):
            raise ValueError("widget range must be finite")
        mode = str(item.get("mode") or "euler")
        if mode not in ATTITUDE_MODES:
            mode = "euler"
        shape = str(item.get("shape") or "aircraft")
        if shape not in ATTITUDE_SHAPES:
            shape = "aircraft"
        row = _as_int(item.get("row"), -1) if "row" in item else -1
        col = _as_int(item.get("col"), -1) if "col" in item else -1
        row_span = max(1, _as_int(item.get("row_span"), 1))
        col_span = max(1, _as_int(item.get("col_span"), 1))
        if legacy:
            if row >= 0:
                row *= LEGACY_ROW_SCALE
            if col >= 0:
                col *= LEGACY_COL_SCALE
            row_span *= LEGACY_ROW_SCALE
            col_span *= LEGACY_COL_SCALE
        row_span = max(1, min(MAX_ROW_SPAN, row_span))
        col_span = max(1, min(GRID_COLUMNS, col_span))
        if col >= 0 and col + col_span > GRID_COLUMNS:
            col = max(0, GRID_COLUMNS - col_span)
        style = str(item.get("style") or "")
        if style not in STYLES.get(kind, ()):
            style = ""
        scale = _as_float(item.get("scale"), 1.0)
        widgets.append(
            DashWidget(
                type=kind,
                title=str(item.get("title") or ""),
                unit=str(item.get("unit") or ""),
                minimum=minimum,
                maximum=maximum,
                bind=str(item.get("bind") or "1"),
                mode=mode,
                shape=shape,
                row=row,
                col=col,
                row_span=row_span,
                col_span=col_span,
                decimals=max(-1, min(MAX_DECIMALS, _as_int(item.get("decimals"), -1))),
                scale=scale,
                offset=_as_float(item.get("offset"), 0.0),
                color=normalize_color(item.get("color")),
                style=style,
                warn_low=_as_opt_float(item.get("warn_low")),
                warn_high=_as_opt_float(item.get("warn_high")),
                crit_low=_as_opt_float(item.get("crit_low")),
                crit_high=_as_opt_float(item.get("crit_high")),
                sparkline=bool(item.get("sparkline", True)),
                history=max(HISTORY_MIN, min(HISTORY_MAX, _as_int(item.get("history"), 120))),
                on_text=str(item.get("on_text") or "")[:24],
                off_text=str(item.get("off_text") or "")[:24],
                ticks=bool(item.get("ticks", True)),
            )
        )
    return widgets


def _as_int(raw: object, default: int) -> int:
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _as_float(raw: object, default: float) -> float:
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) else default


def _as_opt_float(raw: object) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def new_widget(kind: str, shape: str = "aircraft") -> DashWidget:
    """A palette item. One old cell is 3 columns by 8 rows; plots use two of those."""
    if kind not in WIDGET_TYPES:
        kind = "value"
    if shape not in ATTITUDE_SHAPES:
        shape = "aircraft"
    bind = "1"
    row_span, col_span = LEGACY_ROW_SCALE, LEGACY_COL_SCALE
    if kind == "multiplot":
        bind = "1,2"
        row_span, col_span = LEGACY_ROW_SCALE * 2, LEGACY_COL_SCALE * 2
    elif kind == "plot":
        row_span, col_span = LEGACY_ROW_SCALE * 2, LEGACY_COL_SCALE * 2
    elif kind == "gauge":
        row_span, col_span = LEGACY_ROW_SCALE + LEGACY_ROW_SCALE // 2, LEGACY_COL_SCALE + 1
    elif kind == "attitude3d":
        bind = "roll,pitch,yaw"
        row_span, col_span = LEGACY_ROW_SCALE * 2, LEGACY_COL_SCALE * 2
    else:
        shape = "aircraft"
    return DashWidget(
        type=kind,
        bind=bind,
        shape=shape,
        row_span=row_span,
        col_span=col_span,
    )


def _clamp_span(item: DashWidget) -> None:
    item.row_span = max(1, min(MAX_ROW_SPAN, int(item.row_span or 1)))
    item.col_span = max(1, min(GRID_COLUMNS, int(item.col_span or 1)))


def _cells(item: DashWidget) -> set[tuple[int, int]]:
    if item.row < 0 or item.col < 0:
        return set()
    return {
        (row, col)
        for row in range(item.row, item.row + item.row_span)
        for col in range(item.col, item.col + item.col_span)
    }


def occupied_cells(
    widgets: list[DashWidget],
    *,
    skip: DashWidget | None = None,
) -> set[tuple[int, int]]:
    taken: set[tuple[int, int]] = set()
    for item in widgets:
        if item is skip:
            continue
        taken.update(_cells(item))
    return taken


def fits(
    widgets: list[DashWidget],
    spec: DashWidget,
    row: int,
    col: int,
    row_span: int,
    col_span: int,
) -> bool:
    """True when the rectangle is inside the grid and does not cover another widget."""
    if row < 0 or col < 0 or row_span < 1 or col_span < 1:
        return False
    if col + col_span > GRID_COLUMNS or row_span > MAX_ROW_SPAN:
        return False
    taken = occupied_cells(widgets, skip=spec)
    for r in range(row, row + row_span):
        for c in range(col, col + col_span):
            if (r, c) in taken:
                return False
    return True


def ensure_layout(widgets: list[DashWidget]) -> None:
    """Give every widget a free cell. Widgets that already have a free cell stay put."""
    for item in widgets:
        _clamp_span(item)
    claimed: set[tuple[int, int]] = set()
    for item in widgets:
        cells = _cells(item)
        if cells and cells.isdisjoint(claimed):
            claimed.update(cells)
            continue
        if cells:
            item.row = -1
            item.col = -1
    for item in widgets:
        if item.row >= 0 and item.col >= 0:
            item.row = max(0, item.row)
            item.col = max(0, min(GRID_COLUMNS - 1, item.col))
            if item.col + item.col_span > GRID_COLUMNS:
                item.col_span = GRID_COLUMNS - item.col
            continue
        placed = False
        for row in range(48):
            for col in range(GRID_COLUMNS):
                if fits(widgets, item, row, col, item.row_span, item.col_span):
                    item.row = row
                    item.col = col
                    placed = True
                    break
            if placed:
                break
        if not placed:
            item.row = 0
            item.col = 0
            item.row_span = 1
            item.col_span = 1


def try_move(widgets: list[DashWidget], spec: DashWidget, row: int, col: int) -> bool:
    if not fits(widgets, spec, row, col, spec.row_span, spec.col_span):
        return False
    spec.row = row
    spec.col = col
    return True


def try_resize(widgets: list[DashWidget], spec: DashWidget, row_span: int, col_span: int) -> bool:
    row_span = max(1, min(MAX_ROW_SPAN, int(row_span)))
    col_span = max(1, min(GRID_COLUMNS - max(0, spec.col), int(col_span)))
    if not fits(widgets, spec, spec.row, spec.col, row_span, col_span):
        return False
    spec.row_span = row_span
    spec.col_span = col_span
    return True
