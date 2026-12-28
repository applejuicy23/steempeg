"""Single-line colored tag strip with shared ping-pong marquee + compact dots widget."""
from __future__ import annotations

from typing import Optional, Sequence

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter
from PySide6.QtWidgets import QAbstractItemView, QSizePolicy, QWidget

from steempeg.ui import design_tokens as tok
from steempeg.ui.widgets.overflow_marquee import (
    _MIN_OVERFLOW_PX,
    _TICKER,
    _edge_fade_width,
    _edge_gradient,
)

_DOT_GAP_PX = 4
_ITEM_GAP_PX = 9


def _safe_qcolor(hex_color: str) -> QColor:
    color = QColor(str(hex_color or "#b29ae7"))
    if not color.isValid():
        color = QColor("#b29ae7")
    return color


class TagStripMarquee(QWidget):
    """Renders ``[(name, color), ...]`` as ``● Name   ● Name2`` with overflow marquee.

    Reuses the shared marquee ticker from ``overflow_marquee`` so multi-tag rows
    scroll smoothly in lockstep with overflowing ClipCard titles.
    """

    def __init__(
        self,
        tags: Sequence[tuple[str, str]] = (),
        parent: Optional[QWidget] = None,
        *,
        font_px: int = 10,
        dot_px: int = 6,
    ) -> None:
        super().__init__(parent)
        self._tags: tuple[tuple[str, str], ...] = ()
        self._font_px = max(8, int(font_px))
        self._dot_px = max(4, int(dot_px))
        self._offset = 0.0
        self._max_offset = 0.0
        self._content_w = 0.0
        self._active = False
        self._strip_cache: Optional[tuple[object, QImage]] = None
        self._fade_layer: Optional[QImage] = None
        self._vis_tick = 0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFont(tok.ui_qfont(pixel_size=self._font_px, weight=QFont.Weight.DemiBold))
        if tags:
            self.set_tags(tags)

    def tags(self) -> tuple[tuple[str, str], ...]:
        return self._tags

    def tag_summary_text(self) -> str:
        return ", ".join(name for name, _color in self._tags)

    def set_tags(self, tags: Sequence[tuple[str, str]]) -> None:
        cleaned = tuple(
            (str(name).strip(), str(color or "#b29ae7").strip())
            for name, color in (tags or ())
            if str(name or "").strip()
        )
        if cleaned == self._tags:
            return
        self._tags = cleaned
        self._strip_cache = None
        self._recompute_overflow()
        self._sync_active()
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        return QSize(0, max(self._dot_px + 2, fm.height()))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_active()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._deactivate()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._recompute_overflow()
        self._sync_active()

    def _measure_content_width(self) -> float:
        if not self._tags:
            return 0.0
        fm = QFontMetrics(self.font())
        total = 0.0
        for idx, (name, _color) in enumerate(self._tags):
            if idx > 0:
                total += _ITEM_GAP_PX
            total += self._dot_px + _DOT_GAP_PX + fm.horizontalAdvance(name)
        return total

    def _recompute_overflow(self) -> None:
        self._content_w = self._measure_content_width()
        width = float(self.contentsRect().width())
        if width <= 1.0 or not self._tags:
            self._max_offset = 0.0
            self._offset = 0.0
            return
        overflow = self._content_w - width
        self._max_offset = overflow if overflow >= _MIN_OVERFLOW_PX else 0.0
        if self._max_offset <= 0.0:
            self._offset = 0.0

    def _viewport_visible(self) -> bool:
        if not self.isVisible():
            return False
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QAbstractItemView):
                vp = parent.viewport()
                top_left = self.mapTo(vp, QPoint(0, 0))
                return vp.rect().intersects(QRect(top_left, self.size()))
            parent = parent.parentWidget()
        return bool(self.visibleRegion())

    def _sync_active(self) -> None:
        self._recompute_overflow()
        if self._max_offset > 0.0 and self._viewport_visible():
            self._activate()
        else:
            self._deactivate()

    def _activate(self) -> None:
        if self._active:
            return
        self._active = True
        self._offset = _TICKER.scroll_factor() * self._max_offset
        _TICKER.register(self)

    def _deactivate(self) -> None:
        if not self._active:
            return
        self._active = False
        _TICKER.unregister(self)

    def _on_shared_tick(self) -> bool:
        """Refresh offset from the shared marquee clock. Return False to unregister."""
        try:
            if self._max_offset <= 0.0 or not self._tags:
                self._deactivate()
                return False
            self._vis_tick += 1
            if self._vis_tick % 15 == 1 and not self._viewport_visible():
                self._deactivate()
                return False
        except RuntimeError:
            return False

        new_offset = _TICKER.scroll_factor() * self._max_offset
        if abs(new_offset - self._offset) < 0.4:
            return True
        self._offset = new_offset
        self.update()
        return True

    def _draw_strip(self, painter: QPainter, x0: float, height: float) -> None:
        fm = QFontMetrics(self.font())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setFont(self.font())
        baseline = (height + fm.ascent() - fm.descent()) / 2.0
        dot_y = (height - self._dot_px) / 2.0 + 0.5
        x = x0
        for idx, (name, hex_color) in enumerate(self._tags):
            if idx > 0:
                x += _ITEM_GAP_PX
            color = _safe_qcolor(hex_color)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QRectF(x, dot_y, float(self._dot_px), float(self._dot_px)))
            x += self._dot_px + _DOT_GAP_PX
            painter.setPen(color)
            painter.drawText(int(round(x)), int(round(baseline)), name)
            x += fm.horizontalAdvance(name)

    def _raster_strip(self, height: int) -> QImage:
        dpr = max(1.0, float(self.devicePixelRatioF()))
        key = (self._tags, self.font().key(), self._dot_px, dpr, height)
        if self._strip_cache is not None and self._strip_cache[0] == key:
            return self._strip_cache[1]
        img_w = max(1, int(round((self._content_w + 2.0) * dpr)))
        img_h = max(1, int(round(height * dpr)))
        img = QImage(img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        self._draw_strip(p, 0.0, float(height))
        p.end()
        self._strip_cache = (key, img)
        return img

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        if not self._tags:
            return
        rect = self.contentsRect()
        if rect.width() <= 1 or rect.height() <= 1:
            return

        if self._max_offset <= 0.0:
            self._recompute_overflow()
        if self._max_offset > 0.0 and not self._active and self._viewport_visible():
            self._activate()

        painter = QPainter(self)
        painter.setClipRect(rect)
        if self._max_offset <= 0.0:
            self._draw_strip(painter, float(rect.left()), float(rect.height()))
            painter.end()
            return

        self._offset = _TICKER.scroll_factor() * self._max_offset
        fade_px = _edge_fade_width(float(rect.width()))
        if fade_px <= 0.0:
            self._draw_strip(
                painter, float(rect.left()) - self._offset, float(rect.height())
            )
            painter.end()
            return

        strip = self._raster_strip(rect.height())
        dpr = strip.devicePixelRatio()
        phys_w = max(1, int(round(rect.width() * dpr)))
        phys_h = max(1, int(round(rect.height() * dpr)))
        if (
            self._fade_layer is None
            or self._fade_layer.width() != phys_w
            or self._fade_layer.height() != phys_h
        ):
            self._fade_layer = QImage(
                phys_w, phys_h, QImage.Format.Format_ARGB32_Premultiplied
            )
            self._fade_layer.setDevicePixelRatio(dpr)
        self._fade_layer.fill(Qt.GlobalColor.transparent)

        left_w = fade_px * min(1.0, max(0.0, self._offset) / fade_px)
        right_w = fade_px * min(
            1.0, max(0.0, self._max_offset - self._offset) / fade_px
        )
        lw = float(rect.width())
        lp = QPainter(self._fade_layer)
        lp.drawImage(QPoint(int(round(-self._offset)), 0), strip)
        lp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        if left_w >= 1.0:
            lp.fillRect(
                QRectF(0.0, 0.0, left_w, rect.height()), _edge_gradient(0.0, left_w)
            )
        if right_w >= 1.0:
            lp.fillRect(
                QRectF(lw - right_w, 0.0, right_w, rect.height()),
                _edge_gradient(lw, lw - right_w),
            )
        lp.end()
        painter.drawImage(rect.topLeft(), self._fade_layer)
        painter.end()


class TagDotsWidget(QWidget):
    """Compact row of colored tag dots (with ``+N`` overflow) for Medium/Small cards."""

    def __init__(
        self,
        tags: Sequence[tuple[str, str]] = (),
        parent: Optional[QWidget] = None,
        *,
        dot_px: int = 7,
        gap_px: int = 3,
        max_dots: int = 4,
    ) -> None:
        super().__init__(parent)
        self._tags: tuple[tuple[str, str], ...] = ()
        self._dot_px = max(4, int(dot_px))
        self._gap_px = max(2, int(gap_px))
        self._max_dots = max(1, int(max_dots))
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setFont(tok.ui_qfont(pixel_size=9, weight=QFont.Weight.Bold))
        if tags:
            self.set_tags(tags)

    def tags(self) -> tuple[tuple[str, str], ...]:
        return self._tags

    def set_tags(self, tags: Sequence[tuple[str, str]]) -> None:
        cleaned = tuple(
            (str(name).strip(), str(color or "#b29ae7").strip())
            for name, color in (tags or ())
            if str(name or "").strip()
        )
        if cleaned == self._tags:
            return
        self._tags = cleaned
        self._sync_size()
        self.update()

    def _layout_metrics(self) -> tuple[int, int, str]:
        total = len(self._tags)
        if total <= 0:
            return 0, 0, ""
        shown = min(total, self._max_dots)
        extra = total - shown
        extra_text = f"+{extra}" if extra > 0 else ""
        w = shown * self._dot_px + max(0, shown - 1) * self._gap_px
        if extra_text:
            fm = QFontMetrics(self.font())
            w += self._gap_px + fm.horizontalAdvance(extra_text)
        return shown, w, extra_text

    def _sync_size(self) -> None:
        _shown, w, _extra = self._layout_metrics()
        h = max(self._dot_px + 2, QFontMetrics(self.font()).height())
        if w <= 0:
            self.setFixedSize(0, h)
        else:
            self.setFixedSize(w, h)
        self.updateGeometry()

    def sizeHint(self) -> QSize:  # noqa: N802
        _shown, w, _extra = self._layout_metrics()
        h = max(self._dot_px + 2, QFontMetrics(self.font()).height())
        return QSize(w, h)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        shown, _w, extra_text = self._layout_metrics()
        if shown <= 0:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        dot_y = (self.height() - self._dot_px) / 2.0
        x = 0.0
        for idx in range(shown):
            color = _safe_qcolor(self._tags[idx][1])
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawEllipse(QRectF(x, dot_y, float(self._dot_px), float(self._dot_px)))
            x += self._dot_px + self._gap_px
        if extra_text:
            p.setFont(self.font())
            p.setPen(QColor("#b8b8b8"))
            fm = QFontMetrics(self.font())
            baseline = (self.height() + fm.ascent() - fm.descent()) / 2.0
            p.drawText(int(round(x)), int(round(baseline)), extra_text)
        p.end()
