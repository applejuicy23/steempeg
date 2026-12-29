"""Square Search icon chip beside Tags, with a crisp vector magnifying glass."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

from steempeg.ui.ui_density import COMFORT, UiDensity
from steempeg.ui.widgets.filter_pill_button import FilterPillButton


def build_search_icon(size_px: int = 14, color: str = "#ffffff") -> QIcon:
    """Crisp outline magnifying glass icon matching Tags and Filters stroke weight."""
    size = max(10, int(size_px))
    dpr = 2.0
    px = max(1, int(round(size * dpr)))
    pix = QPixmap(px, px)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    stroke = max(1.25, size * 0.115)
    pen = QPen(QColor(color), stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    s = float(size) / 16.0
    p.drawEllipse(QRectF(2.6 * s, 2.6 * s, 7.6 * s, 7.6 * s))
    p.drawLine(QPointF(9.2 * s, 9.2 * s), QPointF(13.3 * s, 13.3 * s))
    p.end()
    return QIcon(pix)


class SearchPillButton(FilterPillButton):
    """Square magnifying-glass button opening the compact library Search popup."""

    def __init__(self, parent=None) -> None:
        self._search_active = False
        self._search_query = ""
        super().__init__(parent)
        self.setObjectName("SearchPillHost")
        self._btn.setObjectName("SearchPill")
        self._btn.setToolTip("Search (Ctrl+F)")
        self.setToolTip("Search (Ctrl+F)")
        self._badge.hide()
        self.apply_density(COMFORT)

    def apply_density(self, dense: UiDensity) -> None:
        from steempeg.ui import ui_theme as ut

        self._dense = dense
        sz = dense.filter_size
        icon = max(10, sz // 2 - (1 if dense.compact else 2))
        border = 1 if dense.compact else 2
        radius = 6 if dense.compact else 8
        pad = 1 if dense.compact else 2

        self.setFixedSize(sz, sz)
        self.setMinimumSize(sz, sz)
        self.setMaximumSize(sz, sz)
        self._btn.setFixedSize(sz, sz)
        self._btn.move(0, 0)
        glyph_color = "#f0ecff" if self._search_active else "#ffffff"
        self._btn.setIcon(build_search_icon(icon, glyph_color))
        self._btn.setIconSize(QSize(icon, icon))
        self._badge.hide()

        if self._search_active:
            # Brand accent tokens are listed in pro_appearance._ACCENT_TONES so
            # Steempeg PRO automatically recolors the active search state.
            self._btn.setStyleSheet(f"""
        QPushButton#SearchPill {{
            background-color: #4a3d66;
            border: {border}px solid #8e7cc3;
            border-radius: {radius}px;
            padding: {pad}px;
        }}
        QPushButton#SearchPill:hover {{
            background-color: #5a4d76;
            border: {border}px solid #b29ae7;
        }}
        QPushButton#SearchPill:pressed {{
            background-color: #3a324a;
            border: {border}px solid #b29ae7;
        }}
        QPushButton#SearchPill:disabled {{
            background-color: #2f2f2f;
            border: {border}px solid #3a3a3a;
            color: #777777;
        }}
    """)
            return

        if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
            p = ut.active_palette()
            self._btn.setStyleSheet(f"""
        QPushButton#SearchPill {{
            background-color: {p.button_secondary_bg};
            border: {border}px solid {p.button_secondary_border};
            border-radius: {radius}px;
            padding: {pad}px;
        }}
        QPushButton#SearchPill:hover {{
            background-color: {p.button_secondary_hover_bg};
            border: {border}px solid #6b5a8e;
        }}
        QPushButton#SearchPill:pressed {{
            background-color: {p.button_secondary_pressed_bg};
            border: {border}px solid #b29ae7;
        }}
        QPushButton#SearchPill:disabled {{
            background-color: {p.button_disabled_bg};
            border: {border}px solid {p.button_disabled_border};
            color: #777777;
        }}
    """)
        else:
            self._btn.setStyleSheet(f"""
        QPushButton#SearchPill {{
            background-color: #383838;
            border: {border}px solid #444444;
            border-radius: {radius}px;
            padding: {pad}px;
        }}
        QPushButton#SearchPill:hover {{
            background-color: #404040;
            border: {border}px solid #6b5a8e;
        }}
        QPushButton#SearchPill:pressed {{
            background-color: #3a324a;
            border: {border}px solid #b29ae7;
        }}
        QPushButton#SearchPill:disabled {{
            background-color: #2f2f2f;
            border: {border}px solid #3a3a3a;
            color: #777777;
        }}
    """)

    def set_search_active(self, active: bool, query: str = "") -> None:
        """Highlight the search icon in Steempeg accent whenever a query is active."""
        want_active = bool(active)
        clean_q = str(query or "").strip()
        changed = (
            want_active != self._search_active or clean_q != self._search_query
        )
        self._search_active = want_active
        self._search_query = clean_q
        tip = f'Search · "{clean_q}"' if (want_active and clean_q) else "Search (Ctrl+F)"
        self._btn.setToolTip(tip)
        self.setToolTip(tip)
        self._badge.hide()
        if changed:
            self.apply_density(self._dense)

    def set_active_count(self, count: int) -> None:  # noqa: ARG002
        """Search uses an accent glow instead of a numeric corner sticker."""
        self._active_count = 0
        self._badge.hide()
