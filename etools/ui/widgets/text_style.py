"""Per-view text appearance for receive / log panes.

``TextStyler(view)`` adds a right-click menu to a ``QPlainTextEdit`` with font, size, text
color, background color, a few color schemes, "reset to default" and "apply to all". The
choice is applied through the widget's own style sheet (so it wins over the theme), and is
saved under the view's *scope* so it survives a restart. Views that share a scope always look
the same; a different scope (one per tool page) keeps its own look.
"""

from __future__ import annotations

import weakref
from dataclasses import dataclass, replace
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QColorDialog, QFontDialog, QMenu, QPlainTextEdit, QWidget
from shiboken6 import isValid

from etools.i18n import tr
from etools.ui.styles import CONSOLES

#: Key under which a scope stores its style (``config.extra["ui"][scope]``).
STYLE_KEY = "text_style"
MIN_SIZE, MAX_SIZE = 6, 72
#: Point sizes offered in the quick size menu; 0 means "theme default".
SIZE_CHOICES = (8, 9, 10, 11, 12, 13, 14, 16, 18, 20, 24)

#: (id, foreground, background) for the color scheme menu; the label is ``text.scheme.<id>``.
SCHEMES: tuple[tuple[str, str, str], ...] = (
    ("midnight", CONSOLES["dark"].ink, CONSOLES["dark"].base),
    ("mist", CONSOLES["light"].ink, CONSOLES["light"].base),
    ("terminal", "#33FF66", "#0C0C0C"),
    ("dark", "#D4D4D4", "#1E1E1E"),
    ("paper", "#1A1A1A", "#FFFFFF"),
    ("eyecare", "#1F3D24", "#CCE8CF"),
    ("amber", "#FFB000", "#1A1100"),
)

# Characters that could break out of a QSS string (the value may come from a hand-edited config).
_UNSAFE_FAMILY = set("\"'{};\\\n\r")


def _clean_family(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(ch for ch in value if ch not in _UNSAFE_FAMILY).strip()[:80]


def _clean_size(value: Any) -> int:
    try:
        size = int(value)
    except (TypeError, ValueError):
        return 0
    return max(MIN_SIZE, min(MAX_SIZE, size)) if size > 0 else 0


def _clean_color(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    color = QColor(value.strip())
    return color.name().upper() if color.isValid() else ""


def readable_on(background: str) -> str:
    """Black or near-white text, whichever reads better on *background*."""
    return "#111111" if QColor(background).lightnessF() > 0.55 else "#EEEEEE"


def _exec_menu(menu: QMenu, global_pos) -> None:
    """Show *menu* modally (a seam so tests can capture it instead of blocking)."""
    menu.exec(global_pos)


def _pick_font(initial: QFont, parent: QWidget, title: str) -> tuple[bool, QFont]:
    """Modal font dialog (a seam for tests)."""
    return QFontDialog.getFont(initial, parent, title)


def _pick_color(initial: QColor, parent: QWidget, title: str) -> QColor:
    """Modal color dialog (a seam for tests); an invalid color means cancelled."""
    return QColorDialog.getColor(initial, parent, title)


@dataclass(frozen=True)
class TextStyle:
    """Overrides on top of the theme. An empty / zero field means "keep the theme's value"."""

    family: str = ""
    size: int = 0
    fg: str = ""
    bg: str = ""

    @property
    def is_default(self) -> bool:
        return not (self.family or self.size or self.fg or self.bg)

    @classmethod
    def from_dict(cls, raw: Any) -> TextStyle:
        """Tolerant loader: anything malformed in a saved config falls back to the default."""
        if not isinstance(raw, dict):
            return cls()
        return cls(
            family=_clean_family(raw.get("family")),
            size=_clean_size(raw.get("size")),
            fg=_clean_color(raw.get("fg")),
            bg=_clean_color(raw.get("bg")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {"family": self.family, "size": self.size, "fg": self.fg, "bg": self.bg}

    def declarations(self) -> str:
        """QSS declarations for the fields that are set."""
        parts: list[str] = []
        if self.family:
            parts.append(f'font-family: "{self.family}";')
        if self.size:
            parts.append(f"font-size: {self.size}pt;")
        # A custom background without a text color must not leave unreadable theme text.
        fg = self.fg or (readable_on(self.bg) if self.bg else "")
        if fg:
            parts.append(f"color: {fg};")
        if self.bg:
            parts.append(f"background: {self.bg};")
        return " ".join(parts)


class TextStyler(QObject):
    """Right-click style menu, live styling and persistence for one text view."""

    changed = Signal()
    _live: list[weakref.ReferenceType[TextStyler]] = []

    def __init__(self, view: QPlainTextEdit, *, base_sheet: str = "") -> None:
        super().__init__(view)
        self._view = view
        self._style = TextStyle()
        self._base_sheet = base_sheet
        self._scope = ""
        TextStyler._live.append(weakref.ref(self))
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        view.customContextMenuRequested.connect(self._popup)

    # -- state ------------------------------------------------------------------------

    @property
    def style(self) -> TextStyle:
        return self._style

    @classmethod
    def live(cls) -> list[TextStyler]:
        alive: list[weakref.ReferenceType[TextStyler]] = []
        out: list[TextStyler] = []
        for ref in cls._live:
            item = ref()
            if item is not None and isValid(item) and isValid(item._view):
                alive.append(ref)
                out.append(item)
        cls._live = alive
        return out

    def bind(self, scope: str) -> None:
        """Restore the style saved under *scope* and save every later change there."""
        from etools.ui.persist import load_value

        self._scope = scope
        self._style = TextStyle.from_dict(load_value(scope, STYLE_KEY))
        self._apply()

    def set_base_sheet(self, sheet: str) -> None:
        """Style sheet the owner wants under the user's choice (e.g. an eye-care theme)."""
        self._base_sheet = sheet
        self._apply()

    def set_style(self, style: TextStyle, *, persist: bool = True) -> None:
        self._style = style
        self._apply()
        if persist and self._scope:
            from etools.ui.persist import store_value

            store_value(self._scope, STYLE_KEY, style.to_dict())
        if self._scope:
            for other in self.live():
                if other is not self and other._scope == self._scope:
                    other._style = style
                    other._apply()

    def reset(self) -> None:
        self.set_style(TextStyle())

    def apply_to_all(self) -> None:
        """Give every open text view this look (each keeps saving it under its own scope)."""
        for other in self.live():
            if other is not self:
                other.set_style(self._style)

    def _apply(self) -> None:
        view = self._view
        rules = self._style.declarations()
        sheet = self._base_sheet
        if rules:
            name = view.objectName()
            selector = f"QPlainTextEdit#{name}" if name else "QPlainTextEdit"
            sheet = f"{sheet}\n{selector} {{ {rules} }}" if sheet else f"{selector} {{ {rules} }}"
        # Only the style sheet is touched: it resolves on top of the theme when the widget is
        # polished, and clearing it hands the font back to the theme untouched. An explicit
        # setFont() here would pin a stale pre-polish font and break "reset to default".
        view.setStyleSheet(sheet)
        self.changed.emit()

    # -- edits ------------------------------------------------------------------------

    def set_size(self, size: int) -> None:
        self.set_style(replace(self._style, size=_clean_size(size)))

    def set_scheme(self, fg: str, bg: str) -> None:
        self.set_style(replace(self._style, fg=_clean_color(fg), bg=_clean_color(bg)))

    def choose_font(self) -> None:
        current = QFont(self._view.font())
        ok, font = _pick_font(current, self._view, tr("text.font_title"))
        if not ok:
            return
        size = font.pointSize() if font.pointSize() > 0 else self._style.size
        self.set_style(
            replace(self._style, family=_clean_family(font.family()), size=_clean_size(size))
        )

    def choose_color(self, *, background: bool) -> None:
        palette = self._view.palette()
        theme = palette.color(QPalette.ColorRole.Base if background else QPalette.ColorRole.Text)
        chosen = self._style.bg if background else self._style.fg
        title = tr("text.bg_title" if background else "text.fg_title")
        color = _pick_color(QColor(chosen) if chosen else theme, self._view, title)
        if not color.isValid():
            return
        name = color.name().upper()
        self.set_style(replace(self._style, **({"bg": name} if background else {"fg": name})))

    # -- menu -------------------------------------------------------------------------

    def build_menu(self) -> QMenu:
        """The full right-click menu: copy, select all and the style submenu."""
        menu = QMenu(self._view)
        copy = menu.addAction(tr("text.copy"))
        copy.setEnabled(self._view.textCursor().hasSelection())
        copy.triggered.connect(self._view.copy)
        menu.addAction(tr("text.select_all")).triggered.connect(self._view.selectAll)
        menu.addSeparator()
        self.populate(menu.addMenu(tr("text.style")))
        return menu

    def _popup(self, pos) -> None:
        _exec_menu(self.build_menu(), self._view.viewport().mapToGlobal(pos))

    def populate(self, menu: QMenu) -> None:
        """Fill *menu* with the style actions (also usable from a toolbar button)."""
        menu.addAction(tr("text.font")).triggered.connect(lambda _=False: self.choose_font())

        sizes = menu.addMenu(tr("text.size"))
        for size in (0, *SIZE_CHOICES):
            label = tr("text.size_default") if size == 0 else f"{size} pt"
            action = sizes.addAction(label)
            action.setCheckable(True)
            action.setChecked(self._style.size == size)
            action.triggered.connect(lambda _=False, s=size: self.set_size(s))

        menu.addAction(tr("text.fg")).triggered.connect(
            lambda _=False: self.choose_color(background=False)
        )
        menu.addAction(tr("text.bg")).triggered.connect(
            lambda _=False: self.choose_color(background=True)
        )

        schemes = menu.addMenu(tr("text.scheme"))
        for scheme_id, fg, bg in SCHEMES:
            action = schemes.addAction(tr(f"text.scheme.{scheme_id}"))
            action.setCheckable(True)
            action.setChecked(self._style.fg == fg and self._style.bg == bg)
            action.triggered.connect(lambda _=False, f=fg, b=bg: self.set_scheme(f, b))

        menu.addSeparator()
        reset = menu.addAction(tr("text.reset"))
        reset.setEnabled(not self._style.is_default)
        reset.triggered.connect(lambda _=False: self.reset())
        every = menu.addAction(tr("text.apply_all"))
        every.setEnabled(len(self.live()) > 1)
        every.triggered.connect(lambda _=False: self.apply_to_all())
