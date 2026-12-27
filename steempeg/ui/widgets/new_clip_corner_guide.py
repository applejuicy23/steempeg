"""Minimalist screen-corner preview for the New clip card corner setting."""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from steempeg.ui.pro_appearance import accent_qcolor
from steempeg.ui.settings_prefs import (
    DEFAULT_NEW_CLIP_POPUP_CORNER,
    NEW_CLIP_POPUP_CORNERS,
    normalize_new_clip_popup_corner,
)
from steempeg.ui.widgets.clip_card_style_guide import ClipCardStyleCombo

_CORNER_LABELS = dict(NEW_CLIP_POPUP_CORNERS)


def new_clip_corner_copy(corner: str) -> tuple[str, str, str]:
    """Returns mode title, short line, and ? explanation for a popup corner."""
    key = normalize_new_clip_popup_corner(corner)
    title = _CORNER_LABELS.get(key, "Bottom right")
    desc = f"New clip cards pop up in the {title.lower()} corner of your primary screen."
    return (title, desc, desc)


def new_clip_corner_help(corner: str) -> str:
    """Explanation the ? circle shows for the selected popup corner."""
    return new_clip_corner_copy(corner)[2]


class NewClipCornerDiagram(QWidget):
    """Mini desktop screen showing where the floating New clip card appears."""

    _W = 176
    _H = 112

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._corner = DEFAULT_NEW_CLIP_POPUP_CORNER
        self.setFixedSize(self._W, self._H)
        self.setStyleSheet("background: transparent;")

    def set_style(self, corner: str) -> None:
        """Updates the anchor corner and repaints."""
        self._corner = normalize_new_clip_popup_corner(corner)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt override
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        accent = accent_qcolor(QColor("#b29ae7"))

        screen_rect = QRectF(0.5, 0.5, self._W - 1.0, self._H - 1.0)
        screen_path = QPainterPath()
        screen_path.addRoundedRect(screen_rect, 8.0, 8.0)
        painter.save()
        painter.setClipPath(screen_path)
        painter.fillPath(screen_path, QColor("#14141a"))

        # Subtle taskbar strip along the bottom edge.
        taskbar_h = 12.0
        taskbar_rect = QRectF(0.0, self._H - taskbar_h, self._W, taskbar_h)
        painter.fillRect(taskbar_rect, QColor("#22222c"))
        painter.setPen(QPen(QColor("#2f2f3c"), 1.0))
        painter.drawLine(0, int(taskbar_rect.top()), self._W, int(taskbar_rect.top()))
        painter.setPen(Qt.PenStyle.NoPen)
        for idx in range(4):
            dot_x = self._W / 2.0 - 18.0 + idx * 10.0
            painter.setBrush(QColor("#525264" if idx != 1 else "#8b74c4"))
            painter.drawRoundedRect(QRectF(dot_x, taskbar_rect.top() + 4.0, 6.0, 4.0), 1.5, 1.5)

        # Mini "New clip" card placed inside the selected corner of the work area.
        card_w, card_h = 58.0, 38.0
        pad = 7.0
        vertical, horizontal = self._corner.split("_")
        x = pad if horizontal == "left" else self._W - pad - card_w
        y = pad if vertical == "top" else (self._H - taskbar_h) - pad - card_h

        # Soft drop shadow behind card.
        shadow = QRectF(x + 1.0, y + 1.5, card_w, card_h)
        painter.setBrush(QColor(0, 0, 0, 110))
        painter.drawRoundedRect(shadow, 5.0, 5.0)

        card_rect = QRectF(x, y, card_w, card_h)
        card_path = QPainterPath()
        card_path.addRoundedRect(card_rect, 5.0, 5.0)
        painter.fillPath(card_path, QColor("#221d2e"))
        painter.setPen(QPen(accent, 1.25))
        painter.drawPath(card_path)

        # Mini thumbnail inside card.
        thumb = QRectF(x + 4.0, y + 4.0, card_w - 8.0, 18.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#8b74c4"))
        painter.drawRoundedRect(thumb, 2.5, 2.5)
        painter.setBrush(QColor(255, 255, 255, 210))
        painter.drawRoundedRect(
            QRectF(thumb.right() - 12.0, thumb.bottom() - 5.5, 10.0, 4.0), 1.0, 1.0
        )

        # Tiny game text line + action pills.
        painter.setBrush(QColor("#d8d2e8"))
        painter.drawRoundedRect(QRectF(x + 4.0, y + 25.0, 26.0, 2.5), 1.0, 1.0)
        painter.setBrush(QColor("#7e788f"))
        painter.drawRoundedRect(QRectF(x + 4.0, y + 29.5, 18.0, 2.0), 1.0, 1.0)
        painter.setBrush(QColor("#4a4560"))
        painter.drawRoundedRect(QRectF(x + card_w - 24.0, y + 29.0, 9.0, 5.0), 2.0, 2.0)
        painter.setBrush(accent)
        painter.drawRoundedRect(QRectF(x + card_w - 13.0, y + 29.0, 9.0, 5.0), 2.0, 2.0)

        painter.restore()
        painter.setPen(QPen(QColor("#3a3a44"), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(screen_path)
        painter.end()


class NewClipCornerCombo(ClipCardStyleCombo):
    """Corner selector with a live desktop-corner preview beside the popup."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            parent,
            diagram_factory=NewClipCornerDiagram,
            copy_of=new_clip_corner_copy,
        )
