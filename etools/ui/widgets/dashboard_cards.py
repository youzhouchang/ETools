"""Dashboard cards: value, gauge, bar, lamp, plot, multi-plot, and 3D attitude."""

from __future__ import annotations

import copy
import math
import time
from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from etools.core.attitude import attitude_quat, quat_to_euler
from etools.core.dashboard import (
    DashWidget,
    assess,
    effective_style,
    format_value,
    lookup,
    transform,
    zones,
)
from etools.i18n import tr
from etools.ui.styles import get_theme
from etools.ui.widgets.attitude_view import build_attitude_view
from etools.ui.widgets.variable_monitor import _Waveform

# Drawn in paintEvent. A stylesheet border-radius masks the native dashboard
# window and leaves the straight edges missing, with a second fringe on the left.
_METER_TYPES = {"value", "gauge", "bar", "lamp"}
_CARD_RADIUS = 12.0
# Direction glyphs for the alert badge (above the high limit / below the low limit).
_ARROWS = {"high": "\u25b2", "low": "\u25bc"}


class DashGrip(QWidget):
    """Bottom-right resize handle. Kept in the card layout so a native 3D view cannot cover it.

    It is drawn as a small corner of dots with no box around it, muted until the pointer
    is over it.
    """

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("dashGrip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFixedSize(22, 18)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.setToolTip(tr("dash.resize_hint"))
        self._hover = False

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        theme = get_theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.accent if self._hover else theme.text_dim))
        radius = 1.4
        step = 4.5
        right = self.width() - 5.0
        bottom = self.height() - 5.0
        # A triangle of dots: 3 on the bottom row, 2 above it, 1 at the top.
        for row in range(3):
            for col in range(3 - row):
                painter.drawEllipse(
                    QPointF(right - col * step, bottom - row * step), radius, radius
                )


def _fitted_font(base: QFont, text: str, max_w: float, max_h: float, *, bold: bool = True) -> QFont:
    """Largest pixel size of *base* whose *text* fits both limits (never below 9 px)."""
    font = QFont(base)
    font.setBold(bold)
    px = max(9, int(max_h))
    while px > 9:
        font.setPixelSize(px)
        if QFontMetricsF(font).horizontalAdvance(text) <= max_w:
            break
        px -= 1
    font.setPixelSize(px)
    return font


def _qcolor(text: str, alpha: int = 255) -> QColor:
    color = QColor(text)
    color.setAlpha(alpha)
    return color


class _Badge(QWidget):
    """Small status pill in the card header. Arrow plus text, so colour is never the only cue."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._level = "ok"
        self._text = ""
        # Let a press on the pill fall through to the caption, so the card can be dragged by it.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFixedHeight(18)
        self.hide()

    def set_state(self, level: str, direction: str) -> None:
        self._level = level
        if level == "ok":
            self._text = ""
            self.hide()
            return
        arrow = _ARROWS.get(direction, "")
        self._text = f"{arrow} {tr('dash.level.' + level)}".strip()
        font = QFont(self.font())
        font.setPixelSize(10)
        font.setBold(True)
        self.setFixedWidth(int(QFontMetricsF(font).horizontalAdvance(self._text)) + 16)
        self.show()
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        if not self._text:
            return
        theme = get_theme()
        base = QColor(theme.danger if self._level == "crit" else theme.warning)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = QColor(base)
        fill.setAlpha(46)
        painter.setPen(QPen(_qcolor(base.name(), 150), 1))
        painter.setBrush(fill)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(rect, rect.height() / 2, rect.height() / 2)
        font = QFont(self.font())
        font.setPixelSize(10)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(base)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)


class _Meter(QWidget):
    """Value, gauge, bar and lamp. Everything is drawn here from the widget spec."""

    def __init__(self, kind: str, spec: DashWidget | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.channel = 0
        self.kind = kind
        self.spec = spec or DashWidget(type=kind)
        self._value = 0.0
        self._shown = 0.0
        self._min = float(self.spec.minimum)
        self._max = float(self.spec.maximum)
        if self._max == self._min:
            self._max = self._min + 1.0
        self._has_value = False
        self._level = "ok"
        self._history: deque[float] = deque(maxlen=max(2, int(self.spec.history)))
        # Gauge and bar glide to a new reading instead of jumping.
        self._ease = QTimer(self)
        self._ease.setInterval(16)
        self._ease.timeout.connect(self._step)
        self.setMinimumHeight({"gauge": 96, "bar": 56}.get(kind, 64))

    # -- data ---------------------------------------------------------

    def set_range(self, minimum: float, maximum: float) -> None:
        self._min = float(minimum)
        self._max = float(maximum) if maximum != minimum else float(minimum) + 1.0
        self.update()

    def set_value(self, value: float, level: str = "ok") -> None:
        first = not self._has_value
        self._value = float(value)
        self._level = level
        self._has_value = True
        if self.kind == "value":
            self._history.append(self._value)
        if first or self.kind in {"value", "lamp"} or not self.isVisible():
            self._shown = self._value
            self._ease.stop()
        elif not self._ease.isActive():
            self._ease.start()
        self.update()

    def _step(self) -> None:
        gap = self._value - self._shown
        if abs(gap) <= (self._max - self._min) * 1e-3:
            self._shown = self._value
            self._ease.stop()
        else:
            self._shown += gap * 0.35
        self.update()

    # -- colours ------------------------------------------------------

    def _accent(self) -> QColor:
        return channel_color(self.channel, self.spec.color)

    def _level_color(self, level: str | None = None) -> QColor:
        theme = get_theme()
        level = self._level if level is None else level
        if level == "crit":
            return QColor(theme.danger)
        if level == "warn":
            return QColor(theme.warning)
        return self._accent()

    def _frac(self, value: float) -> float:
        return gauge_frac(value, self._min, self._max)

    def _zone_spec(self) -> DashWidget:
        """The spec with the live range, so alert bands follow set_range()."""
        spec = copy.copy(self.spec)
        spec.minimum, spec.maximum = self._min, self._max
        return spec

    # -- painting -----------------------------------------------------

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = QRectF(self.rect()).adjusted(4, 2, -4, -2)
        if rect.width() < 24 or rect.height() < 16:
            return
        if self.kind == "gauge":
            self._paint_gauge(painter, rect)
        elif self.kind == "bar":
            self._paint_bar(painter, rect)
        elif self.kind == "lamp":
            self._paint_lamp(painter, rect)
        else:
            self._paint_value(painter, rect)

    def _text(self) -> str:
        return format_value(self.spec, self._value) if self._has_value else "—"

    def _draw_number(
        self,
        painter: QPainter,
        rect: QRectF,
        align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
    ) -> None:
        """Big number with a smaller unit beside it, as large as the rectangle allows."""
        theme = get_theme()
        text = self._text()
        unit = self.spec.unit if self._has_value else ""
        gap = 6.0
        px = min(60, max(9, int(rect.height() * 0.82)))
        while True:
            number_font = QFont(self.font())
            number_font.setBold(True)
            number_font.setPixelSize(px)
            unit_font = QFont(self.font())
            unit_font.setPixelSize(max(9, int(px * 0.42)))
            number_w = QFontMetricsF(number_font).horizontalAdvance(text)
            unit_w = QFontMetricsF(unit_font).horizontalAdvance(unit) if unit else 0.0
            total = number_w + (gap + unit_w if unit else 0.0)
            if total <= rect.width() or px <= 9:
                break
            px = max(9, min(px - 1, int(px * rect.width() / total)))
        if align == Qt.AlignmentFlag.AlignHCenter:
            x = rect.left() + (rect.width() - total) / 2
        else:
            x = rect.left()
        metrics = QFontMetricsF(number_font)
        baseline = rect.center().y() + (metrics.ascent() - metrics.descent()) / 2
        if not self._has_value:
            color = QColor(theme.text_muted)
        elif self._level != "ok":
            color = self._level_color()
        else:
            color = QColor(theme.text)
        painter.setFont(number_font)
        painter.setPen(color)
        painter.drawText(QPointF(x, baseline), text)
        if unit:
            painter.setFont(unit_font)
            painter.setPen(QColor(theme.text_dim))
            painter.drawText(QPointF(x + number_w + gap, baseline), unit)

    def _paint_value(self, painter: QPainter, rect: QRectF) -> None:
        show_spark = bool(self.spec.sparkline) and len(self._history) >= 2
        spark_h = rect.height() * 0.36 if show_spark else 0.0
        top = QRectF(rect.left() + 2, rect.top(), rect.width() - 4, rect.height() - spark_h)
        self._draw_number(painter, top)
        if show_spark:
            self._draw_sparkline(
                painter,
                QRectF(rect.left() + 2, rect.bottom() - spark_h + 4, rect.width() - 4, spark_h - 4),
            )

    def _draw_sparkline(self, painter: QPainter, rect: QRectF) -> None:
        values = list(self._history)
        low, high = min(values), max(values)
        if high - low < 1e-12:
            low, high = low - 1.0, high + 1.0
        pad = (high - low) * 0.08
        low, high = low - pad, high + pad
        step = rect.width() / (len(values) - 1)
        points = [
            QPointF(
                rect.left() + index * step,
                rect.bottom() - (value - low) / (high - low) * rect.height(),
            )
            for index, value in enumerate(values)
        ]
        color = self._level_color()
        line = QPainterPath(points[0])
        for point in points[1:]:
            line.lineTo(point)
        area = QPainterPath(line)
        area.lineTo(QPointF(points[-1].x(), rect.bottom()))
        area.lineTo(QPointF(points[0].x(), rect.bottom()))
        area.closeSubpath()
        fade = QLinearGradient(0, rect.top(), 0, rect.bottom())
        fade.setColorAt(0.0, _qcolor(color.name(), 90))
        fade.setColorAt(1.0, _qcolor(color.name(), 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fade)
        painter.drawPath(area)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(
            QPen(
                color,
                1.6,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
                Qt.PenJoinStyle.RoundJoin,
            )
        )
        painter.drawPath(line)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(points[-1], 2.6, 2.6)

    def _paint_lamp(self, painter: QPainter, rect: QRectF) -> None:
        theme = get_theme()
        lit = self._has_value and lamp_lit(self._value)
        label = (
            (self.spec.on_text or tr("dash.lamp.on"))
            if lit
            else (self.spec.off_text or tr("dash.lamp.off"))
        )
        if not self._has_value:
            label = "—"
        label_h = min(22.0, rect.height() * 0.28)
        area = QRectF(rect.left(), rect.top(), rect.width(), rect.height() - label_h - 2)
        radius = max(8.0, min(area.width(), area.height()) / 2 - 6)
        center = area.center()
        on_color = QColor(self.spec.color or theme.success)
        if lit:
            glow = QRadialGradient(center, radius * 1.9)
            glow.setColorAt(0.0, _qcolor(on_color.name(), 150))
            glow.setColorAt(0.55, _qcolor(on_color.name(), 50))
            glow.setColorAt(1.0, _qcolor(on_color.name(), 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(center, radius * 1.9, radius * 1.9)
            body = QRadialGradient(center - QPointF(radius * 0.3, radius * 0.35), radius * 1.3)
            body.setColorAt(0.0, on_color.lighter(150))
            body.setColorAt(1.0, on_color)
            painter.setBrush(body)
            painter.drawEllipse(center, radius, radius)
            text_color = on_color
        else:
            painter.setBrush(_qcolor(theme.text_muted, 38))
            painter.setPen(QPen(QColor(theme.text_muted), 2))
            painter.drawEllipse(center, radius, radius)
            text_color = QColor(theme.text_dim)
        font = _fitted_font(self.font(), label, rect.width(), label_h * 0.8)
        painter.setFont(font)
        painter.setPen(text_color)
        painter.drawText(
            QRectF(rect.left(), rect.bottom() - label_h, rect.width(), label_h),
            Qt.AlignmentFlag.AlignCenter,
            label,
        )

    def _paint_bar(self, painter: QPainter, rect: QRectF) -> None:
        if effective_style(self.spec) == "vertical":
            self._paint_bar_vertical(painter, rect)
        else:
            self._paint_bar_horizontal(painter, rect)

    def _draw_track(self, painter: QPainter, track: QRectF, frac: float, vertical: bool) -> None:
        theme = get_theme()
        radius = (track.width() if vertical else track.height()) / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.border))
        painter.drawRoundedRect(track, radius, radius)
        for start, end, level in zones(self._zone_spec()):
            tint = QColor(theme.danger if level == "crit" else theme.warning)
            tint.setAlpha(120)
            painter.setBrush(tint)
            if vertical:
                band = QRectF(
                    track.left(),
                    track.bottom() - end * track.height(),
                    track.width(),
                    (end - start) * track.height(),
                )
            else:
                band = QRectF(
                    track.left() + start * track.width(),
                    track.top(),
                    (end - start) * track.width(),
                    track.height(),
                )
            painter.save()
            clip = QPainterPath()
            clip.addRoundedRect(track, radius, radius)
            painter.setClipPath(clip)
            painter.drawRect(band)
            painter.restore()
        if not self._has_value or frac <= 0.0:
            return
        painter.setBrush(self._level_color())
        if vertical:
            height = max(track.width(), track.height() * frac)
            fill = QRectF(track.left(), track.bottom() - height, track.width(), height)
        else:
            width = max(track.height(), track.width() * frac)
            fill = QRectF(track.left(), track.top(), width, track.height())
        painter.drawRoundedRect(fill, radius, radius)

    def _draw_scale_labels(self, painter: QPainter, rect: QRectF, align: Qt.AlignmentFlag) -> None:
        painter.setFont(self._small_font())
        painter.setPen(QColor(get_theme().text_muted))
        painter.drawText(rect, align, f"{self._min:g}")

    def _small_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(12)
        return font

    def _paint_bar_horizontal(self, painter: QPainter, rect: QRectF) -> None:
        thickness = 12.0
        labels_h = 14.0 if rect.height() > 70 else 0.0
        track = QRectF(
            rect.left() + 2,
            rect.bottom() - labels_h - thickness - 2,
            rect.width() - 4,
            thickness,
        )
        top = QRectF(
            rect.left() + 2, rect.top(), rect.width() - 4, max(16.0, track.top() - rect.top() - 4)
        )
        self._draw_number(painter, top)
        self._draw_track(painter, track, self._frac(self._shown), vertical=False)
        if labels_h:
            label_box = QRectF(track.left(), track.bottom() + 2, track.width(), labels_h)
            self._draw_scale_labels(
                painter, label_box, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            painter.drawText(
                label_box,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                f"{self._max:g}",
            )

    def _paint_bar_vertical(self, painter: QPainter, rect: QRectF) -> None:
        width = 14.0
        track = QRectF(rect.left() + 8, rect.top() + 4, width, rect.height() - 8)
        self._draw_track(painter, track, self._frac(self._shown), vertical=True)
        painter.setFont(self._small_font())
        painter.setPen(QColor(get_theme().text_muted))
        side = track.right() + 6
        painter.drawText(
            QRectF(side, track.top(), 48, 12),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            f"{self._max:g}",
        )
        painter.drawText(
            QRectF(side, track.bottom() - 12, 48, 12),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
            f"{self._min:g}",
        )
        number = QRectF(side + 36, rect.top(), max(20.0, rect.right() - side - 36), rect.height())
        self._draw_number(painter, number, Qt.AlignmentFlag.AlignLeft)

    def _paint_gauge(self, painter: QPainter, rect: QRectF) -> None:
        theme = get_theme()
        style = effective_style(self.spec)
        frac = self._frac(self._shown)
        labels_h = 0.0 if style == "ring" else 14.0
        if style == "half":
            size = min(rect.width(), (rect.height() - labels_h) * 2)
            start_deg, sweep_deg = 180.0, -180.0
        elif style == "ring":
            size = min(rect.width(), rect.height())
            start_deg, sweep_deg = 90.0, -360.0
        else:
            size = min(rect.width(), rect.height() - labels_h * 0.6)
            start_deg, sweep_deg = 225.0, -270.0
        size = max(40.0, size)
        track_w = max(6.0, size * 0.055)
        outer = size / 2
        radius = outer - track_w / 2 - 9
        cx = rect.center().x()
        if style == "half":
            # The arc is the upper half only; centre arc plus labels in the rectangle.
            spare = rect.height() - labels_h - outer
            cy = rect.top() + max(0.0, spare / 2) + outer
        else:
            cy = rect.center().y() + (0 if style == "ring" else size * 0.035)
        box = QRectF(cx - radius, cy - radius, radius * 2, radius * 2)
        # Alert bands on a thin outer ring.
        zone_box = box.adjusted(
            -(track_w / 2 + 6), -(track_w / 2 + 6), track_w / 2 + 6, track_w / 2 + 6
        )
        for begin, end, level in zones(self._zone_spec()):
            tint = QColor(theme.danger if level == "crit" else theme.warning)
            painter.setPen(QPen(tint, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            painter.drawArc(
                zone_box,
                int((start_deg + sweep_deg * begin) * 16),
                int(sweep_deg * (end - begin) * 16),
            )
        painter.setPen(
            QPen(QColor(theme.border), track_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        )
        painter.drawArc(box, int(start_deg * 16), int(sweep_deg * 16))
        level_color = self._level_color()
        if self._has_value and frac > 0.004:
            painter.setPen(
                QPen(level_color, track_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            )
            painter.drawArc(box, int(start_deg * 16), int(sweep_deg * frac * 16))
        if self.spec.ticks and style != "ring" and radius >= 40:
            self._draw_ticks(painter, cx, cy, radius - track_w / 2 - 4, start_deg, sweep_deg)
        if self._has_value:
            angle = math.radians(start_deg + sweep_deg * frac)
            knob = QPointF(cx + radius * math.cos(angle), cy - radius * math.sin(angle))
            painter.setPen(QPen(level_color, 2))
            painter.setBrush(QColor(theme.bg_input))
            painter.drawEllipse(knob, track_w * 0.42, track_w * 0.42)
        # Centre readout.
        inner = radius - track_w / 2 - (12 if self.spec.ticks and style != "ring" else 6)
        if style == "half":
            readout = QRectF(cx - inner * 0.9, cy - inner * 0.72, inner * 1.8, inner * 0.62)
        else:
            readout = QRectF(cx - inner * 0.85, cy - inner * 0.42, inner * 1.7, inner * 0.62)
        if readout.width() > 20 and readout.height() > 10:
            self._draw_number(painter, readout, Qt.AlignmentFlag.AlignHCenter)
        if style != "ring":
            self._draw_gauge_labels(painter, cx, cy, radius, start_deg, sweep_deg)

    def _draw_ticks(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        radius: float,
        start_deg: float,
        sweep_deg: float,
    ) -> None:
        theme = get_theme()
        for index in range(21):
            major = index % 5 == 0
            angle = math.radians(start_deg + sweep_deg * index / 20)
            length = 6 if major else 3
            inner = radius - length
            painter.setPen(
                QPen(
                    QColor(theme.text_dim if major else theme.text_muted),
                    1.4 if major else 1.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawLine(
                QPointF(cx + radius * math.cos(angle), cy - radius * math.sin(angle)),
                QPointF(cx + inner * math.cos(angle), cy - inner * math.sin(angle)),
            )

    def _draw_gauge_labels(
        self,
        painter: QPainter,
        cx: float,
        cy: float,
        radius: float,
        start_deg: float,
        sweep_deg: float,
    ) -> None:
        painter.setFont(self._small_font())
        painter.setPen(QColor(get_theme().text_dim))
        for frac, text in ((0.0, f"{self._min:g}"), (1.0, f"{self._max:g}")):
            angle = math.radians(start_deg + sweep_deg * frac)
            x = cx + radius * math.cos(angle)
            y = cy - radius * math.sin(angle)
            painter.drawText(
                QRectF(x - 28, y + 6, 56, 14),
                Qt.AlignmentFlag.AlignCenter,
                text,
            )


def channel_color(index, custom):
    theme = get_theme()
    colors = (
        (theme.accent, theme.success, "#C2A2FF", "#58D7E7", "#FFA785")
        if theme.name == "dark"
        else (theme.accent, "#087D66", "#8052C2", "#087A97", "#AC501B")
    )
    return QColor(custom or colors[index % len(colors)])


class DashCard(QWidget):
    STALE = 3.0

    def __init__(self, spec: DashWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.spec = spec
        self.channel = 0
        self.samples = deque(maxlen=300)
        self.last_sample = None
        self._level = "ok"
        self.setObjectName("dashCard")
        lay = QVBoxLayout(self)
        # Inset past the rounded stroke so nothing paints a second edge on top of it.
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(2)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.tag = QLabel()
        self.tag.setObjectName("dashTag")
        head.addWidget(self.tag)
        self.caption = QLabel(self._caption())
        self.caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.caption.setTextFormat(Qt.PlainText)
        self.caption.setToolTip(self._caption() + "\n" + spec.bind)

        self.caption.setObjectName("dashCaption")
        self.caption.setMinimumHeight(24)
        head.addWidget(self.caption, 1)
        self.badge = _Badge(self)
        head.addWidget(self.badge)
        lay.addLayout(head)
        self._meter: _Meter | None = None
        self._value = QLabel("—", self)
        self._plot: _Waveform | None = None
        self._attitude = None
        if spec.type in _METER_TYPES:
            self._meter = _Meter(spec.type, spec)
            self._meter.set_range(spec.minimum, spec.maximum)
            lay.addWidget(self._meter, 1)
            # The meter draws its own reading; the label stays as the text twin of it.
            self._value.hide()
        elif spec.type in {"plot", "multiplot"}:
            self._plot = _Waveform(title=spec.title or spec.bind, empty="—", min_height=120)
            lay.addWidget(self._plot, 1)
        elif spec.type == "attitude3d":
            self._attitude = build_attitude_view(shape=spec.shape)
            lay.addWidget(self._attitude, 1)
        if spec.type not in _METER_TYPES:
            self._value.setObjectName("dashFoot")
            lay.addWidget(self._value)
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        self.binding = QLabel()
        self.binding.setObjectName("dashFoot")
        self.binding.setTextFormat(Qt.PlainText)
        self.binding.setToolTip(spec.bind)
        self.binding.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        foot.addWidget(self.binding, 1)
        self.fresh = QLabel()
        self.fresh.setObjectName("dashFoot")
        foot.addWidget(self.fresh)

        self.grip = DashGrip(self)
        foot.addWidget(self.grip)
        lay.addLayout(foot)
        self.setAccessibleName(self._caption())
        self.setToolTip(spec.bind)
        self.setFocusPolicy(Qt.StrongFocus)
        self.set_channel(0)
        self.freshness(time.monotonic(), False)

    def signal_color(self):
        return channel_color(self.channel, self.spec.color)

    def set_channel(self, index):
        self.channel = index
        if self._meter:
            self._meter.channel = index
        self._theme = get_theme().name
        self.tag.setText(f"CH {index + 1:02d}")
        self.tag.setStyleSheet(
            f"color:{self.signal_color().name()};font-weight:700;font-size:12px;"
        )

    def freshness(self, now, frozen):
        if self.last_sample is None:
            key = "wait"
        elif frozen:
            key = "held"
        elif now - self.last_sample > self.STALE:
            key = "stale"
        else:
            key = "live"
        state = tr("dash." + key)
        if key == "stale":
            state += f"  {int(now - self.last_sample)} s"
        if self._theme != get_theme().name:
            self.set_channel(self.channel)
            self.fresh.clear()
        if self.fresh.text() != state:
            self.fresh.setText(state)
            color = get_theme().text_dim
            if key == "stale":
                color = get_theme().warning if self._theme == "dark" else "#915000"
            elif key == "live":
                color = get_theme().success if self._theme == "dark" else "#087D66"
            self.fresh.setStyleSheet(f"color:{color};")
        if self.binding.width() == getattr(self, "_binding_width", None):
            return key
        self._binding_width = self.binding.width()
        bind = self.spec.bind.replace(".payload.response.status.", " / ")
        if bind.startswith("/dev/"):
            bind = bind[5:]
        self.binding.setText(
            self.binding.fontMetrics().elidedText(
                bind, Qt.ElideMiddle, max(self.binding.width(), 1)
            )
        )
        return key

    def freeze(self):
        if self._meter:
            self._meter._ease.stop()
            self._meter._shown = self._meter._value
            self._meter.update()

    def _caption(self) -> str:
        name = self.spec.title or self.spec.bind
        # Gauges, bars and value cards print the unit next to the number.
        if self.spec.unit and self.spec.type not in _METER_TYPES:
            return f"{name} {self.spec.unit}"
        return name

    def set_selected(self, selected: bool) -> None:
        self.setProperty("dashSelected", "true" if selected else "false")
        self.update()

    @property
    def level(self) -> str:
        """ok / warn / crit for the last value shown."""
        return self._level

    def _set_level(self, level: str, direction: str) -> None:
        self.badge.set_state(level, direction)
        if level != self._level:
            self._level = level
            self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        theme = get_theme()
        selected = self.property("dashSelected") == "true"
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        edge = theme.border
        width = 1.0
        if self._level in {"warn", "crit"}:
            edge = theme.danger if self._level == "crit" else theme.warning
            width = 1.6
        if (selected or self.hasFocus()) and self._level == "ok":
            edge = self.signal_color().name()
            width = 1.6
        pen = QPen(QColor(edge))
        pen.setWidthF(width)
        painter.setPen(pen)
        painter.setBrush(QColor(theme.bg_input))
        rect = QRectF(self.rect()).adjusted(0.8, 0.8, -0.8, -0.8)
        painter.drawRoundedRect(rect, _CARD_RADIUS, _CARD_RADIUS)

    def push(self, frame: dict[str, float], stamp=None) -> None:
        stamp = time.monotonic() if stamp is None else stamp
        if self.spec.type == "attitude3d":
            self._push_attitude(frame, stamp)
            return
        if self.spec.type == "multiplot":
            batch: dict[str, float] = {}
            texts: list[str] = []
            for bind in self.spec.binds():
                value = lookup(frame, bind)
                if value is None:
                    continue
                batch[bind] = value
                texts.append(f"{bind} {value:.4g}")
            if self._plot is not None and batch:
                self._plot.push_batch(batch)
            if texts:
                self.last_sample = stamp
                self._value.setText("  ".join(texts))
            return
        raw = lookup(frame, self.spec.binds()[0] if self.spec.binds() else "1")
        if raw is None:
            return
        value = transform(self.spec, raw)
        if value is None:
            return
        self.last_sample = stamp
        self.samples.append((stamp, value))
        level, direction = ("ok", "")
        if self.spec.type in {"value", "gauge", "bar", "plot"}:
            level, direction = assess(self.spec, value)
        unit = f" {self.spec.unit}" if self.spec.unit else ""
        shown = f"{format_value(self.spec, value)}{unit}"
        self._value.setText(shown)
        self._set_level(level, direction)
        if self._meter is not None:
            self._meter.set_range(self.spec.minimum, self.spec.maximum)
            self._meter.set_value(value, level)
        if self._plot is not None:
            self._plot.push_batch({self.spec.title or self.spec.bind: value})
        self.setAccessibleDescription(
            shown if level == "ok" else f"{shown}, {tr('dash.level.' + level)}"
        )

    def _push_attitude(self, frame: dict[str, float], stamp) -> None:
        if self._attitude is None:
            return
        values: list[float] = []
        for bind in self.spec.binds():
            value = lookup(frame, bind)
            if value is None:
                return
            values.append(value)
        quat = attitude_quat(self.spec.mode, values)
        if quat is None:
            return
        self.last_sample = stamp
        self._attitude.set_quaternion(quat)
        roll, pitch, yaw = quat_to_euler(*quat)
        self._value.setText(f"roll {roll:+.1f}  pitch {pitch:+.1f}  yaw {yaw:+.1f}")


def lamp_lit(value: float) -> bool:
    """A lamp is on for any finite non-zero reading (a status bit or flag)."""
    return math.isfinite(value) and value != 0.0


def gauge_frac(value: float, minimum: float, maximum: float) -> float:
    span = maximum - minimum
    if span == 0:
        return 0.0
    return max(0.0, min(1.0, (value - minimum) / span))


def arc_point(frac: float) -> tuple[float, float]:
    """Unit vector along the gauge, used by tests. 0 is the start of the sweep."""
    angle = math.radians(225 - 270 * frac)
    return math.cos(angle), math.sin(angle)
