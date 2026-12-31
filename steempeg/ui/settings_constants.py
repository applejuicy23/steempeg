"""Shared constants, styles, and icon helpers for ``SettingsDialog`` sub-mixins."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QPushButton, QStyle, QStyleOptionButton, QStylePainter, QWidget

from steempeg.ui import design_tokens as tok

KEY_NOTIFY_ON_RENDER_COMPLETE = "notify_on_render_complete"

KEY_NOTIFY_ON_NEW_CLIP = "notify_on_new_clip"

KEY_RENDER_PROCESS_PRIORITY = "render_process_priority"

KEY_PAUSE_PREVIEW_DURING_RENDER = "pause_preview_during_render"

HINT_DISMISS_KEYS: tuple[str, ...] = (
    "original_preset_warning_dismissed",
    "render_queue_duplicate_notice_dismissed",
    "render_queue_empty_hint_dismissed",
    "portable_queue_empty_hint_dismissed",
    "small_screen_warning_dismissed",
)

KEY_SMALL_SCREEN_WARNING_DISMISSED = "small_screen_warning_dismissed"

PRIORITY_NORMAL = "normal"

PRIORITY_ABOVE = "above_normal"

PRIORITY_HIGH = "high"

_PRIORITY_LABELS = (
    (PRIORITY_NORMAL, "Normal"),
    (PRIORITY_ABOVE, "Above normal"),
    (PRIORITY_HIGH, "High"),
)

_SECTION = (
    f"color: {tok.TEXT_TITLE}; font-size: 13px; font-weight: bold; "
    f"background: transparent; font-family: {tok.FONT_APP};"
)

_HINT = (
    f"color: {tok.TEXT_MUTED}; font-size: 11px; background: transparent; "
    f"font-family: {tok.FONT_APP};"
)


def _apply_scroll_surface_palette(widget: QWidget | None, bg: str) -> None:
    """Paint scroll surface/viewport via QPalette so theme swaps skip QSS repolish."""
    if widget is None:
        return
    widget.setAutoFillBackground(True)
    pal = widget.palette()
    qc = QColor(bg)
    for group in (
        QPalette.ColorGroup.Active,
        QPalette.ColorGroup.Inactive,
        QPalette.ColorGroup.Disabled,
    ):
        pal.setColor(group, QPalette.ColorRole.Window, qc)
        pal.setColor(group, QPalette.ColorRole.Base, qc)
    widget.setPalette(pal)


def _settings_scroll_stylesheet(bg: str) -> str:
    """Single scroll QSS covering viewport, inner page body, and suppressed scrollbar."""
    from steempeg.ui.library.library_styles import LIBRARY_SCROLLBAR_VERTICAL

    return (
        tok.dialog_scroll_stylesheet(bg)
        + f"\nQWidget#settingsPageInner {{ background-color: {bg}; }}\n"
        + LIBRARY_SCROLLBAR_VERTICAL
    )


def _render_pro_icon(size: int, draw_fn) -> QIcon:
    """Render a crisp 2x HiDPI white vector icon for PRO banner action buttons."""
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    pm.setDevicePixelRatio(dpr)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor("#ffffff"))
    pen.setWidthF(2.1 * (size / 16.0))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    draw_fn(painter, size / 16.0)
    painter.end()
    return QIcon(pm)


def _make_pro_upgrade_icon(size: int = 16) -> QIcon:
    """Bold circle with an upward arrow for the Get PRO action button."""
    def _draw(painter: QPainter, k: float) -> None:
        painter.drawEllipse(QPointF(8.0 * k, 8.0 * k), 6.2 * k, 6.2 * k)
        painter.drawLine(QPointF(8.0 * k, 11.1 * k), QPointF(8.0 * k, 5.0 * k))
        painter.drawPolyline([
            QPointF(5.5 * k, 7.4 * k),
            QPointF(8.0 * k, 4.9 * k),
            QPointF(10.5 * k, 7.4 * k),
        ])

    return _render_pro_icon(size, _draw)


def _make_pro_exit_icon(size: int = 16) -> QIcon:
    """Bold left-pointing arrow centered for the Turn off PRO action button."""
    def _draw(painter: QPainter, k: float) -> None:
        painter.drawLine(QPointF(12.8 * k, 8.0 * k), QPointF(3.5 * k, 8.0 * k))
        painter.drawPolyline([
            QPointF(7.1 * k, 4.4 * k),
            QPointF(3.4 * k, 8.0 * k),
            QPointF(7.1 * k, 11.6 * k),
        ])

    return _render_pro_icon(size, _draw)


class _ProActionButton(QPushButton):
    """PRO banner action button with consistent icon-to-text gap and optical centering."""

    _GAP = 7

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        if self.icon().isNull():
            return size
        option = QStyleOptionButton()
        self.initStyleOption(option)
        label = QSize(
            math.ceil(QFontMetricsF(self.font()).horizontalAdvance(self.text()))
            + self.iconSize().width() + self._GAP,
            max(self.fontMetrics().height(), self.iconSize().height()),
        )
        return size.expandedTo(self.style().sizeFromContents(
            QStyle.ContentsType.CT_PushButton, option, label, self
        ))

    def paintEvent(self, event):  # noqa: N802
        if self.icon().isNull():
            super().paintEvent(event)
            return
        option = QStyleOptionButton()
        self.initStyleOption(option)
        content = QRectF(self.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, option, self
        ))
        text, icon = option.text, QIcon(option.icon)
        option.text, option.icon = "", QIcon()
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)

        glyphs = QPainterPath()
        glyphs.addText(0, 0, self.font(), text)
        ink = glyphs.boundingRect()
        width = self.iconSize().width()
        height = self.iconSize().height()
        center = content.center()
        start = center.x() - (width + self._GAP + ink.width()) / 2
        icon_rect = QRectF(start, center.y() - height / 2, width, height).toRect()
        mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
        icon.paint(painter, icon_rect, mode=mode)
        painter.setFont(self.font())
        painter.setPen(option.palette.color(QPalette.ColorRole.ButtonText))
        baseline = icon_rect.y() + icon_rect.height() / 2 - ink.top() / 2
        text_x = icon_rect.x() + icon_rect.width() + self._GAP - ink.left()
        painter.drawText(QPointF(text_x, baseline), text)


def _pro_action_button_stylesheet() -> str:
    """Solid red face for Get it now for free and Turn off PRO."""
    return f"""
        QPushButton {{
            background-color: #d64545;
            color: #ffffff;
            border: 1px solid #e85a5a;
            border-radius: 10px;
            padding: 10px 18px;
            font-size: 13px;
            font-weight: bold;
            font-family: {tok.FONT_APP};
        }}
        QPushButton:hover {{
            background-color: #e25555;
            border-color: #ff8a8a;
        }}
        QPushButton:pressed {{
            background-color: #b33838;
        }}
    """


def _pro_kofi_support_stylesheet() -> str:
    """Cream Ko-fi pill, the same height as the red PRO action."""
    return """
        QPushButton {
            background-color: #FFF9F3;
            color: #3A342E;
            border: 1px solid #E0D5C8;
            border-radius: 18px;
            padding: 10px 15px;
            font-family: "Fredoka", "Candara", "Calibri", "Segoe UI", sans-serif;
            font-size: 14px;
            font-weight: 700;
            outline: none;
        }
        QPushButton:hover {
            background-color: #F3EBE2;
            border-color: #D4C8B8;
        }
        QPushButton:pressed {
            background-color: #EDE4D8;
        }
    """
