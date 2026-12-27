"""Minimalist player-header preview for the Game icons -> Corner shape setting."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

from steempeg.ui import design_tokens as tok
from steempeg.ui.icon_shape import (
    ICON_SHAPE_CIRCLE,
    ICON_SHAPE_DEFAULT,
    ICON_SHAPE_SQUARE,
    normalize_icon_shape,
    soft_corner_radius,
)
from steempeg.ui.widgets.clip_card_style_guide import ClipCardStyleCombo


def icon_shape_copy(shape: str) -> tuple[str, str, str]:
    """Returns mode name, short line, and ? explanation for an icon corner shape."""
    key = normalize_icon_shape(shape)
    if key == ICON_SHAPE_SQUARE:
        return (
            "Square",
            "Sharp square corners on game icons.",
            "Game icons keep sharp square corners across cards, queue items, and headers.",
        )
    if key == ICON_SHAPE_CIRCLE:
        return (
            "Circle",
            "Full circular mask on game icons.",
            "Game icons are cropped into a full circle across cards, queue items, and headers.",
        )
    return (
        "Soft (Steam-like)",
        "Rounded squircle corners matching Steam.",
        "Game icons use soft Steam-like rounded corners across cards, queue items, and headers.",
    )


def icon_shape_help(shape: str) -> str:
    """Explanation the ? circle shows for the selected icon shape."""
    return icon_shape_copy(shape)[2]


class IconShapeDiagram(QWidget):
    """Compact player-header bar showing a purple shaped icon beside ``Interesting Game``."""

    _W = 248
    _H = 48
    _ICON = 26.0
    _INFO = 14.0
    _TITLE = "Interesting Game"

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._shape = ICON_SHAPE_DEFAULT
        self._playinfo = None
        self.setFixedSize(self._W, self._H)
        self.setStyleSheet("background: transparent;")

    def _ensure_assets(self) -> None:
        if self._playinfo is not None:
            return
        from steempeg.ui.icon_assets import playinfo_pixmap

        self._playinfo = playinfo_pixmap("#c8c8c8", int(self._INFO))

    def set_style(self, shape: str) -> None:
        """Redraws the sample icon with ``square``, ``soft``, or ``circle`` mask."""
        self._shape = normalize_icon_shape(shape)
        self.update()

    def _icon_clip_path(self, rect: QRectF) -> QPainterPath:
        path = QPainterPath()
        if self._shape == ICON_SHAPE_SQUARE:
            path.addRect(rect)
        elif self._shape == ICON_SHAPE_CIRCLE:
            path.addEllipse(rect)
        else:
            r = soft_corner_radius(int(self._ICON))
            path.addRoundedRect(rect, r, r)
        return path

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt override
        del event
        self._ensure_assets()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        bar = QRectF(0.5, 0.5, self._W - 1.0, self._H - 1.0)
        bar_path = QPainterPath()
        bar_path.addRoundedRect(bar, 8.0, 8.0)
        painter.fillPath(bar_path, QColor("#16161c"))
        painter.setPen(QPen(QColor("#3a3a44"), 1.0))
        painter.drawPath(bar_path)

        title_font = QFont(tok.FONT_FAMILIES[0])
        title_font.setPixelSize(12)
        title_font.setWeight(QFont.Weight.Bold)
        text_w = QFontMetricsF(title_font).horizontalAdvance(self._TITLE)

        gap_icon = 8.0
        gap_info = 7.0
        total_w = self._ICON + gap_icon + text_w + gap_info + self._INFO
        x = (self._W - total_w) / 2.0
        cy = self._H / 2.0

        icon_rect = QRectF(x, cy - self._ICON / 2.0, self._ICON, self._ICON)
        clip = self._icon_clip_path(icon_rect)
        grad = QLinearGradient(icon_rect.topLeft(), icon_rect.bottomLeft())
        grad.setColorAt(0.0, QColor("#967fd0"))
        grad.setColorAt(1.0, QColor("#7b63b6"))
        painter.fillPath(clip, grad)

        text_x = icon_rect.right() + gap_icon
        painter.setFont(title_font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(
            QRectF(text_x, cy - 10.0, text_w + 2.0, 20.0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self._TITLE,
        )

        info_rect = QRectF(
            text_x + text_w + gap_info,
            cy - self._INFO / 2.0,
            self._INFO,
            self._INFO,
        )
        if self._playinfo is not None and not self._playinfo.isNull():
            painter.drawPixmap(info_rect, self._playinfo, QRectF(self._playinfo.rect()))
        painter.end()


class IconShapeCombo(ClipCardStyleCombo):
    """Corner shape selector with a shaped icon preview beside the open popup."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            parent,
            diagram_factory=IconShapeDiagram,
            copy_of=icon_shape_copy,
        )
