"""Square Tags icon chip beside Filters, with a crisp vector tag icon and count badge."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

from steempeg.ui.ui_density import COMFORT, UiDensity
from steempeg.ui.widgets.filter_pill_button import FilterPillButton


def build_tag_icon(size_px: int = 14, color: str = "#ffffff") -> QIcon:
    """Crisp white outline tag icon visually matching the Filters funnel weight."""
    size = max(10, int(size_px))
    dpr = 2.0
    px = max(1, int(round(size * dpr)))
    pix = QPixmap(px, px)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    stroke = max(1.25, size * 0.11)
    pen = QPen(QColor(color), stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    # Diagonal price-tag silhouette scaled cleanly inside a 16x16 viewbox.
    s = float(size) / 16.0
    path = QPainterPath()
    path.moveTo(2.4 * s, 2.4 * s)
    path.lineTo(7.7 * s, 2.4 * s)
    path.lineTo(13.4 * s, 8.1 * s)
    path.lineTo(8.1 * s, 13.4 * s)
    path.lineTo(2.4 * s, 7.7 * s)
    path.closeSubpath()
    p.drawPath(path)

    hole_r = max(0.85, 1.1 * s)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(5.6 * s, 5.6 * s), hole_r, hole_r)
    p.end()
    return QIcon(pix)


def build_tag_dot_icon(color: str, size_px: int = 12) -> QIcon:
    """Antialiased colored dot icon for tag filter chips, rows, and context menus."""
    size = max(8, int(size_px))
    dpr = 2.0
    px = max(1, int(round(size * dpr)))
    pix = QPixmap(px, px)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    dot = max(4.0, size - 3.0)
    offset = (size - dot) / 2.0
    qcolor = QColor(str(color or "#b29ae7"))
    if not qcolor.isValid():
        qcolor = QColor("#b29ae7")
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(qcolor)
    p.drawEllipse(QRectF(offset, offset, dot, dot))
    p.end()
    return QIcon(pix)


class TagsPillButton(FilterPillButton):
    """Duplicate of FilterPillButton for the library Tags manager/quick-filter popup."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("TagsPillHost")
        self._btn.setObjectName("TagsPill")
        self._btn.setToolTip("Tags")
        self.setToolTip("Tags")
        self.apply_density(COMFORT)

    def apply_density(self, dense: UiDensity) -> None:
        from steempeg.ui import ui_theme as ut

        self._dense = dense
        sz = dense.filter_size
        icon = max(10, sz // 2 - (1 if dense.compact else 2))
        border = 1 if dense.compact else 2
        radius = 6 if dense.compact else 8
        pad = 1 if dense.compact else 2
        self._badge_side = 14 if dense.compact else 17

        self.setFixedSize(sz, sz)
        self.setMinimumSize(sz, sz)
        self.setMaximumSize(sz, sz)
        self._btn.setFixedSize(sz, sz)
        self._btn.move(0, 0)
        self._btn.setIcon(build_tag_icon(icon, "#ffffff"))
        self._btn.setIconSize(QSize(icon, icon))
        if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
            p = ut.active_palette()
            self._btn.setStyleSheet(f"""
        QPushButton#TagsPill {{
            background-color: {p.button_secondary_bg};
            border: {border}px solid {p.button_secondary_border};
            border-radius: {radius}px;
            padding: {pad}px;
        }}
        QPushButton#TagsPill:hover {{
            background-color: {p.button_secondary_hover_bg};
            border: {border}px solid #6b5a8e;
        }}
        QPushButton#TagsPill:pressed {{
            background-color: {p.button_secondary_pressed_bg};
            border: {border}px solid #b29ae7;
        }}
        QPushButton#TagsPill:disabled {{
            background-color: {p.button_disabled_bg};
            border: {border}px solid {p.button_disabled_border};
            color: #777777;
        }}
    """)
        else:
            self._btn.setStyleSheet(f"""
        QPushButton#TagsPill {{
            background-color: #383838;
            border: {border}px solid #444444;
            border-radius: {radius}px;
            padding: {pad}px;
        }}
        QPushButton#TagsPill:hover {{
            background-color: #404040;
            border: {border}px solid #6b5a8e;
        }}
        QPushButton#TagsPill:pressed {{
            background-color: #3a324a;
            border: {border}px solid #b29ae7;
        }}
        QPushButton#TagsPill:disabled {{
            background-color: #2f2f2f;
            border: {border}px solid #3a3a3a;
            color: #777777;
        }}
    """)
        self._refresh_badge_chrome()

    def set_active_count(self, count: int) -> None:
        """Corner badge: how many tags are actively filtering the open tab."""
        n = max(0, int(count or 0))
        self._active_count = n
        if n <= 0:
            self._badge.hide()
            self._btn.setToolTip("Tags")
            self.setToolTip("Tags")
            return
        noun = "tag" if n == 1 else "tags"
        tip = f"Tags · {n} active {noun}"
        self._btn.setToolTip(tip)
        self.setToolTip(tip)
        self._refresh_badge_chrome()
