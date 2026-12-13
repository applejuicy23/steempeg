"""Steempeg PRO brand chip for the title bar, splash and dialogs."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QSize
from PySide6.QtGui import QColor, QFont, QFontMetrics, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from steempeg.ui.pro_appearance import (
    contrast_ink,
    pro_brand_color,
    visible_accent,
)

_DARK_CHROME = QColor("#222222")


class ProBadge(QWidget):
    """Compact ``PRO`` plaque. ``size``: ``title`` (bar) | ``splash`` (larger)."""

    def __init__(
        self,
        *,
        size: str = "title",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._size = "splash" if str(size).strip().lower() == "splash" else "title"
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setToolTip("Steempeg PRO")
        self._apply_metrics()

    def _apply_metrics(self) -> None:
        if self._size == "splash":
            self._pad_h = 7
            self._pad_v = 3
            self._radius = 5.0
            self._font_px = 11
            self._weight = QFont.Weight.Bold
        else:
            self._pad_h = 5
            self._pad_v = 2
            self._radius = 4.0
            self._font_px = 9
            self._weight = QFont.Weight.Bold
        font = QFont()
        font.setFamilies(["Cascadia UI", "Segoe UI Variable", "Segoe UI"])
        font.setPixelSize(self._font_px)
        font.setWeight(self._weight)
        self._font = font
        fm = QFontMetrics(font)
        text_w = fm.horizontalAdvance("PRO")
        text_h = fm.height()
        self.setFixedSize(
            text_w + self._pad_h * 2,
            max(14, text_h + self._pad_v * 2),
        )

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.size()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(r, self._radius, self._radius)
        fill = pro_brand_color()
        p.fillPath(path, fill)
        edge = visible_accent(fill, _DARK_CHROME, minimum=3)
        if edge != fill:
            p.setPen(QPen(edge, 1))
            p.drawPath(path)
        hue = fill.hsvHue()
        is_red = fill.hsvSaturationF() >= 0.35 and (0 <= hue <= 15 or hue >= 345)
        p.setPen(QColor(Qt.GlobalColor.white) if is_red else contrast_ink(fill))
        p.setFont(self._font)
        fm = QFontMetricsF(self._font)
        tb = fm.tightBoundingRect("PRO")
        text_x = r.center().x() - tb.center().x()
        baseline_y = r.center().y() - (tb.top() + tb.bottom()) / 2.0
        p.drawText(QPointF(text_x, baseline_y), "PRO")
