"""Custom QPainter pill and icon-chip buttons free of QSS border artifacts.

Qt's QSS rounded-border rasterizer can produce fuzzy or uneven "furry" edges
on pill capsules at half-height radius and shift small glyphs inside bordered
square chips at fractional scales. Painting the rounded path and centered HiDPI
icon directly with ``QPainter`` keeps edges crisp across 100%–200% DPI.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

from steempeg.ui.design_tokens import with_tooltip_style
from steempeg.ui.widgets.press_feedback import repaint_widget_margin


class SmoothTrimButton(QPushButton):
    """Anti-aliased Trim / Cancel pill button with QPainter capsule border."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._trim_active = False
        self._border_px = 2.0
        self._pad_h = 12
        self._hovered = False
        self._icon_gap = 5
        self._btn_font = self._build_font(QApplication.font())
        self.setFlat(True)
        self.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setStyleSheet(
            with_tooltip_style(
                "QPushButton { background: transparent; border: none; padding: 0px; }"
            )
        )

    @staticmethod
    def _build_font(base_font: QFont, scale=None) -> QFont:
        font = QFont(base_font)
        font.setWeight(QFont.Weight.Bold)
        if scale is not None:
            px = scale.pixels
            if base_font.pixelSize() > 0:
                font.setPixelSize(max(1, px(base_font.pixelSize())))
            else:
                font.setPointSizeF(max(6.0, base_font.pointSizeF() * scale.factor))
        return font

    def set_trim_active(self, active: bool) -> None:
        active_bool = bool(active)
        if self._trim_active != active_bool:
            self._trim_active = active_bool
        self.updateGeometry()
        self.update()

    def apply_trim_scale(self, active: bool, scale, base_font: QFont | None = None) -> None:
        self._trim_active = bool(active)
        self._border_px = float(max(1, scale.pixels(2)))
        self._pad_h = max(6, int(scale.pixels(12)))
        self._icon_gap = max(3, int(scale.pixels(5)))
        self._btn_font = self._build_font(base_font or QApplication.font(), scale=scale)
        self.setFont(self._btn_font)
        self.updateGeometry()
        self.update()

    def _display_label(self) -> str:
        raw = self.text() or ""
        if not self.icon().isNull():
            return raw.lstrip()
        return raw.strip()

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetricsF(self._btn_font)
        label = self._display_label()
        text_w = fm.horizontalAdvance(label) if label else 0.0
        has_icon = not self.icon().isNull()
        icon_w = float(self.iconSize().width()) if has_icon else 0.0
        gap = float(self._icon_gap) if (has_icon and label) else 0.0
        w = int(round(text_w + icon_w + gap + self._pad_h * 2 + self._border_px * 2))
        h = max(24, self.minimumHeight() or self.height() or 30)
        return QSize(max(w, 60), h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        repaint_widget_margin(self)
        super().leaveEvent(event)

    def _palette_colors(self) -> tuple[QColor, QColor, QColor]:
        if not self.isEnabled():
            return QColor("#222222"), QColor("#2d2d2d"), QColor("#555555")
        if self._trim_active:
            if self.isDown():
                return QColor("#591616"), QColor("#d94848"), QColor("#ffffff")
            if self._hovered or self.underMouse():
                return QColor("#992b2b"), QColor("#ee6262"), QColor("#ffffff")
            return QColor("#7d2222"), QColor("#d94848"), QColor("#ffffff")
        if self.isDown():
            return QColor("#6b5520"), QColor("#cfa94a"), QColor("#ffffff")
        if self._hovered or self.underMouse():
            return QColor("#b09040"), QColor("#e0c06a"), QColor("#ffffff")
        return QColor("#957a35"), QColor("#cfa94a"), QColor("#ffffff")

    def draw_press_feedback_chip(self, painter: QPainter, option: QStyleOptionButton) -> None:
        """Render the full pill + icon + label into *painter* when press-scaled."""
        del option
        self._paint_content(painter)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        p = QPainter(self)
        self._paint_content(p)
        p.end()

    def _paint_content(self, p: QPainter) -> None:
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        fill, border, ink = self._palette_colors()
        bw = self._border_px
        half = bw / 2.0
        pill = QRectF(self.rect()).adjusted(half, half, -half, -half)
        if pill.width() <= 0 or pill.height() <= 0:
            return
        radius = min(pill.height() / 2.0, pill.width() / 2.0)
        path = QPainterPath()
        path.addRoundedRect(pill, radius, radius)
        p.fillPath(path, fill)
        pen = QPen(border, bw)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPath(path)

        icon = self.icon()
        has_icon = not icon.isNull()
        label = self._display_label()
        p.setFont(self._btn_font)
        fm = QFontMetricsF(self._btn_font)
        text_w = fm.horizontalAdvance(label) if label else 0.0
        icon_sz = self.iconSize()
        iw = float(icon_sz.width()) if has_icon else 0.0
        ih = float(icon_sz.height()) if has_icon else 0.0
        gap = float(self._icon_gap) if (has_icon and label) else 0.0
        content_w = iw + gap + text_w
        cx = pill.center().x()
        cy = pill.center().y()
        x = cx - content_w / 2.0

        if has_icon:
            dpr = max(2.0, float(self.devicePixelRatioF() or 1.0))
            mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
            pix = icon.pixmap(icon_sz, dpr, mode)
            if not pix.isNull():
                target = QRectF(x, cy - ih / 2.0, iw, ih)
                p.drawPixmap(target, pix, QRectF(pix.rect()))
            x += iw + gap

        if label:
            p.setPen(ink)
            text_rect = QRectF(x, pill.top(), max(1.0, text_w + 2.0), pill.height())
            p.drawText(
                text_rect,
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                label,
            )


class CenteredIconChipButton(QPushButton):
    """Square-ish rounded icon chip with antialiased border and centered icon."""

    def __init__(
        self,
        accent_color: str,
        *,
        corner_radius: float = 8.0,
        border_px: float = 2.0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._accent = QColor(accent_color)
        self._radius = float(corner_radius)
        self._border_px = float(border_px)
        self._hovered = False
        self.setFlat(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setStyleSheet(
            with_tooltip_style(
                "QPushButton { background: transparent; border: none; padding: 0px; }"
            )
        )

    def set_chip_metrics(self, *, corner_radius: float, border_px: float = 2.0) -> None:
        self._radius = float(corner_radius)
        self._border_px = float(border_px)
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        repaint_widget_margin(self)
        super().leaveEvent(event)

    def draw_press_feedback_chip(self, painter: QPainter, option: QStyleOptionButton) -> None:
        del option
        self._paint_content(painter)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        p = QPainter(self)
        self._paint_content(p)
        p.end()

    def _paint_content(self, p: QPainter) -> None:
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        bw = self._border_px
        half = bw / 2.0
        box = QRectF(self.rect()).adjusted(half, half, -half, -half)
        if box.width() > 0 and box.height() > 0:
            fill = QColor(self._accent)
            if not self.isEnabled():
                fill.setAlpha(24)
            elif self.isDown():
                fill.setAlpha(115)
            elif self._hovered or self.underMouse():
                fill.setAlpha(82)
            else:
                fill.setAlpha(46)
            edge = QColor(self._accent)
            if not self.isEnabled():
                edge.setAlpha(90)
            path = QPainterPath()
            r = min(self._radius, box.width() / 2.0, box.height() / 2.0)
            path.addRoundedRect(box, r, r)
            p.fillPath(path, fill)
            pen = QPen(edge, bw)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.drawPath(path)

        icon = self.icon()
        if not icon.isNull():
            sz = self.iconSize()
            if sz.width() <= 0 or sz.height() <= 0:
                edge_px = max(12, min(self.width(), self.height()) - 12)
                sz = QSize(edge_px, edge_px)
            dpr = max(2.0, float(self.devicePixelRatioF() or 1.0))
            mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
            pix = icon.pixmap(sz, dpr, mode)
            if not pix.isNull():
                target = QRectF(0.0, 0.0, float(sz.width()), float(sz.height()))
                target.moveCenter(QRectF(self.rect()).center())
                p.drawPixmap(target, pix, QRectF(pix.rect()))


class CenteredToolbarIconButton(QPushButton):
    """QSS-styled square toolbar button with an exact dead-center HiDPI icon."""

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        repaint_widget_margin(self, pad=3)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        self.update()
        repaint_widget_margin(self, pad=3)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self.update()
            repaint_widget_margin(self, pad=3)

    def draw_press_feedback_chip(self, painter: QPainter, option: QStyleOptionButton) -> None:
        self._paint_button(painter, option)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        option = QStyleOptionButton()
        self.initStyleOption(option)
        p = QPainter(self)
        self._paint_button(p, option)
        p.end()

    def _paint_button(self, p: QPainter, option: QStyleOptionButton) -> None:
        option.icon = QIcon()
        option.text = ""
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, p, self)
        icon = self.icon()
        if not icon.isNull():
            sz = self.iconSize()
            if sz.width() <= 0 or sz.height() <= 0:
                edge_px = max(12, min(self.width(), self.height()) - 12)
                sz = QSize(edge_px, edge_px)
            dpr = max(2.0, float(self.devicePixelRatioF() or 1.0))
            mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
            pix = icon.pixmap(sz, dpr, mode)
            if not pix.isNull():
                target = QRectF(0.0, 0.0, float(sz.width()), float(sz.height()))
                target.moveCenter(QRectF(self.rect()).center())
                p.drawPixmap(target, pix, QRectF(pix.rect()))


class AlignedIconTextButton(QPushButton):
    """QSS-styled button that centers icon + label on the same optical midline."""

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        *,
        horizontal_pad: int = 28,
    ) -> None:
        super().__init__(text, parent)
        self._icon_gap = 6
        self._horizontal_pad = int(horizontal_pad)

    def _clean_text(self) -> str:
        return (self.text() or "").strip()

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetricsF(self.font())
        label = self._clean_text()
        text_w = fm.horizontalAdvance(label) if label else 0.0
        has_icon = not self.icon().isNull()
        iw = float(self.iconSize().width()) if has_icon else 0.0
        gap = float(self._icon_gap) if (has_icon and label) else 0.0
        w = int(round(text_w + iw + gap + self._horizontal_pad))
        h = max(32, self.minimumHeight() or 32)
        return QSize(max(w, 56), h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def draw_press_feedback_chip(self, painter: QPainter, option: QStyleOptionButton) -> None:
        self._paint_button(painter, option)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        option = QStyleOptionButton()
        self.initStyleOption(option)
        p = QPainter(self)
        self._paint_button(p, option)
        p.end()

    def _paint_button(self, p: QPainter, option: QStyleOptionButton) -> None:
        option.icon = QIcon()
        option.text = ""
        p.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, p, self)

        icon = self.icon()
        has_icon = not icon.isNull()
        label = self._clean_text()
        p.setFont(self.font())
        fm = QFontMetricsF(self.font())
        text_w = fm.horizontalAdvance(label) if label else 0.0
        sz = self.iconSize()
        iw = float(sz.width()) if has_icon else 0.0
        ih = float(sz.height()) if has_icon else 0.0
        gap = float(self._icon_gap) if (has_icon and label) else 0.0
        total_w = iw + gap + text_w
        box = QRectF(self.rect())
        cy = box.center().y()
        x = box.center().x() - total_w / 2.0

        if has_icon:
            dpr = max(2.0, float(self.devicePixelRatioF() or 1.0))
            mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
            pix = icon.pixmap(sz, dpr, mode)
            if not pix.isNull():
                target = QRectF(x, cy - ih / 2.0, iw, ih)
                p.drawPixmap(target, pix, QRectF(pix.rect()))
            x += iw + gap

        if label:
            ink = option.palette.buttonText().color()
            if not self.isEnabled():
                ink = QColor("#5a5a5a")
            elif not ink.isValid():
                ink = QColor("#e0e0e0")
            p.setPen(ink)
            tb = fm.tightBoundingRect("H")
            baseline_y = cy - (tb.top() + tb.bottom()) / 2.0
            p.drawText(QPointF(x, baseline_y), label)
