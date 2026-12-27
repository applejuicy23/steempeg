"""Refresh libraries: main button runs light refresh; ▾ offers per-tab Light/Full + Full All."""
from steempeg.ui import design_tokens as tok
from PySide6.QtCore import Qt, QRectF, QSize, QTimer
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget

from steempeg.ui.icon_assets import arrow_icon
from steempeg.ui.pro_appearance import accent_qcolor
from steempeg.ui.ui_density import COMFORT, UiDensity

_BUSY_TICK_MS = 40
_BUSY_DEG_PER_TICK = 18
_BUSY_ARC_COLOR = QColor("#b29ae7")
_BUSY_TRACK_COLOR = QColor(80, 80, 80, 160)


def _refresh_style(dense: UiDensity) -> str:
    from steempeg.ui import ui_theme as ut

    if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
        return ut.split_footer_composite_stylesheet(dense, "refresh")
    r = dense.footer_radius
    menu_w = 24 if dense.compact else 28
    menu_max = 28 if dense.compact else 32
    return f"""
    QPushButton#RefreshMain {{
        font-family: {tok.FONT_APP};
        font-size: {dense.footer_font}px;
        font-weight: bold;
        background-color: #383838;
        color: #ffffff;
        border: 2px solid #444444;
        border-right: none;
        border-top-left-radius: {r}px;
        border-bottom-left-radius: {r}px;
        border-top-right-radius: 0px;
        border-bottom-right-radius: 0px;
        padding: {dense.footer_pad};
        min-height: {dense.footer_min_h}px;
    }}
    QPushButton#RefreshMain:hover {{
        background-color: #404040;
        border: 2px solid #6b5a8e;
        border-right: none;
    }}
    QPushButton#RefreshMain:pressed {{
        background-color: #3a324a;
        border: 2px solid #b29ae7;
        border-right: none;
    }}
    QPushButton#RefreshMenu {{
        background-color: #383838;
        color: #ffffff;
        border: 2px solid #444444;
        border-left: 1px solid #555555;
        border-top-left-radius: 0px;
        border-bottom-left-radius: 0px;
        border-top-right-radius: {r}px;
        border-bottom-right-radius: {r}px;
        font-family: {tok.FONT_APP};
        font-size: 12px;
        font-weight: bold;
        min-width: {menu_w}px;
        max-width: {menu_max}px;
        padding: 2px 0;
        min-height: {dense.footer_min_h}px;
    }}
    QPushButton#RefreshMenu:hover {{
        background-color: #404040;
        color: #d4c4ff;
        border: 2px solid #6b5a8e;
        border-left: 1px solid #6b5a8e;
    }}
    QPushButton#RefreshMenu:pressed {{
        background-color: #3a324a;
        border: 2px solid #b29ae7;
        border-left: 1px solid #b29ae7;
    }}
"""


class _RefreshMenuButton(QPushButton):
    """``▾`` chip that paints a busy arc while the library is refreshing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("RefreshMenu")
        self.setIcon(arrow_icon(10, direction="down"))
        self.setIconSize(QSize(10, 10))
        self.setToolTip("More refresh options")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        self._busy = False
        self._angle = 0
        self._spin = QTimer(self)
        self._spin.setInterval(_BUSY_TICK_MS)
        self._spin.timeout.connect(self._on_tick)

    def is_busy(self) -> bool:
        return bool(self._busy)

    def set_busy(self, busy: bool) -> None:
        busy = bool(busy)
        if self._busy == busy:
            return
        self._busy = busy
        if busy:
            self.setIcon(QIcon())
            self.setToolTip("Refreshing library…")
            if not self._spin.isActive():
                self._spin.start()
        else:
            self._spin.stop()
            self._angle = 0
            self.setIcon(arrow_icon(10, direction="down"))
            self.setToolTip("More refresh options")
        self.update()

    def _on_tick(self) -> None:
        if not self._busy:
            self._spin.stop()
            return
        self._angle = (self._angle + _BUSY_DEG_PER_TICK) % 360
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if not self._busy:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        side = min(self.width(), self.height())
        pad = max(4.0, side * 0.22)
        rect = QRectF(
            (self.width() - side) / 2.0 + pad,
            (self.height() - side) / 2.0 + pad,
            side - 2.0 * pad,
            side - 2.0 * pad,
        )
        track = QPen(_BUSY_TRACK_COLOR)
        track.setWidthF(2.2)
        track.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(track)
        painter.drawEllipse(rect)

        arc = QPen(accent_qcolor(_BUSY_ARC_COLOR))
        arc.setWidthF(2.2)
        arc.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(arc)
        # Qt arcs: 16ths of a degree, 0 = 3 o'clock, counter-clockwise.
        painter.drawArc(rect, int((90 - self._angle) * 16), int(-110 * 16))
        painter.end()


class RefreshMenuHeader(QWidget):
    """Read-only heading at the top of the Refresh dropdown menu."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("RefreshMenuHeader")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(20, 6, 20, 6)
        layout.setSpacing(6)
        self.title = QLabel("🔄 Library Refresh")
        self.title.setFont(tok.ui_qfont(13, weight=QFont.Weight.Bold))
        layout.addWidget(self.title)
        layout.addStretch(1)


class RefreshButton(QWidget):
    """Rescan library (left) with a menu trigger (right) for Steam icons, health, etc."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.main_btn = QPushButton("🔄 Refresh")
        self.main_btn.setObjectName("RefreshMain")
        self.main_btn.setToolTip(
            "Light refresh libraries — pick up new or removed items and missing previews "
            "without a full rescan"
        )
        self.main_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.main_btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        self.menu_btn = _RefreshMenuButton()

        layout.addWidget(self.main_btn, 1)
        layout.addWidget(self.menu_btn)

        # Intent flag — do not use menu_btn.isVisible() in apply_density: that is
        # false while any ancestor is unmapped/hidden (startup / footer park /
        # Choose a Clip borrow), and would permanently hide the ▾ half.
        self._menu_visible = True
        self.apply_density(COMFORT)

    def set_menu_visible(self, visible: bool) -> None:
        """Show/hide the ▾ half. Prefer keeping it visible — hide stretches main oddly."""
        self._menu_visible = bool(visible)
        self.menu_btn.setVisible(self._menu_visible)
        # When ▾ is gone, round the main button on both sides (same idea as Folder +).
        r = getattr(self, "_density", COMFORT).footer_radius
        if self._menu_visible:
            self.main_btn.setStyleSheet("")
        else:
            self.main_btn.setStyleSheet(
                f"QPushButton#RefreshMain {{"
                f" border: 2px solid #444444;"
                f" border-top-right-radius: {r}px;"
                f" border-bottom-right-radius: {r}px; }}"
                f"QPushButton#RefreshMain:hover {{ border: 2px solid #6b5a8e; }}"
                f"QPushButton#RefreshMain:pressed {{ border: 2px solid #b29ae7; }}"
            )

    def set_busy(self, busy: bool) -> None:
        """Spin the ▾ chip and disable main click while refreshing."""
        busy = bool(busy)
        self.main_btn.setEnabled(not busy)
        if hasattr(self.menu_btn, "set_busy"):
            self.menu_btn.set_busy(busy)

    def is_busy(self) -> bool:
        """True while the refresh spinner is active."""
        return bool(hasattr(self.menu_btn, "is_busy") and self.menu_btn.is_busy())

    def apply_density(self, dense: UiDensity) -> None:
        self._density = dense
        self.setStyleSheet(_refresh_style(dense))
        # Re-apply radius from intent (not isVisible — see __init__ note).
        self.set_menu_visible(getattr(self, "_menu_visible", True))
