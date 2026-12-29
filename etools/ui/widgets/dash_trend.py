"""Bounded, host-timestamped display history for the selected instrument."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from etools.core.dashboard import format_value
from etools.i18n import tr
from etools.ui.styles import get_theme


class DashTrend(QWidget):
    def __init__(self):
        super().__init__()
        self.card = None
        self.cursor_x = None
        self.sample_index = None
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setMinimumHeight(158)
        self.setMaximumHeight(260)

    def select(self, card):
        self.card = card
        self.sample_index = None
        self.cursor_x = None
        self.setAccessibleName(tr("dash.trend"))
        self.update()

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.sample_index = self.cursor_x = None
        elif event.key() in (Qt.Key_Left, Qt.Key_Right) and self.card and self.card.samples:
            last = len(self.card.samples) - 1
            current = last if self.sample_index is None else self.sample_index
            step = 1 if event.key() == Qt.Key_Right else -1
            self.sample_index = max(0, min(last, current + step))
            self.cursor_x = None
        else:
            super().keyPressEvent(event)
            return
        self.update()

    def mouseMoveEvent(self, event):  # noqa: N802
        self.sample_index = None
        self.cursor_x = event.position().x()
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        self.cursor_x = None
        self.update()

    def paintEvent(self, event):  # noqa: N802
        card = self.card
        if not card:
            return
        theme = get_theme()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.setBrush(QColor(theme.bg_input))
        p.setPen(QPen(QColor(theme.accent if self.hasFocus() else theme.border)))
        p.drawRoundedRect(QRectF(6.5, 0.5, w - 13, h - 1), 10, 10)
        color = card.signal_color()
        font = self.font()

        def label(rect, text, ink=theme.text_dim, align=Qt.AlignLeft, size=12, bold=False):
            font.setPixelSize(size)
            font.setBold(bold)
            p.setFont(font)
            p.setPen(QColor(ink))
            p.drawText(
                rect,
                align | Qt.AlignVCenter,
                p.fontMetrics().elidedText(text, Qt.ElideRight, int(rect.width())),
            )

        samples = list(card.samples)
        spec = card.spec
        name = spec.title or spec.bind
        title = f"{tr('dash.trend')}    /    {name}" + (f"  ({spec.unit})" if spec.unit else "")
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(24, 15, 4, 16), 2, 2)
        px = w - 24
        if samples:
            values = [v for _, v in samples]
            lo, hi = min(values), max(values)
            for key, val in (("P-P", hi - lo), ("MAX", hi), ("MIN", lo)):
                text = f"{val:.6g}" if key == "P-P" else format_value(spec, val)
                if px < 300:
                    break
                font.setPixelSize(13)
                font.setBold(True)
                p.setFont(font)
                size = min(110, p.fontMetrics().horizontalAdvance(text) + 6)
                label(QRectF(px - size, 8, size, 30), text, theme.text, Qt.AlignRight, 13, True)
                px -= size + 6
                label(QRectF(px - 35, 8, 35, 30), key, theme.text_dim, Qt.AlignRight, 11)
                px -= 58
        label(QRectF(38, 7, max(24, px - 42), 32), title, theme.text, size=14, bold=True)
        if len(samples) < 2:
            label(QRectF(10, 50, w - 20, h - 60), tr("dash.wait"), align=Qt.AlignCenter)
            return
        start, end = samples[0][0], samples[-1][0]
        duration = max(1e-6, end - start)
        area = QRectF(92, 50, max(35, w - 126), h - 82)
        span = hi - lo
        if not 0 <= span < float("inf"):
            return

        def ypos(v):
            return (
                area.center().y() if not span else area.bottom() - (v - lo) / span * area.height()
            )

        for i in range(5):
            y = area.top() + area.height() * i / 4
            p.setPen(QPen(QColor(theme.border), 1, Qt.DotLine if i % 2 else Qt.SolidLine))
            p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
            if not i % 2 and (span or i == 2):
                label(QRectF(10, y - 10, 72, 20), f"{hi - span * (i / 4):.7g}", align=Qt.AlignRight)
        divisions = 8 if w >= 800 else 4
        for i in range(divisions + 1):
            x = area.left() + i * area.width() / divisions
            p.setPen(QPen(QColor(theme.border)))
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            dt = duration * (i / divisions - 1)
            text = f"{dt:.2f} s" if duration >= 1 else f"{dt * 1000:.0f} ms"
            label(QRectF(x - 42, h - 28, 84, 24), text, align=Qt.AlignCenter)
        for limit, ink in (
            (spec.warn_low, theme.warning),
            (spec.warn_high, theme.warning),
            (spec.crit_low, theme.danger),
            (spec.crit_high, theme.danger),
        ):
            if limit is not None and lo <= limit <= hi:
                y = ypos(limit)
                p.setPen(QPen(QColor(ink), 1.5, Qt.DashLine))
                p.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
        points = [
            QPointF(area.left() + (stamp - start) / duration * area.width(), ypos(v))
            for stamp, v in samples
        ]
        fade = QLinearGradient(0, area.top(), 0, area.bottom())
        tint = QColor(color)
        tint.setAlpha(65)
        fade.setColorAt(0, tint)
        tint.setAlpha(4)
        fade.setColorAt(1, tint)
        # Avoid drawing a continuous signal across a stale interval or a long pause.
        line = QPainterPath()
        for i, pt in enumerate(points):
            if i == 0 or samples[i][0] - samples[i - 1][0] > card.STALE:
                line.moveTo(pt)
            else:
                line.lineTo(pt)
        if all(b[0] - a[0] <= card.STALE for a, b in zip(samples, samples[1:], strict=False)):
            fill = QPainterPath(line)
            fill.lineTo(area.bottomRight())
            fill.lineTo(area.bottomLeft())
            p.fillPath(fill, fade)
        p.setPen(QPen(color, 1.8))
        p.setBrush(Qt.NoBrush)
        p.drawPath(line)
        if line.length() == 0:
            p.drawPoints(points)
        idx = -1
        if self.cursor_x is not None or self.sample_index is not None:
            if self.cursor_x is not None:
                idx = min(range(len(points)), key=lambda i: abs(points[i].x() - self.cursor_x))
            else:
                idx = min(self.sample_index, len(points) - 1)
            x = points[idx].x()
            p.setPen(QPen(QColor(theme.text_dim), 1, Qt.DashLine))
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            stamp, value = samples[idx]
            text = f"{stamp - end:+.3f} s    {format_value(spec, value)} {spec.unit}"
            y = area.top() + 4 if points[idx].y() > area.center().y() else area.bottom() - 30
            box = QRectF(max(12, min(x - 105, w - 222)), y, 210, 26)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(theme.text))
            p.drawRoundedRect(box, 5, 5)
            label(box, text, theme.bg_input, Qt.AlignCenter, 12, True)
        p.setPen(QPen(QColor(theme.bg_input), 1.5))
        p.setBrush(color)
        p.drawEllipse(points[idx], 4.5, 4.5)
