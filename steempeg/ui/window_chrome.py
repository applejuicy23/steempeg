"""Custom main-window chrome.

Approach: keep the window fully NATIVE (all Win32 styles: frame, shadow, Aero
Snap, min/max animations) and only intercept WM_NCCALCSIZE so Windows stops
*painting* its title bar. We then draw our own SteempegTitleBar in the client
area and route drag / resize through WM_NCHITTEST. This is how VS Code / Windows
Terminal do frameless — unlike stripping WS_CAPTION, it preserves snap & animations.
"""
from __future__ import annotations

import os
import sys
from weakref import WeakSet

import ctypes
from ctypes import POINTER, cast, wintypes

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
    QVariantAnimation,
)
from PySide6.QtGui import QColor, QCursor, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from steempeg.ui.app_events import install_app_filter
from steempeg.ui.icon_utils import (
    app_logo_pixmap,
    apply_square_icon,
    chrome_icon_slot_size,
    configure_title_bar_brand_logo,
)
from steempeg.services.release_catalog import COLOR_VERSION_NEW
from steempeg.ui import design_tokens as tok
from steempeg.ui.icon_assets import (
    UPDATE_ARROWS_DEG_PER_TICK,
    UPDATE_ARROWS_TICK_MS,
    title_bar_dev_icons,
    title_bar_info_icons,
    title_bar_kofi_icons,
    title_bar_settings_icons,
    title_bar_update_pixmap,
)

_CONTROL_STRIP_WIDTH = 84

# Win32 constants
_GWL_STYLE = -16
_WS_CAPTION = 0x00C00000
_WS_THICKFRAME = 0x00040000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000
_WS_SYSMENU = 0x00080000

_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOZORDER = 0x0004
_SWP_FRAMECHANGED = 0x0020

_WM_NCCALCSIZE = 0x0083
_WM_NCHITTEST = 0x0084
_WM_NCLBUTTONDOWN = 0x00A1
_WM_SYSCOMMAND = 0x0112
_WM_SYSKEYDOWN = 0x0104
_VK_F4 = 0x73

_SC_CLOSE = 0xF060
_SC_MINIMIZE = 0xF020
_SC_MAXIMIZE = 0xF030
_SC_RESTORE = 0xF120

_SW_SHOWNORMAL = 1
_SW_SHOWMAXIMIZED = 3


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint),
        ("flags", ctypes.c_uint),
        ("showCmd", ctypes.c_uint),
        ("ptMinPosition", _POINT),
        ("ptMaxPosition", _POINT),
        ("rcNormalPosition", _RECT),
    ]


_SM_CXSIZEFRAME = 32
_SM_CXPADDEDBORDER = 92

_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_BORDER_COLOR = 34
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWCP_DONOTROUND = 1
_DWMWCP_ROUND = 2  # Win11 default app radius (VS Code / Explorer / Cursor)
_DWMWCP_ROUNDSMALL = 3
_DWMWA_COLOR_NONE = 0xFFFFFFFE  # removes the window border line entirely (Win11)

HTCLIENT = 1
HTCAPTION = 2
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [
        ("rgrc", _RECT * 3),
        ("lppos", ctypes.c_void_p),
    ]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


_TRAFFIC_DOT_PX = 13


# Track windows as their controls appear. topLevelWidgets() scans the entire
# widget registry, including hidden menus and tool windows, on every mouse move.
_chrome_windows = WeakSet()


class _TrafficLight(QPushButton):
    """macOS-style window control dot with a thin painted glyph (no Unicode junk).

    Hover look is painted here — never via ``setStyleSheet`` swaps. Swapping QSS
    on hover triggers HoverLeave; after a library/neo tab click Qt keeps
    ``WA_UnderMouse`` stuck elsewhere so HoverEnter never returns, and the
    glyph/color flash off immediately (poll + press looked "dead").
    """

    def __init__(self, color: str, hover_color: str, glyph: str = "close", parent=None):
        super().__init__(parent)
        self._base = color
        self._hover = hover_color
        # "close" | "minimize" | "maximize"
        self._glyph = glyph
        self._hovered = False
        self.setFixedSize(_TRAFFIC_DOT_PX, _TRAFFIC_DOT_PX)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # Hover* events still fire on an inactive top-level (enter/leave often do not
        # until the shell is clicked again — missing glyphs after Alt-Tab / restore).
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        # Without tracking, MouseMove never arrives until a press — after a sticky
        # library-tab UnderMouse, HoverEnter is skipped and glyphs stay blank.
        self.setMouseTracking(True)
        self.setText("")
        # Static chrome only — fill + glyph are drawn in paintEvent.
        r = max(1, _TRAFFIC_DOT_PX // 2)
        self.setStyleSheet(
            f"""
            QPushButton {{
                background-color: transparent;
                border: none;
                border-radius: {r}px;
                padding: 0;
                margin: 0;
            }}
            """
        )

    def _cursor_over_self(self) -> bool:
        try:
            return self.rect().contains(self.mapFromGlobal(QCursor.pos()))
        except RuntimeError:
            return False

    def _set_hovered(self, hovered: bool) -> None:
        hovered = bool(hovered)
        if self._hovered == hovered:
            return
        self._hovered = hovered
        try:
            # Keep Qt's UnderMouse bit aligned with what we paint — stops Leave
            # thrash from clearing the glyph while the cursor is still on the dot.
            self.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, hovered)
        except RuntimeError:
            pass
        self.update()

    def _apply_style(self) -> None:
        # Dialogs used to restyle these as QPushButtons. Discs are painted now.
        self.update()

    def _sync_hover_from_cursor(self) -> None:
        self._set_hovered(self._cursor_over_self())

    def event(self, event):  # noqa: N802
        et = event.type()
        if et == QEvent.Type.HoverEnter:
            self._set_hovered(True)
        elif et == QEvent.Type.HoverLeave:
            # Spurious Leave after QSS/layout/tab click — trust geometry.
            self._set_hovered(self._cursor_over_self())
        elif et in (QEvent.Type.HoverMove, QEvent.Type.MouseMove):
            self._sync_hover_from_cursor()
        return super().event(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._set_hovered(True)
        super().mousePressEvent(event)

    def enterEvent(self, event):  # noqa: N802
        self._set_hovered(True)
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._set_hovered(self._cursor_over_self())
        super().leaveEvent(event)

    def hideEvent(self, event):
        # Hide/park (portable sheets) often skips leaveEvent → glyph stuck on next open.
        self._set_hovered(False)
        super().hideEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        _chrome_windows.add(self.window())
        # Park/unpark + minimize restore: underMouse/enter can lie — sync from cursor
        # after the widget is mapped (leaveEvent may have been skipped too).
        QTimer.singleShot(0, self._sync_hover_from_cursor)

    def paintEvent(self, event):
        # Skip QPushButton chrome — we own the disc + glyph.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._hover if self._hovered else self._base))
        # Fill the hitbox — inset on 13px discs used to read a size smaller.
        painter.drawEllipse(QRectF(0.25, 0.25, self.width() - 0.5, self.height() - 0.5))

        if not self._hovered:
            painter.end()
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        if self._glyph == "close":
            color = QColor(35, 14, 12, 200)
        elif self._glyph == "minimize":
            color = QColor(50, 36, 6, 200)
        else:
            color = QColor(10, 42, 16, 200)

        pen = QPen(color)
        pen.setWidthF(1.0)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        # Close / minimize stay near the rim; maximize glyphs sit smaller in the center.
        inset = max(3.0, self.width() * 0.25)
        left = inset
        right = self.width() - inset
        top = inset
        bottom = self.height() - inset

        if self._glyph == "close":
            painter.drawLine(QPointF(left, top), QPointF(right, bottom))
            painter.drawLine(QPointF(right, top), QPointF(left, bottom))
        elif self._glyph == "minimize":
            painter.drawLine(QPointF(left, cy), QPointF(right, cy))
        elif self._glyph == "restore":
            # Two offset squares; group bbox centered on (cx, cy).
            s = max(3.0, self.width() * 0.22)
            gap = 2.0
            group = s + gap
            ox = cx - group / 2.0
            oy = cy - group / 2.0
            back = QRectF(ox + gap, oy, s, s)
            front = QRectF(ox, oy + gap, s, s)
            painter.drawRect(back)
            painter.fillRect(
                QRectF(front.left() + 0.5, front.top() + 0.5, s - 1.0, s - 1.0),
                QColor(self._hover),
            )
            painter.drawRect(front)
        else:
            # True geometric center: path midpoint == widget midpoint. No optical nudge.
            side = max(5.0, self.width() * 0.38)
            painter.drawRect(QRectF(cx - side / 2.0, cy - side / 2.0, side, side))

        painter.end()


class _TitleBarUpdateButton(QPushButton):
    """Portable title-bar Updates control — ``update.png`` in a circle.

    Spins continuously (clockwise) while hovered, pressed, or marked busy
    (Update Center open). Spin is not a CSS trick — the pixmap is rotated in
    ``paintEvent``.
    """

    _TICK_MS = UPDATE_ARROWS_TICK_MS
    _DEG_PER_TICK = UPDATE_ARROWS_DEG_PER_TICK

    def __init__(self, *, hit_px: int, icon_px: int, parent=None):
        super().__init__(parent)
        self.setObjectName("TitleBarCheckUpdates")
        self.setFlat(True)
        self.setFixedSize(hit_px, hit_px)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip("Check for updates")
        self._hit_r = hit_px // 2
        self._angle = 0.0
        self._busy = False
        self._icon_px = icon_px
        self._pixmap_dpr = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._on_tick)

    def set_busy(self, busy: bool) -> None:
        """Keep spinning while Update Center / check is in flight."""
        self._busy = bool(busy)
        self._sync_spin()
        self.update()

    def clear_hover_spin(self) -> None:
        """After a modal eats Leave — re-evaluate spin without underMouse stuck."""
        self.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
        self._sync_spin()

    def _wants_spin(self) -> bool:
        return bool(self._busy or self.isDown() or self.underMouse())

    def _sync_spin(self) -> None:
        if self._wants_spin():
            if not self._timer.isActive():
                self._timer.start()
            return
        if self._timer.isActive():
            self._timer.stop()
        if self._angle != 0.0:
            self._angle = 0.0
            self.update()

    def _on_tick(self) -> None:
        if not self._wants_spin():
            self._sync_spin()
            return
        self._angle = (self._angle + self._DEG_PER_TICK) % 360.0
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        self._sync_spin()

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._sync_spin()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        super().mousePressEvent(event)
        self._sync_spin()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        self._sync_spin()

    def paintEvent(self, event) -> None:  # noqa: N802
        dpr = self.devicePixelRatioF()
        if self._pixmap_dpr != dpr:
            self._idle_pix = title_bar_update_pixmap("#b8b8b8", self._icon_px, dpr=dpr)
            self._hot_pix = title_bar_update_pixmap("#e8e8e8", self._icon_px, dpr=dpr)
            self._pixmap_dpr = dpr
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        hot = bool(self._busy or self.isDown() or self.underMouse())
        if hot:
            alpha = 31 if (self.isDown() or self._busy) else 20
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, alpha))
            painter.drawEllipse(0, 0, self.width() - 1, self.height() - 1)
        pix = self._hot_pix if hot else self._idle_pix
        if pix.isNull():
            painter.end()
            return
        # Rotate around widget + glyph center (float offsets; no int truncation).
        cx = self.width() * 0.5
        cy = self.height() * 0.5
        dpr = max(float(pix.devicePixelRatio()), 1.0)
        logical_w = pix.width() / dpr
        logical_h = pix.height() / dpr
        painter.translate(cx, cy)
        painter.rotate(self._angle)
        painter.drawPixmap(QPointF(-logical_w * 0.5, -logical_h * 0.5), pix)
        painter.end()


# Geometry-driven traffic-light hover (no Enter) — Qt still applies the stuck
# tab's Arrow; we push a hand override while a light is hot under the cursor.
_traffic_hand_override = False


def _sync_traffic_light_hand_cursor(want_hand: bool) -> None:
    """Force PointingHand while a traffic light is geometry-hovered."""
    global _traffic_hand_override
    app = QApplication.instance()
    if app is None:
        return
    try:
        if want_hand:
            if _traffic_hand_override and app.overrideCursor() is not None:
                return
            # Flag can be stale after force_app_cursor_resync clears the stack.
            if _traffic_hand_override and app.overrideCursor() is None:
                _traffic_hand_override = False
            if not _traffic_hand_override:
                app.setOverrideCursor(Qt.CursorShape.PointingHandCursor)
                _traffic_hand_override = True
            return
        if _traffic_hand_override:
            if app.overrideCursor() is not None:
                app.restoreOverrideCursor()
            _traffic_hand_override = False
    except RuntimeError:
        _traffic_hand_override = False


def force_app_cursor_resync() -> None:
    """Clear a stuck PointingHand left by a closed modal (chooser / About / sheets).

    Qt often keeps the last dialog widget's cursor until the mouse moves. Push
    Arrow onto the override stack and pop it so the widget under the pointer is
    re-queried; nudge ``QCursor.setPos`` for Windows. Also strip cursors from
    the widget chain under the pointer (destroyed dialog buttons leave ghosts).
    """
    global _traffic_hand_override
    app = QApplication.instance()
    if app is None:
        return
    try:
        while app.overrideCursor() is not None:
            app.restoreOverrideCursor()
        _traffic_hand_override = False
        # Widget under the pointer may still be a dying modal button with
        # PointingHand — clear the whole parent chain before the Arrow nudge.
        under = app.widgetAt(QCursor.pos())
        walk = under
        while walk is not None:
            try:
                # Don't strip the traffic-light hand — re-apply after unset chain.
                if not isinstance(walk, _TrafficLight):
                    walk.unsetCursor()
            except RuntimeError:
                break
            walk = walk.parentWidget()
        app.setOverrideCursor(Qt.CursorShape.ArrowCursor)
        app.restoreOverrideCursor()
        for w in app.topLevelWidgets():
            try:
                # Don't wipe intentional caption arrows — only clear if the
                # window itself somehow inherited a hand from a child.
                if w.cursor().shape() == Qt.CursorShape.PointingHandCursor:
                    w.unsetCursor()
            except RuntimeError:
                pass
        # Restore hand on any traffic light (unsetCursor may have hit parents only,
        # but tab-click paths still expect these buttons to own PointingHand).
        for w in app.topLevelWidgets():
            for tb in _title_bars_for_window(w):
                for attr in ("btn_close", "btn_minimize", "btn_maximize"):
                    btn = getattr(tb, attr, None)
                    if btn is None:
                        continue
                    try:
                        btn.setCursor(Qt.CursorShape.PointingHandCursor)
                    except RuntimeError:
                        pass
            # Library Chrome tabs are QFrame (not QAbstractButton) — same hand.
            try:
                from steempeg.ui.library.library_tab import LibraryTabWidget

                for tab in w.findChildren(LibraryTabWidget):
                    try:
                        tab.setCursor(Qt.CursorShape.PointingHandCursor)
                    except RuntimeError:
                        pass
            except Exception:
                pass
        pos = QCursor.pos()
        QCursor.setPos(pos)
        # Re-query after the nudge; if still a hand, force Arrow for one frame.
        under2 = app.widgetAt(QCursor.pos())
        if under2 is not None:
            try:
                shape = under2.cursor().shape()
            except RuntimeError:
                shape = Qt.CursorShape.ArrowCursor
            # Keep intentional hands: buttons, traffic lights, library Chrome tabs.
            keep_hand = isinstance(under2, QAbstractButton) or isinstance(
                under2, _TrafficLight
            )
            if not keep_hand:
                try:
                    from steempeg.ui.library.library_tab import LibraryTabWidget

                    keep_hand = isinstance(under2, LibraryTabWidget)
                except Exception:
                    keep_hand = False
            if shape == Qt.CursorShape.PointingHandCursor and not keep_hand:
                app.setOverrideCursor(Qt.CursorShape.ArrowCursor)
                app.restoreOverrideCursor()
        # Geometry hover may still need the hand override (sticky tab UnderMouse).
        refresh_traffic_lights_under_cursor_all()
        # unsetCursor() above strips SizeHor/Ver from splitter handles — put them back.
        try:
            from steempeg.ui.portable_splitter_reveal import restore_shell_splitter_cursors

            restore_shell_splitter_cursors()
        except Exception:
            pass
    except RuntimeError:
        _traffic_hand_override = False


class _TitleBarScaleBadge(QLabel):
    """Paint a single smooth outline at fractional display scales."""

    def paintEvent(self, event):  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(255, 255, 255, 38), 1.0))
        painter.setBrush(QColor(255, 255, 255, 18))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 4.5, 4.5)
        painter.end()
        super().paintEvent(event)


_TITLE_GLYPH_PX = 16
_TITLE_HIT_PX = 22
_TITLE_DIVIDER_GAP = 6


class _TitleBarIconButton(QPushButton):
    """Keep the glyph centered in the hover circle across Qt styles and DPI."""

    def __init__(self, *, glyph_offset=(0.0, 0.0)):
        super().__init__()
        self._glyph_offset = QPointF(*glyph_offset)

    def paintEvent(self, event):  # noqa: N802
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.icon = QIcon()
        icon = self.icon()
        painter = QPainter(self)
        self.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
        if not icon.isNull():
            mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
            sample_dpr = max(2.0, float(self.devicePixelRatioF() or 1.0))
            pixmap = icon.pixmap(option.iconSize, sample_dpr, mode)
            center = QRectF(self.rect()).center() + self._glyph_offset
            target = QRectF(0, 0, option.iconSize.width(), option.iconSize.height())
            target.moveCenter(center)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
        painter.end()


class TitleBarSessionButton(_TitleBarIconButton):
    """The Save Session glyph and its status occupy the same title-bar slot."""

    def __init__(self, parent):
        super().__init__()
        from steempeg.ui.icon_assets import title_bar_session_icons

        session_glyph_px = 14
        self.setParent(parent)
        self.setObjectName("TitleBarSession")
        self._icon_idle, self._icon_hot = title_bar_session_icons(session_glyph_px)
        self.setIcon(self._icon_idle)
        self.setIconSize(QSize(session_glyph_px, session_glyph_px))
        self.setFixedSize(_TITLE_HIT_PX, _TITLE_HIT_PX)
        self.setFlat(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("Session saves")
        self._status_text = ""
        self._status_color = QColor()
        self.pressed.connect(self._dismiss_status_tip)

    def set_session_status(self, text, color):
        previous = self._status_text
        self._status_text = text
        self.setAccessibleDescription(text)
        self._status_color = QColor(color)
        self.update()
        if self.underMouse() and QToolTip.isVisible() and QToolTip.text() == previous:
            self._show_status_tip()

    def _show_status_tip(self):
        if self._status_text:
            point = self.mapToGlobal(QPoint(0, self.height()))
            QToolTip.showText(point, self._status_text, self, self.rect())

    def _dismiss_status_tip(self):
        if QToolTip.text() == self._status_text:
            QToolTip.hideText()

    def enterEvent(self, event):  # noqa: N802
        self.setIcon(self._icon_hot)
        super().enterEvent(event)
        self._show_status_tip()

    def leaveEvent(self, event):  # noqa: N802
        self._dismiss_status_tip()
        self.setIcon(self._icon_idle)
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        self.setIcon(self._icon_hot)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        super().mouseReleaseEvent(event)
        self.setIcon(self._icon_hot if self.underMouse() else self._icon_idle)

    def hideEvent(self, event):  # noqa: N802
        self._dismiss_status_tip()
        self.setIcon(self._icon_idle)
        super().hideEvent(event)

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        if not self._status_color.isValid():
            return
        corner = QPointF(
            (self.width() + self.iconSize().width()) / 2 - 1,
            (self.height() - self.iconSize().height()) / 2 + 1,
        )
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(20, 20, 20, 220), 1))
        painter.setBrush(self._status_color)
        painter.drawEllipse(corner, 2.5, 2.5)
        painter.end()


class _ReleaseNoticeBell(QPushButton):
    def __init__(self, icon, icon_px: int, hit_px: int):
        super().__init__()
        self._bell_icon = icon
        self._icon_px = icon_px
        self._unread = False
        self._tilt = QVariantAnimation(self)
        self._tilt.setStartValue(0.0)
        self._tilt.setEndValue(-17.0)
        self._tilt.setDuration(135)
        self._tilt.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._tilt.valueChanged.connect(lambda _angle: self.update())
        self.setObjectName("TitleBarReleaseNotices")
        self.setFixedSize(hit_px, hit_px)
        self.setFlat(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Announcements")
        self.setAccessibleName("Announcements")

    def set_unread(self, count: int, *, important: bool) -> None:
        self._unread = count > 0
        label = f"Announcements · {count} unread" if count else "Announcements"
        if important:
            label += " · Important notice"
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.update()

    def set_panel_open(self, opened: bool) -> None:
        direction = (
            QVariantAnimation.Direction.Forward if opened else QVariantAnimation.Direction.Backward
        )
        self._tilt.setDirection(direction)
        if self._tilt.state() != QVariantAnimation.State.Running:
            self._tilt.start()

    def paintEvent(self, event):  # noqa: N802
        from steempeg.ui.pro_appearance import accent_qcolor, visible_accent

        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        center = QPointF(self.width() / 2, self.height() / 2)
        painter.save()
        painter.translate(center)
        painter.rotate(float(self._tilt.currentValue()))
        side = self._icon_px
        sample_dpr = max(2.0, float(self.devicePixelRatioF() or 1.0))
        pixmap = self._bell_icon.pixmap(QSize(side, side), sample_dpr)
        if not pixmap.isNull():
            target = QRectF(-side / 2.0, -side / 2.0, float(side), float(side))
            painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
        painter.restore()
        if self._unread:
            background = QColor(self.parentWidget()._bar_bg)
            dot = visible_accent(accent_qcolor(QColor("#b29ae7")), background, minimum=3.0)
            painter.setBrush(dot)
            painter.setPen(QPen(background, 1.25))
            painter.drawEllipse(QPointF(self.width() - 4.5, 4.5), 3.5, 3.5)
        painter.end()


class _WindowsTitleDragFilter(QObject):
    """Keep caption clicks in Qt. Start a native move only after a drag."""

    def __init__(self, bar, window, *, can_press=None, start_move=None):
        super().__init__(bar)
        self._window = window
        self._can_press = can_press
        self._start_move = start_move
        self._pressed_at: QPoint | None = None
        bar.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress:
            self._pressed_at = None
            if event.button() != Qt.MouseButton.LeftButton:
                return False
            if self._can_press is not None and not self._can_press(event.position().toPoint()):
                return False
            self._pressed_at = event.globalPosition().toPoint()
            event.accept()
            return True
        if kind in (
            QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
            QEvent.Type.UngrabMouse, QEvent.Type.Hide, QEvent.Type.WindowDeactivate,
        ):
            self._pressed_at = None
            return False
        if kind != QEvent.Type.MouseMove or self._pressed_at is None:
            return False
        if not event.buttons() & Qt.MouseButton.LeftButton:
            self._pressed_at = None
            return False
        distance = (event.globalPosition().toPoint() - self._pressed_at).manhattanLength()
        if distance < QApplication.startDragDistance():
            return False

        self._pressed_at = None
        if self._start_move is not None and self._start_move():
            return True
        handle = self._window.windowHandle()
        if handle is not None:
            handle.startSystemMove()
        return True


def install_windows_title_drag(bar, window, *, can_press=None, start_move=None) -> None:
    if sys.platform == "win32":
        bar._windows_title_drag = _WindowsTitleDragFilter(
            bar, window, can_press=can_press, start_move=start_move,
        )


class SteempegTitleBar(QWidget):
    """Top chrome: branding left, window controls right (Windows order)."""

    close_requested = Signal()
    minimize_requested = Signal()
    maximize_requested = Signal()
    about_requested = Signal()
    settings_requested = Signal()
    check_updates_requested = Signal()
    dev_requested = Signal()
    kofi_requested = Signal()
    whats_new_requested = Signal()
    help_requested = Signal()
    update_available_clicked = Signal()
    hide_update_available_requested = Signal()

    def __init__(self, window: QWidget, *, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        self._window = window
        install_windows_title_drag(
            self, window, can_press=self._can_drag_caption,
            start_move=self._start_windows_caption_move,
        )
        self.setObjectName("SteempegTitleBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # So HoverMove reaches the bar even when a child missed Enter after a tab click.
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self.setFixedHeight(tok.TITLE_BAR_HEIGHT)
        # Caption drag area must stay arrow; only the shell tools use hand.
        self.setCursor(Qt.CursorShape.ArrowCursor)

        bar_h = tok.TITLE_BAR_HEIGHT
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 0, 12, 0)
        root.setSpacing(0)

        # Square slot only — a 16×bar_h label stretches/clips the logo on short HD bars.
        icon_lbl = QLabel()
        icon_lbl.setObjectName("SteempegBrandLogo")
        if configure_title_bar_brand_logo(icon_lbl, bar_height=bar_h):
            icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            root.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
            root.addSpacing(7)
        else:
            icon_lbl.deleteLater()

        title_lbl = QLabel(title)
        title_lbl.setObjectName("TitleBarTitle")
        font = QFont()
        font.setFamilies(["Cascadia UI", "Segoe UI Variable", "Segoe UI"])
        font.setPointSize(tok.FONT_TITLE_SIZE)
        font.setWeight(QFont.Weight.DemiBold)
        title_lbl.setFont(font)
        title_lbl.setFixedHeight(bar_h)
        title_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        title_lbl.setContentsMargins(0, 0, 0, 2)
        title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        root.addWidget(title_lbl)
        self._title_lbl = title_lbl

        # PRO chip between name and vXX — wrap + margins so a hidden badge
        # does not leave a permanent gap before the version.
        from steempeg.ui.widgets.pro_badge import ProBadge

        self._pro_badge = ProBadge(size="title", parent=self)
        self._pro_wrap = QWidget(self)
        self._pro_wrap.setObjectName("TitleBarProWrap")
        self._pro_wrap.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        pro_lay = QHBoxLayout(self._pro_wrap)
        pro_lay.setContentsMargins(6, 0, 5, 0)
        pro_lay.setSpacing(0)
        pro_lay.addWidget(self._pro_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self._pro_wrap.hide()
        root.addWidget(self._pro_wrap, 0, Qt.AlignmentFlag.AlignVCenter)

        if subtitle:
            sub_lbl = QLabel(subtitle)
            sub_lbl.setObjectName("TitleBarSubtitle")
            sub_font = QFont(font)
            sub_font.setWeight(QFont.Weight.Normal)
            sub_font.setPointSize(tok.FONT_SUBTITLE_SIZE)
            sub_lbl.setFont(sub_font)
            sub_lbl.setFixedHeight(bar_h)
            sub_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            sub_lbl.setContentsMargins(0, 0, 0, 2)
            sub_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            root.addWidget(sub_lbl)
            self._subtitle_lbl = sub_lbl
        else:
            self._subtitle_lbl = None

        # Portable shell tools: (i) near version | Settings + Check for updates.
        # Hidden until ``set_shell_tools_visible(True)`` from the portable theatre path.
        _icon_px = _TITLE_GLYPH_PX
        _hit_px = _TITLE_HIT_PX
        _hit_r = _hit_px // 2

        def _shell_icon_btn(object_name: str, idle: QIcon, tooltip: str, *, glyph_offset=(0.0, 0.0)) -> QPushButton:
            btn = _TitleBarIconButton(glyph_offset=glyph_offset)
            btn.setObjectName(object_name)
            btn.setIcon(idle)
            btn.setIconSize(QSize(_icon_px, _icon_px))
            btn.setFixedSize(_hit_px, _hit_px)
            btn.setFlat(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setToolTip(tooltip)
            btn.installEventFilter(self)
            return btn

        self._about_info_icon_idle, self._about_info_icon_hot = title_bar_info_icons(_icon_px)
        self.btn_about_info = _shell_icon_btn(
            "TitleBarAboutInfo", self._about_info_icon_idle, "About"
        )
        self.btn_about_info.clicked.connect(self.about_requested.emit)

        self._settings_icon_idle, self._settings_icon_hot = title_bar_settings_icons(_icon_px)
        self.btn_title_settings = _shell_icon_btn(
            "TitleBarSettings", self._settings_icon_idle, "Settings"
        )
        self.btn_title_settings.clicked.connect(self.settings_requested.emit)

        self.btn_check_updates = _TitleBarUpdateButton(hit_px=_hit_px, icon_px=_icon_px)
        self.btn_check_updates.clicked.connect(self.check_updates_requested.emit)

        divider = QFrame()
        divider.setObjectName("TitleBarShellDivider")
        divider.setFrameShape(QFrame.Shape.NoFrame)
        divider.setFixedWidth(1)
        divider.setFixedHeight(14)
        divider.setStyleSheet("background-color: #555555; border: none;")
        divider.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        shell_tools = QWidget()
        shell_tools.setObjectName("TitleBarShellTools")
        shell_tools.setFixedHeight(bar_h)
        shell_tools_lay = QHBoxLayout(shell_tools)
        shell_tools_lay.setContentsMargins(0, 0, 0, 0)
        shell_tools_lay.setSpacing(0)
        # Sit (i) tight against vXX.X — was a wide gap with old spacing + subtitle pad.
        shell_tools_lay.addSpacing(2)
        shell_tools_lay.addWidget(
            self.btn_about_info, 0, Qt.AlignmentFlag.AlignVCenter
        )
        shell_tools_lay.addSpacing(_TITLE_DIVIDER_GAP)
        shell_tools_lay.addWidget(divider, 0, Qt.AlignmentFlag.AlignVCenter)
        shell_tools_lay.addSpacing(_TITLE_DIVIDER_GAP)
        shell_tools_lay.addWidget(
            self.btn_title_settings, 0, Qt.AlignmentFlag.AlignVCenter
        )
        shell_tools_lay.addSpacing(4)
        shell_tools_lay.addWidget(
            self.btn_check_updates, 0, Qt.AlignmentFlag.AlignVCenter
        )
        self._shell_tools = shell_tools
        self._shell_hit_radius = _hit_r
        shell_tools.hide()
        root.addWidget(shell_tools)

        # Compact Health-style plaque; hidden until a silent check finds a newer release.
        # Chip opens Update Center; checkbox permanently dismisses the plaque only.
        from steempeg.ui.widgets.steempeg_check import SteempegCheckBox

        self._update_available_plaque = QWidget()
        self._update_available_plaque.setObjectName("TitleBarUpdateAvailablePlaque")
        self._update_available_plaque.setFixedHeight(22)
        plaque_lay = QHBoxLayout(self._update_available_plaque)
        plaque_lay.setContentsMargins(0, 0, 0, 0)
        plaque_lay.setSpacing(6)

        self.btn_update_available = QPushButton("Update Available")
        self.btn_update_available.setObjectName("TitleBarUpdateAvailable")
        self.btn_update_available.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update_available.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_update_available.setFixedHeight(20)
        self.btn_update_available.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        self.btn_update_available.clicked.connect(self.update_available_clicked.emit)

        self.chk_never_show_update_available = SteempegCheckBox(
            "Never show again",
            font_size=10,
            label_color=COLOR_VERSION_NEW,
        )
        self.chk_never_show_update_available.setObjectName(
            "TitleBarNeverShowUpdateAvailable"
        )
        self.chk_never_show_update_available.setFixedHeight(20)
        self.chk_never_show_update_available.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.chk_never_show_update_available.setToolTip(
            "Hide the Update Available badge permanently. "
            "Check for updates and Update Center still work."
        )
        self.chk_never_show_update_available.toggled.connect(
            self._on_never_show_update_available_toggled
        )

        plaque_lay.addWidget(self.btn_update_available, 0, Qt.AlignmentFlag.AlignVCenter)
        plaque_lay.addWidget(
            self.chk_never_show_update_available, 0, Qt.AlignmentFlag.AlignVCenter
        )
        # Rare action — only reveal while the cursor is over the title bar.
        self.chk_never_show_update_available.hide()
        self._update_available_plaque.hide()
        root.addSpacing(8)
        root.addWidget(self._update_available_plaque, 0, Qt.AlignmentFlag.AlignVCenter)

        root.addStretch(1)

        from steempeg.ui.settings_layouts import stroke_svg_icon

        title_actions = QHBoxLayout()
        title_actions.setSpacing(4)
        self._kofi_icon_idle, self._kofi_icon_hot = title_bar_kofi_icons(_icon_px)
        self.btn_title_kofi = _shell_icon_btn(
            "TitleBarKofi", self._kofi_icon_idle, "Support on Ko-fi", glyph_offset=(0.5, 0.5)
        )
        self.btn_title_kofi.clicked.connect(self.kofi_requested.emit)

        notice_ink = "#cccccc"
        self.btn_release_notices = _ReleaseNoticeBell(
            stroke_svg_icon("settings_tab_notifications.svg", notice_ink, _icon_px),
            _icon_px, _hit_px,
        )

        self._release_help_icons = []
        release_icon_px = 18
        for object_name, asset, label, requested, hover_ink in (
            ("TitleBarWhatsNew", "title_whats_new.svg", "What's New", self.whats_new_requested, notice_ink),
            ("TitleBarHelp", "title_help.svg", "Help", self.help_requested, "#ffffff"),
        ):
            idle = stroke_svg_icon(asset, notice_ink, release_icon_px)
            hot = stroke_svg_icon(asset, hover_ink, release_icon_px)
            button = _shell_icon_btn(object_name, idle, label)
            button.setIconSize(QSize(release_icon_px, release_icon_px))
            button.setAccessibleName(label)
            button.clicked.connect(requested.emit)
            self._release_help_icons.append((button, idle, hot))

        self._dev_icon_idle, self._dev_icon_hot = title_bar_dev_icons(_icon_px)
        self.btn_title_dev = _shell_icon_btn(
            "TitleBarDev", self._dev_icon_idle, "Developer Tools"
        )
        self.btn_title_dev.clicked.connect(self.dev_requested.emit)
        self.btn_title_dev.hide()
        whats_new, help_button = (entry[0] for entry in self._release_help_icons)
        for button in (whats_new, self.btn_release_notices, help_button, self.btn_title_kofi, self.btn_title_dev):
            title_actions.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.workspace_actions = QHBoxLayout()
        self.workspace_actions.setContentsMargins(0, 0, 0, 0)
        self.workspace_actions.setSpacing(_TITLE_DIVIDER_GAP)
        title_actions.addLayout(self.workspace_actions)
        app = QApplication.instance()
        native_scale = getattr(app, "native_interface_scale", None)
        scale_controller = native_scale or getattr(app, "timeline_interface_scale", None)
        if scale_controller is not None:
            self._scale_badge = _TitleBarScaleBadge()
            self._scale_badge.setObjectName("TitleBarScale")
            self._scale_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label = (
                "Qt Live · Whole interface" if native_scale
                else "Manual scale · Player and render controls"
            )
            self._scale_badge.setAccessibleName(label)
            self._scale_badge.setToolTip(f"{label} · Ctrl + / Ctrl −")
            title_actions.addWidget(self._scale_badge, 0, Qt.AlignmentFlag.AlignVCenter)
            scale_controller.changed.connect(self._update_scale_badge)
            if hasattr(scale_controller, "shortcuts_enabled_changed"):
                scale_controller.shortcuts_enabled_changed.connect(
                    self._on_scale_shortcuts_toggled
                )
            self._scale_badge.setVisible(bool(getattr(scale_controller, "shortcuts_enabled", True)))
            self._update_scale_badge(scale_controller.scale)
        root.addLayout(title_actions)

        traffic_divider = QFrame()
        traffic_divider.setObjectName("TitleBarShellDivider")
        traffic_divider.setFrameShape(QFrame.Shape.NoFrame)
        traffic_divider.setFixedWidth(1)
        traffic_divider.setFixedHeight(14)
        traffic_divider.setStyleSheet("background-color: #555555; border: none;")
        traffic_divider.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # Left 6 matches glyph→stick air (Dev hitbox is 22 with a 16px icon).
        # Right needs more: the orange dot is a solid 13px widget with no inset.
        root.addSpacing(_TITLE_DIVIDER_GAP)
        root.addWidget(traffic_divider, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addSpacing(12)

        controls = QHBoxLayout()
        # Gap ≈ diameter of the dots — airier than packing them on Windows DPI.
        controls.setSpacing(12)
        self.btn_minimize = _TrafficLight(tok.TRAFFIC_MINIMIZE, tok.TRAFFIC_MINIMIZE_HOVER, "minimize")
        self.btn_maximize = _TrafficLight(tok.TRAFFIC_MAXIMIZE, tok.TRAFFIC_MAXIMIZE_HOVER, "maximize")
        self.btn_close = _TrafficLight(tok.TRAFFIC_CLOSE, tok.TRAFFIC_CLOSE_HOVER, "close")
        controls.addWidget(self.btn_minimize, 0, Qt.AlignmentFlag.AlignVCenter)
        controls.addWidget(self.btn_maximize, 0, Qt.AlignmentFlag.AlignVCenter)
        controls.addWidget(self.btn_close, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(controls)

        self.btn_close.clicked.connect(self.close_requested.emit)
        self.btn_minimize.clicked.connect(self.minimize_requested.emit)
        self.btn_maximize.clicked.connect(self.maximize_requested.emit)

        self._apply_bar_style(tok.BG_TITLE_BAR)
        self.set_update_available(False)

        # Poll hover from cursor — do not rely on Enter/MouseMove. After a library
        # tab click Qt can leave UnderMouse stuck elsewhere, and Win resize grips
        # sit above the shell and eat hover over the top of the dots.
        self._lights_poll = QTimer(self)
        self._lights_poll.setInterval(32)
        self._lights_poll.timeout.connect(self._poll_traffic_light_hover)
        self._lights_poll.start()
        self._window.installEventFilter(self)
        self.sync_window_state()

    def _poll_traffic_light_hover(self) -> None:
        win = self._window
        if win is None:
            return
        try:
            if not win.isVisible() or win.isMinimized():
                return
        except RuntimeError:
            return
        # Modal windows can take the mouse without delivering Leave to the bar.
        self._sync_never_show_update_available_hover()
        # Scan all chrome windows — a dialog light's hand must not be cleared
        # by a main-window-only poll while Render Settings / Settings is open.
        refresh_traffic_lights_under_cursor_all()

    def eventFilter(self, watched, event):
        if watched is self._window and event.type() in (
            QEvent.Type.Resize, QEvent.Type.Move,
            QEvent.Type.WindowStateChange, QEvent.Type.Show,
        ):
            self.sync_window_state()
        pairs = (
            *getattr(self, "_release_help_icons", ()),
            (
                getattr(self, "btn_about_info", None),
                getattr(self, "_about_info_icon_idle", None),
                getattr(self, "_about_info_icon_hot", None),
            ),
            (
                getattr(self, "btn_title_settings", None),
                getattr(self, "_settings_icon_idle", None),
                getattr(self, "_settings_icon_hot", None),
            ),
            (
                getattr(self, "btn_title_dev", None),
                getattr(self, "_dev_icon_idle", None),
                getattr(self, "_dev_icon_hot", None),
            ),
            (
                getattr(self, "btn_title_kofi", None),
                getattr(self, "_kofi_icon_idle", None),
                getattr(self, "_kofi_icon_hot", None),
            ),
        )
        for btn, idle, hot in pairs:
            if btn is None or watched is not btn or idle is None or hot is None:
                continue
            et = event.type()
            if et in (QEvent.Type.Enter, QEvent.Type.MouseButtonPress):
                btn.setIcon(hot)
            elif et == QEvent.Type.Leave:
                btn.setIcon(idle)
            elif et == QEvent.Type.MouseButtonRelease:
                btn.setIcon(hot if btn.underMouse() else idle)
            break
        return super().eventFilter(watched, event)

    def clear_shell_tool_hover(self) -> None:
        """Reset About/Settings hot icon + cursor after a modal eats Leave events.

        Closing a frameless modal often leaves Qt stuck on that dialog's last
        cursor (PointingHand from Close / logo) until the mouse moves — even
        over empty chrome. Force a cursor resync after clearing hover/press.
        """
        pairs = (
            *((button, idle) for button, idle, _ in self._release_help_icons),
            (
                getattr(self, "btn_about_info", None),
                getattr(self, "_about_info_icon_idle", None),
            ),
            (
                getattr(self, "btn_title_settings", None),
                getattr(self, "_settings_icon_idle", None),
            ),
            (
                getattr(self, "btn_title_dev", None),
                getattr(self, "_dev_icon_idle", None),
            ),
            (
                getattr(self, "btn_title_kofi", None),
                getattr(self, "_kofi_icon_idle", None),
            ),
        )
        for btn, idle in pairs:
            if btn is None:
                continue
            try:
                if idle is not None:
                    btn.setIcon(idle)
                btn.setDown(False)
                btn.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                QApplication.sendEvent(btn, QEvent(QEvent.Type.Leave))
                btn.unsetCursor()
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
            except RuntimeError:
                pass
        for name in ("btn_check_updates", "btn_update_available"):
            btn = getattr(self, name, None)
            if btn is None:
                continue
            try:
                if hasattr(btn, "clear_hover_spin"):
                    btn.clear_hover_spin()
                btn.setDown(False)
                btn.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                QApplication.sendEvent(btn, QEvent(QEvent.Type.Leave))
                btn.unsetCursor()
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
            except RuntimeError:
                pass
        try:
            self.unsetCursor()
            parent = self.window()
            if parent is not None:
                parent.unsetCursor()
        except RuntimeError:
            pass
        # Drop any leftover override cursors from modal open.
        app = QApplication.instance()
        if app is not None:
            while app.overrideCursor() is not None:
                app.restoreOverrideCursor()

        # Immediate + deferred nudge: modal teardown finishes on the next tick.
        force_app_cursor_resync()
        QTimer.singleShot(0, force_app_cursor_resync)

    def _title_bar_press_is_interactive(self, pos: QPoint) -> bool:
        hit = self.childAt(pos)
        while hit is not None and hit is not self:
            if isinstance(hit, QAbstractButton):
                return True
            hit = hit.parentWidget()
        # childAt misses the dots when a resize grip or a stuck mouse receiver
        # is what Qt hit-tests. The discs still occupy this rectangle — a press
        # here must not start a caption drag (the app filter clicks the dot).
        try:
            global_pos = self.mapToGlobal(pos)
        except RuntimeError:
            return False
        for attr in ("btn_close", "btn_minimize", "btn_maximize"):
            btn = getattr(self, attr, None)
            if not isinstance(btn, _TrafficLight):
                continue
            try:
                if btn.isVisible() and btn.rect().contains(btn.mapFromGlobal(global_pos)):
                    return True
            except RuntimeError:
                continue
        return False

    def _can_drag_caption(self, pos: QPoint) -> bool:
        return not self._title_bar_press_is_interactive(pos)

    def _start_windows_caption_move(self) -> bool:
        try:
            hwnd = int(self._window.winId())
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.SendMessageW(hwnd, _WM_NCLBUTTONDOWN, HTCAPTION, 0)
            return True
        except (AttributeError, OSError, RuntimeError):
            return False

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        if self._title_bar_press_is_interactive(pos):
            super().mousePressEvent(event)
            return

        if sys.platform == "win32":
            super().mousePressEvent(event)
            return

        # Linux xcb/XWayland: manual move via the shell filter (no startSystemMove —
        # it warps the cursor to the last edge-resize grab point).
        if _linux_prefer_manual_resize():
            filt = getattr(self._window, "_linux_edge_resize_filter", None)
            if filt is not None and hasattr(filt, "begin_title_drag"):
                filt.begin_title_drag(event.globalPosition().toPoint())
                event.accept()
                return

        handle = self._window.windowHandle()
        if handle is not None:
            try:
                handle.startSystemMove()
            except RuntimeError:
                pass
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if sys.platform != "win32":
            _linux_refresh_traffic_lights(self._window)
        super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            if not self._title_bar_press_is_interactive(pos):
                self.maximize_requested.emit()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def _apply_bar_style(self, bg_color: str) -> None:
        self._bar_bg = bg_color
        self.setStyleSheet(
            f"""
            QWidget#SteempegTitleBar {{
                background-color: {bg_color};
                border-bottom: 1px solid {tok.BORDER_SUBTLE};
            }}
            QLabel#TitleBarTitle {{
                color: {tok.TEXT_TITLE};
                font-family: {tok.FONT_UI};
            }}
            QLabel#TitleBarSubtitle {{
                color: {tok.TEXT_MUTED};
                font-family: {tok.FONT_UI};
                padding-left: 2px;
            }}
            QPushButton#TitleBarAboutInfo,
            QPushButton#TitleBarSettings,
            QPushButton#TitleBarDev,
            QPushButton#TitleBarKofi,
            QPushButton#TitleBarReleaseNotices,
            QPushButton#TitleBarWhatsNew,
            QPushButton#TitleBarHelp,
            QPushButton#TitleBarSession,
            QPushButton#TitleBarCheckUpdates {{
                background: transparent;
                border: none;
                padding: 0px;
                margin: 0px;
                text-align: center;
            }}
            QPushButton#TitleBarAboutInfo:hover,
            QPushButton#TitleBarSettings:hover,
            QPushButton#TitleBarDev:hover,
            QPushButton#TitleBarKofi:hover,
            QPushButton#TitleBarWhatsNew:hover,
            QPushButton#TitleBarHelp:hover,
            QPushButton#TitleBarSession:hover,
            QPushButton#TitleBarReleaseNotices:hover {{
                background-color: rgba(255, 255, 255, 0.08);
                border-radius: {getattr(self, "_shell_hit_radius", 11)}px;
            }}
            QPushButton#TitleBarAboutInfo:pressed,
            QPushButton#TitleBarSettings:pressed,
            QPushButton#TitleBarDev:pressed,
            QPushButton#TitleBarKofi:pressed,
            QPushButton#TitleBarWhatsNew:pressed,
            QPushButton#TitleBarHelp:pressed,
            QPushButton#TitleBarSession:pressed,
            QPushButton#TitleBarReleaseNotices:pressed {{
                background-color: rgba(255, 255, 255, 0.12);
                border-radius: {getattr(self, "_shell_hit_radius", 11)}px;
            }}
            QFrame#TitleBarShellDivider {{
                color: #555555;
                background-color: #555555;
                border: none;
                margin: 0px;
            }}
            QLabel#TitleBarScale {{
                color: #dddddd;
                background: transparent;
                border: 1px solid transparent;
                font-size: 11px;
                font-weight: bold;
                min-width: 29px;
                padding: 1px 5px;
            }}
            """
        )

    def _update_scale_badge(self, scale) -> None:
        self._scale_badge.setText(f"{scale.percent}%")

    def _on_scale_shortcuts_toggled(self, enabled: bool) -> None:
        badge = getattr(self, "_scale_badge", None)
        if badge is not None:
            badge.setVisible(bool(enabled))

    def _on_never_show_update_available_toggled(self, checked: bool) -> None:
        if not checked:
            return
        self.hide_update_available_requested.emit()

    def _title_bar_contains_cursor(self) -> bool:
        cursor = QCursor.pos()
        if not self.rect().contains(self.mapFromGlobal(cursor)):
            return False
        hit = QApplication.widgetAt(cursor)
        return hit is not None and (hit is self or self.isAncestorOf(hit))

    def _sync_never_show_update_available_hover(self) -> None:
        """Show «Never show again» only while hovering the title bar + plaque is up."""
        chk = getattr(self, "chk_never_show_update_available", None)
        plaque = getattr(self, "_update_available_plaque", None)
        if chk is None:
            return
        show = (
            plaque is not None
            and plaque.isVisible()
            and self._title_bar_contains_cursor()
        )
        if chk.isHidden() == show:
            chk.setVisible(show)

    def enterEvent(self, event) -> None:  # noqa: N802
        super().enterEvent(event)
        self._sync_never_show_update_available_hover()
        refresh_traffic_lights_under_cursor(self._window)

    def leaveEvent(self, event) -> None:  # noqa: N802
        super().leaveEvent(event)
        self._sync_never_show_update_available_hover()
        # Leaving the bar must clear sticky light hover (tab thrash / missed Leave).
        refresh_traffic_lights_under_cursor(self._window)

    def event(self, event):  # noqa: N802
        et = event.type()
        if et in (
            QEvent.Type.HoverMove,
            QEvent.Type.MouseMove,
            QEvent.Type.HoverEnter,
        ):
            refresh_traffic_lights_under_cursor(self._window)
            self._sync_never_show_update_available_hover()
        return super().event(event)

    def set_bar_color(self, bg_color: str) -> None:
        """Re-tint the title bar background (used by the experimental themes)."""
        self._apply_bar_style(bg_color)

    def set_shell_tools_visible(self, visible: bool) -> None:
        """Show About (i) | Settings + Updates in the title bar.

        Used by Portable theatre and by Desktop when
        ``desktop_shell_tools_in_title_bar`` is on.
        """
        tools = getattr(self, "_shell_tools", None)
        if tools is not None:
            tools.setVisible(bool(visible))

    def set_pro_enabled(self, enabled: bool) -> None:
        """Show/hide the Steempeg PRO chip after the word Steempeg."""
        wrap = getattr(self, "_pro_wrap", None)
        if wrap is not None:
            wrap.setVisible(bool(enabled))
            return
        badge = getattr(self, "_pro_badge", None)
        if badge is not None:
            badge.setVisible(bool(enabled))

    def set_dev_button_visible(self, visible: bool) -> None:
        """Show portable title-bar Dev (</>) next to the traffic lights."""
        btn = getattr(self, "btn_title_dev", None)
        if btn is not None:
            btn.setVisible(bool(visible))

    def set_update_available(self, available: bool, *, version: str | None = None) -> None:
        """Show/hide the compact Update available plaque next to the version."""
        plaque = getattr(self, "_update_available_plaque", None)
        btn = self.btn_update_available
        chk = getattr(self, "chk_never_show_update_available", None)
        if not available:
            if plaque is not None:
                plaque.hide()
            else:
                btn.hide()
            btn.setToolTip("")
            if chk is not None:
                chk.blockSignals(True)
                chk.setChecked(False)
                chk.blockSignals(False)
                chk.hide()
            return
        label = "Update Available"
        if version:
            btn.setToolTip(f"Update Available: v{version.lstrip('v')}")
        else:
            btn.setToolTip(label)
        color = COLOR_VERSION_NEW
        r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
        btn.setText(label)
        btn.setStyleSheet(
            f"QPushButton#TitleBarUpdateAvailable {{"
            f"background-color: rgba({r}, {g}, {b}, 0.18);"
            f"color: {color};"
            f"border: 1px solid {color};"
            f"border-radius: 6px;"
            f"font-family: {tok.FONT_APP};"
            f"font-size: 10px;"
            f"font-weight: bold;"
            f"padding: 0 8px;"
            f"}}"
            f"QPushButton#TitleBarUpdateAvailable:hover {{"
            f"background-color: rgba({r}, {g}, {b}, 0.30);"
            f"}}"
        )
        # Pin to content width only — never max() with current width (a stretched
        # layout width would lock the chip across the caption drag strip).
        hint_w = max(btn.sizeHint().width(), 96)
        btn.setFixedWidth(min(hint_w, 160))
        if chk is not None:
            chk.blockSignals(True)
            chk.setChecked(False)
            chk.blockSignals(False)
            if hasattr(chk, "_label_color_override"):
                chk._label_color_override = color
                chk.update()
            # Stay hidden until title-bar hover (or show if already hovering).
            chk.hide()
        if plaque is not None:
            plaque.show()
        else:
            btn.show()
        self._sync_never_show_update_available_hover()

    def reset_traffic_lights(self) -> None:
        """Repaint window controls after maximize/DWM / layout thrash.

        Always re-sync from the global cursor afterward — resize and library-tab
        flips used to clear hover and never fire Enter again until the pointer
        left the shell, so the close/minimize glyphs looked "dead".
        """
        for attr in ("btn_close", "btn_minimize", "btn_maximize"):
            btn = getattr(self, attr, None)
            if btn is None:
                continue
            if hasattr(btn, "_set_hovered"):
                btn._set_hovered(False)
            btn.setVisible(True)
            btn.setEnabled(True)
            btn.raise_()
            btn.update()
        self.update()
        refresh_traffic_lights_under_cursor(self._window)

    def sync_window_state(self) -> None:
        # Geometry changes also matter: Linux maximizes by resizing to the
        # work area, without emitting WindowStateChange.
        maximized = _nearly_maximized(self._window)
        glyph = "restore" if maximized else "maximize"
        if self.btn_maximize._glyph == glyph:
            return
        if maximized:
            self.btn_maximize.setToolTip("Restore")
            self.btn_maximize._glyph = "restore"
        else:
            self.btn_maximize.setToolTip("Maximize")
            self.btn_maximize._glyph = "maximize"
        self.btn_maximize.update()
        self.reset_traffic_lights()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        # Maximize/restore often skips leaveEvent on the traffic lights — refresh
        # once layout has settled so the dots are not stuck invisible/glyph-only.
        if event.size().width() != event.oldSize().width():
            QTimer.singleShot(0, self.reset_traffic_lights)


def install_title_bar(main_window) -> SteempegTitleBar:
    """Wrap main_splitter with a vertical shell that includes the custom title bar."""
    from steempeg.version import APP_VERSION_STR

    layout = main_window.horizontalLayout_main
    layout.removeWidget(main_window.main_splitter)
    # Flush the shell to the window edges so the title bar fills the very top
    # (no window-background strip above/around it).
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)

    shell = QWidget(main_window)
    shell.setObjectName("appShell")
    shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    shell.setMouseTracking(True)
    shell.setStyleSheet(f"QWidget#appShell {{ background-color: {tok.BG_SHELL}; }}")
    shell_layout = QVBoxLayout(shell)
    shell_layout.setContentsMargins(0, 0, 0, 0)
    shell_layout.setSpacing(0)

    title_bar = SteempegTitleBar(
        main_window,
        title="Steempeg",
        subtitle=f"v{APP_VERSION_STR}",
    )
    try:
        from steempeg.ui.settings_prefs import resolve_steempeg_pro

        title_bar.set_pro_enabled(resolve_steempeg_pro())
    except Exception:
        pass
    shell_layout.addWidget(title_bar)

    # Title bar stays flush to the window edges; the content keeps the old
    # breathing room around the splitter (restored after zeroing outer margins).
    # Parent before the splitter moves onto it. A parentless wrap is a
    # window titled «Steempeg», and this runs while the launch splash is up.
    content_wrap = QWidget(shell)
    content_wrap.setObjectName("appContent")
    content_wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    content_wrap.setStyleSheet(f"QWidget#appContent {{ background-color: {tok.BG_SHELL}; }}")
    content_layout = QVBoxLayout(content_wrap)
    content_layout.setContentsMargins(9, 9, 9, 9)
    content_layout.setSpacing(0)
    content_layout.addWidget(main_window.main_splitter)
    shell_layout.addWidget(content_wrap, 1)

    layout.addWidget(shell)

    main_window._custom_content_wrap = content_wrap
    main_window._custom_content_margins = (9, 9, 9, 9)

    title_bar.close_requested.connect(lambda: win32_window_command(main_window, "close"))
    title_bar.minimize_requested.connect(lambda: win32_window_command(main_window, "minimize"))
    title_bar.maximize_requested.connect(lambda: win32_window_command(main_window, "maximize_toggle"))

    main_window.title_bar = title_bar
    main_window._custom_chrome_shell = shell
    _ensure_traffic_light_hover_filter()
    # Platform-split edge/corner resize — keep both paths independent.
    # Windows: overlay grip widgets + HTCLIENT on grip bands (see enable_windows_*).
    # Linux: xcb manual / Wayland startSystemResize (unchanged).
    if os.name == "nt":
        enable_windows_edge_resize(main_window)
    else:
        enable_linux_edge_resize(main_window)
    return title_bar


# --- Shared edge geometry (used by Windows + Linux filters) -----------------

_WIN_RESIZE_BORDER = 8
_WIN_RESIZE_CORNER = 14
# Top corners must sit *above* the chrome shell or title-bar drag eats them.
# Top-right stays modest so traffic lights can raise() back on top of the grip.
_WIN_RESIZE_TOP_CORNER = 16
_WIN_RESIZE_TOP_LEFT_CORNER = 20
_LINUX_RESIZE_BORDER = 8
_LINUX_RESIZE_CORNER = 18
_LINUX_RESIZE_TOP_CORNER = 16
_LINUX_RESIZE_TOP_LEFT_CORNER = 20


def _nearly_maximized(window: QWidget) -> bool:
    if window.isMaximized():
        return True
    if os.name == "nt":
        # Avoid creating a native HWND prematurely (e.g. during title-bar init
        # while MainWindow is still sealed offscreen before reveal).
        if not window.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
            return False
        # Windows: only trust real maximized state. A "fills most of the screen"
        # heuristic blocked corner drag after restore on large monitors.
        try:
            return bool(ctypes.windll.user32.IsZoomed(int(window.winId())))
        except Exception:
            return False
    screen = window.screen() or QApplication.primaryScreen()
    if screen is None:
        return False
    avail = screen.availableGeometry()
    geo = window.frameGeometry()
    return (
        abs(geo.x() - avail.x()) <= 16
        and abs(geo.y() - avail.y()) <= 16
        and abs(geo.width() - avail.width()) <= 48
        and abs(geo.height() - avail.height()) <= 48
    )


def _linux_restore_target_geometry(window: QWidget) -> QRect:
    """Preferred size when leaving Linux fake-maximize (work-area fill)."""
    saved = getattr(window, "_linux_restore_geometry", None)
    if isinstance(saved, QRect) and saved.isValid() and saved.width() >= 200:
        return saved
    screen = window.screen() or QApplication.primaryScreen()
    if screen is None:
        return window.geometry()
    return screen.availableGeometry().adjusted(80, 60, -80, -60)


def _title_bars_for_window(window: QWidget) -> list:
    bars = []
    for attr in ("title_bar", "_title_bar"):
        tb = getattr(window, attr, None)
        if tb is not None and tb not in bars:
            bars.append(tb)
    return bars


def refresh_traffic_lights_under_cursor_all() -> None:
    """Re-sync lights on every top-level that has custom chrome."""
    app = QApplication.instance()
    if app is None:
        return
    any_hot = False
    for w in tuple(_chrome_windows):
        try:
            if not w.isVisible() or w.isMinimized():
                continue
        except RuntimeError:
            continue
        if refresh_traffic_lights_under_cursor(w, sync_hand_cursor=False):
            any_hot = True
    _sync_traffic_light_hand_cursor(any_hot)


def refresh_traffic_lights_under_cursor(
    window: QWidget, *, sync_hand_cursor: bool = True
) -> bool:
    """Re-sync traffic-light hover from the global cursor.

    Used after title-bar drag/resize grabs, minimize restore, and activation —
    enter/leave are easy to miss while the shell is inactive.

    Also used from an app-wide mouse-move filter: after clicking a library tab,
    Qt can leave WA_UnderMouse stuck on the tab so HoverEnter never reaches the
    dots — geometry still drives the painted glyph + hand cursor.

    Returns True if any traffic light on this window is under the cursor.
    """
    bars = _title_bars_for_window(window)
    if not bars:
        if sync_hand_cursor:
            # Still recompute globally so a lone main-window poll cannot clear a
            # dialog light's hand override.
            refresh_traffic_lights_under_cursor_all()
        return False
    pos = QCursor.pos()
    under = None
    try:
        under = QApplication.widgetAt(pos)
    except RuntimeError:
        under = None

    any_light_hot = False
    for tb in bars:
        for attr in ("btn_close", "btn_minimize", "btn_maximize"):
            btn = getattr(tb, attr, None)
            if btn is None or not btn.isVisible():
                continue
            hovered = False
            try:
                if under is btn or (under is not None and btn.isAncestorOf(under)):
                    hovered = True
                elif btn.rect().contains(btn.mapFromGlobal(pos)):
                    # Geometry fallback when widgetAt returns the title bar / shell.
                    hovered = True
            except RuntimeError:
                hovered = False
            if hovered:
                any_light_hot = True
                try:
                    # force_app_cursor_resync may have unsetCursor on the chain.
                    btn.setCursor(Qt.CursorShape.PointingHandCursor)
                except RuntimeError:
                    pass
            if hasattr(btn, "_set_hovered"):
                btn._set_hovered(hovered)

    # Cursor is over a light by geometry but Qt still thinks a tab/grip owns
    # UnderMouse — drop the sticky bit so later Enter/Leave behave.
    if any_light_hot and under is not None and not isinstance(under, _TrafficLight):
        try:
            under.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
        except RuntimeError:
            pass

    if sync_hand_cursor:
        # Main-window poll / single-window callers must scan all chrome windows
        # so a dialog light's hand is not cleared by an unrelated refresh.
        refresh_traffic_lights_under_cursor_all()
    return any_light_hot


def _traffic_light_at_global(global_pos: QPoint) -> _TrafficLight | None:
    """Window-control dot under ``global_pos``, even when Qt's hit-test misses it.

    Hover paints from this rectangle. The press often does not: a library tab
    can keep the mouse receiver, and the top-right resize grip is stacked above
    the dots. Either way ``clicked`` never fires and the title bar drags instead.
    """
    app = QApplication.instance()
    if app is None:
        return None
    matches: list[_TrafficLight] = []
    for widget in tuple(_chrome_windows):
        try:
            if not widget.isVisible() or widget.isMinimized():
                continue
        except RuntimeError:
            continue
        for bar in _title_bars_for_window(widget):
            for attr in ("btn_close", "btn_minimize", "btn_maximize"):
                btn = getattr(bar, attr, None)
                if not isinstance(btn, _TrafficLight):
                    continue
                try:
                    if not btn.isVisible() or not btn.isEnabled():
                        continue
                    if btn.rect().contains(btn.mapFromGlobal(global_pos)):
                        matches.append(btn)
                except RuntimeError:
                    continue
    if not matches:
        return None

    popup = QApplication.activePopupWidget()
    if popup is not None:
        for btn in matches:
            try:
                if btn.window() is popup or popup.isAncestorOf(btn):
                    return btn
            except RuntimeError:
                continue
        return None

    modal = QApplication.activeModalWidget()
    if modal is not None:
        try:
            modal_window = modal.window()
        except RuntimeError:
            modal_window = None
        for btn in matches:
            try:
                if btn.window() is modal_window:
                    return btn
            except RuntimeError:
                continue
        return None

    try:
        under = QApplication.widgetAt(global_pos)
    except RuntimeError:
        under = None
    if isinstance(under, _TrafficLight):
        return under
    if under is not None:
        try:
            under_window = under.window()
        except RuntimeError:
            under_window = None
        for btn in matches:
            try:
                if btn.window() is under_window:
                    return btn
            except RuntimeError:
                continue
    return matches[0]


class _TrafficLightHoverFilter(QObject):
    """App-wide mouse moves → re-sync traffic-light glyphs.

    Library tabs (and similar) can keep sticky WA_UnderMouse after a click, so
    HoverEnter never fires on the close/minimize/maximize dots until the user
    clicks a light. MouseMove still goes to the stuck widget — we catch it here
    and paint from cursor geometry. Presses use the same rectangle: otherwise
    the dots light up and the click does nothing.

    The click itself waits for release. Windows drops SC_MAXIMIZE / SC_RESTORE
    when they arrive while the mouse button is still down, so the green dot
    looked dead. Close is also deferred so it does not destroy the shell
    inside the event filter.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._armed: _TrafficLight | None = None

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        et = event.type()
        if et == QEvent.Type.MouseButtonPress:
            return self._press_traffic_light(event)
        if et == QEvent.Type.MouseButtonRelease:
            refresh_traffic_lights_under_cursor_all()
            return self._release_traffic_light(event)
        if et not in (
            QEvent.Type.MouseMove,
            QEvent.Type.HoverMove,
        ):
            return False
        refresh_traffic_lights_under_cursor_all()
        return False

    def _press_traffic_light(self, event) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        if not hasattr(event, "globalPosition"):
            return False
        btn = _traffic_light_at_global(event.globalPosition().toPoint())
        self._armed = btn
        if btn is None:
            return False
        grabber = QWidget.mouseGrabber()
        if grabber is not None and grabber is not btn:
            try:
                grabber.releaseMouse()
            except Exception:
                pass
        return True

    def _release_traffic_light(self, event) -> bool:
        """Fire the dot that was pressed, if the pointer is still on it."""
        armed = self._armed
        self._armed = None
        if armed is None or event.button() != Qt.MouseButton.LeftButton:
            return False
        if not hasattr(event, "globalPosition"):
            return True
        try:
            if not armed.isVisible() or not armed.isEnabled():
                return True
            on_dot = armed.rect().contains(
                armed.mapFromGlobal(event.globalPosition().toPoint())
            )
        except RuntimeError:
            return True
        if not on_dot:
            return True
        QTimer.singleShot(0, armed.click)
        return True


_traffic_light_hover_filter: _TrafficLightHoverFilter | None = None


def _ensure_traffic_light_hover_filter() -> None:
    global _traffic_light_hover_filter
    app = QApplication.instance()
    if app is None:
        return
    if _traffic_light_hover_filter is None:
        _traffic_light_hover_filter = _TrafficLightHoverFilter(app)
        install_app_filter(
            app, _traffic_light_hover_filter, QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease, QEvent.Type.MouseMove, QEvent.Type.HoverMove,
        )


def _linux_refresh_traffic_lights(window: QWidget) -> None:
    """Re-sync traffic-light hover after a shell-level mouse grab (drag/resize)."""
    refresh_traffic_lights_under_cursor(window)


def _linux_snap_title_drag_to_top(window: QWidget) -> None:
    """Fake-maximize when the title-bar drag ends flush with the screen top."""
    if os.name == "nt":
        return
    screen = window.screen() or QApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    if window.frameGeometry().y() > avail.top() + 12:
        return
    if not _nearly_maximized(window):
        window._linux_restore_geometry = QRect(window.geometry())
    window.setGeometry(avail)
    tb = getattr(window, "title_bar", None)
    if tb is not None and hasattr(tb, "sync_window_state"):
        tb.sync_window_state()


def _linux_unsnap_from_fake_maximize(window: QWidget, global_pos: QPoint) -> None:
    """Shrink a work-area-filled shell so title-bar drag can move it (Linux only)."""
    if os.name == "nt" or not _nearly_maximized(window):
        return
    restore = _linux_restore_target_geometry(window)
    geo = window.geometry()
    width = max(int(restore.width()), window.minimumWidth())
    height = max(int(restore.height()), window.minimumHeight())
    frac_x = 0.5
    if geo.width() > 1:
        frac_x = (global_pos.x() - geo.x()) / float(geo.width())
    frac_x = max(0.08, min(0.92, frac_x))
    anchor_y = max(8, tok.TITLE_BAR_HEIGHT // 2)
    new_x = int(global_pos.x() - width * frac_x)
    new_y = int(global_pos.y() - anchor_y)
    screen = window.screen() or QApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        new_x = max(avail.left(), min(new_x, avail.right() - width + 1))
        new_y = max(avail.top(), min(new_y, avail.bottom() - height + 1))
    window.setGeometry(new_x, new_y, width, height)
    tb = getattr(window, "title_bar", None)
    if tb is not None and hasattr(tb, "sync_window_state"):
        tb.sync_window_state()


def _edge_resize_blocked(window: QWidget) -> bool:
    """True when edge/corner resize must not run (maximize or immersive fullscreen).

    Immersive fullscreen clears WindowMaximized and hides the title bar so the
    shell can fill the monitor — grips must follow that chrome, not maximize alone.
    """
    if _nearly_maximized(window):
        return True
    tb = getattr(window, "title_bar", None)
    if tb is None or not tb.isVisible():
        return True
    host = getattr(window, "_app_host", None)
    if host is not None and getattr(host, "is_fullscreen", False):
        return True
    return False


def _cursor_for_edges(edges) -> Qt.CursorShape:
    left = bool(edges & Qt.Edge.LeftEdge)
    right = bool(edges & Qt.Edge.RightEdge)
    top = bool(edges & Qt.Edge.TopEdge)
    bottom = bool(edges & Qt.Edge.BottomEdge)
    if (top and left) or (bottom and right):
        return Qt.CursorShape.SizeFDiagCursor
    if (top and right) or (bottom and left):
        return Qt.CursorShape.SizeBDiagCursor
    if left or right:
        return Qt.CursorShape.SizeHorCursor
    return Qt.CursorShape.SizeVerCursor


def _apply_manual_resize(
    window: QWidget,
    edges,
    origin: QPoint,
    start_geo,
    global_pos: QPoint,
) -> None:
    dx = global_pos.x() - origin.x()
    dy = global_pos.y() - origin.y()
    x, y, w, h = start_geo.x(), start_geo.y(), start_geo.width(), start_geo.height()
    min_w = max(window.minimumWidth(), 200)
    min_h = max(window.minimumHeight(), 150)

    if edges & Qt.Edge.LeftEdge:
        new_w = max(min_w, w - dx)
        x = x + (w - new_w)
        w = new_w
    if edges & Qt.Edge.RightEdge:
        w = max(min_w, w + dx)
    if edges & Qt.Edge.TopEdge:
        new_h = max(min_h, h - dy)
        y = y + (h - new_h)
        h = new_h
    if edges & Qt.Edge.BottomEdge:
        h = max(min_h, h + dy)

    window.setGeometry(x, y, w, h)


# --- Windows edge resize ----------------------------------------------------
# Dedicated path (not shared with Linux): transparent grip widgets on top of
# the shell. App-wide mouse filters miss presses when DWM/NCHITTEST owns the
# border; HTLEFT/… system resize was also unreliable with our NCCALCSIZE chrome.


def _raise_top_corner_resize_grips(window: QWidget, grips: list) -> None:
    """Re-raise traffic lights above the top-right corner grip after stack layout.

    Top edge + corners sit above the chrome shell for resize. Close / min / max
    must still win hover and clicks over the outer top-right grip pixels.
    """
    _ = grips
    tb = getattr(window, "title_bar", None)
    if tb is None:
        return
    for attr in ("btn_close", "btn_minimize", "btn_maximize"):
        btn = getattr(tb, attr, None)
        if btn is None:
            continue
        try:
            btn.raise_()
        except RuntimeError:
            pass


def _layout_chrome_resize_grip_stack(window: QWidget, grips: list) -> None:
    """Shell under resize grips; traffic lights stay above the top-right corner."""
    shell = getattr(window, "_custom_chrome_shell", None)
    if shell is not None:
        try:
            shell.raise_()
        except RuntimeError:
            pass
        # Raise every grip (top edge + corners + sides + bottom) above the shell
        # so SizeVerCursor works on the title-bar top strip. Window move still
        # works on the rest of the title bar below the ~8px border grip.
        for grip in grips:
            try:
                if grip.isEnabled() and grip.isVisible():
                    grip.raise_()
            except RuntimeError:
                pass
    _raise_top_corner_resize_grips(window, grips)
    tb = getattr(window, "title_bar", None)
    if tb is not None and hasattr(tb, "reset_traffic_lights"):
        tb.reset_traffic_lights()


class _WinResizeGrip(QWidget):
    """Invisible hit target for one edge or corner on Windows."""

    def __init__(self, host: QWidget, edges):
        super().__init__(host)
        self._host = host
        self._edges = edges
        self._origin: QPoint | None = None
        self._start_geo = None
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setStyleSheet("background: transparent;")
        self.setCursor(QCursor(_cursor_for_edges(edges)))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        if _edge_resize_blocked(self._host):
            # A still-mapped grip must not swallow the press (traffic lights sit
            # under the top-right corner). Ignore so the click can land elsewhere.
            event.ignore()
            return
        self._origin = event.globalPosition().toPoint()
        self._start_geo = self._host.geometry()
        self.grabMouse()
        event.accept()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._origin is None or self._start_geo is None:
            return super().mouseMoveEvent(event)
        _apply_manual_resize(
            self._host,
            self._edges,
            self._origin,
            self._start_geo,
            event.globalPosition().toPoint(),
        )
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self._origin is not None:
            try:
                self.releaseMouse()
            except Exception:
                pass
            self._origin = None
            self._start_geo = None
            event.accept()
            return
        return super().mouseReleaseEvent(event)


class _WindowsEdgeResizeController(QObject):
    """Positions 8 transparent grips over the window border (Windows only)."""

    def __init__(self, window: QWidget):
        super().__init__(window)
        self._window = window
        specs = (
            Qt.Edge.LeftEdge,
            Qt.Edge.RightEdge,
            Qt.Edge.TopEdge,
            Qt.Edge.BottomEdge,
            Qt.Edge.TopEdge | Qt.Edge.LeftEdge,
            Qt.Edge.TopEdge | Qt.Edge.RightEdge,
            Qt.Edge.BottomEdge | Qt.Edge.LeftEdge,
            Qt.Edge.BottomEdge | Qt.Edge.RightEdge,
        )
        self._grips = [_WinResizeGrip(window, edges) for edges in specs]
        window.installEventFilter(self)
        self._layout_grips()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._window and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.WindowStateChange,
        ):
            self._layout_grips()
        return False

    def _layout_grips(self) -> None:
        window = self._window
        if _edge_resize_blocked(window):
            for g in self._grips:
                g.hide()
                g.setEnabled(False)
            return

        w, h = window.width(), window.height()
        b, c = _WIN_RESIZE_BORDER, _WIN_RESIZE_CORNER
        tc = _WIN_RESIZE_TOP_CORNER
        tl = _WIN_RESIZE_TOP_LEFT_CORNER
        # Leave the traffic-light strip alone — top grips used to sit above the
        # shell and steal HoverEnter from the close/min/max dots (glyph only
        # came back after clicking a light).
        strip = _CONTROL_STRIP_WIDTH
        # Order matches specs in __init__.
        # Top-left is a usable resize handle; top-right stays tiny near lights.
        geos = (
            (0, c, b, max(0, h - 2 * c)),  # left
            (max(0, w - b), c, b, max(0, h - 2 * c)),  # right
            (tl, 0, max(0, w - tl - strip), b),  # top (no control strip)
            (c, max(0, h - b), max(0, w - 2 * c), b),  # bottom
            (0, 0, tl, tl),  # top-left
            (max(0, w - tc), 0, tc, tc),  # top-right (outer margin only)
            (0, max(0, h - c), c, c),  # bottom-left
            (max(0, w - c), max(0, h - c), c, c),  # bottom-right
        )
        for grip, (x, y, gw, gh) in zip(self._grips, geos):
            if gw <= 0 or gh <= 0:
                grip.hide()
                grip.setEnabled(False)
                continue
            grip.setGeometry(x, y, gw, gh)
            grip.setEnabled(True)
            grip.show()
            grip.raise_()
        _layout_chrome_resize_grip_stack(window, self._grips)


def enable_windows_edge_resize(window: QWidget) -> None:
    """Windows-only: overlay grip widgets for edge/corner resize."""
    if os.name != "nt":
        return
    existing = getattr(window, "_windows_edge_resize_filter", None)
    if existing is not None:
        return
    window._windows_edge_resize_filter = _WindowsEdgeResizeController(window)


def refresh_windows_edge_resize(window: QWidget) -> None:
    """Re-layout / hide grips after immersive fullscreen or title-bar show/hide."""
    ctrl = getattr(window, "_windows_edge_resize_filter", None)
    if ctrl is not None and hasattr(ctrl, "_layout_grips"):
        ctrl._layout_grips()


# --- Linux edge resize (unchanged behaviour) --------------------------------


def _linux_prefer_manual_resize() -> bool:
    """XWayland/xcb often mishandles startSystemResize for frameless windows."""
    app = QApplication.instance()
    if app is None:
        return True
    name = (app.platformName() or "").lower()
    return name in ("xcb", "offscreen", "minimal")


class _LinuxEdgeResizeFilter(QObject):
    """Title-bar window move on xcb/XWayland (manual move, no startSystemMove warp).

    Edge/corner resize uses transparent grip widgets (``_LinuxEdgeResizeGrips``),
    same approach as Windows — app-wide filters miss presses under the title bar.
    """

    def __init__(self, window: QWidget, *, snap_to_top: bool = True):
        super().__init__(window)
        self._window = window
        self._snap_to_top = snap_to_top
        self._title_drag_offset: QPoint | None = None

    def begin_title_drag(self, global_pos: QPoint) -> None:
        if sys.platform != "win32" and self._snap_to_top:
            _linux_unsnap_from_fake_maximize(self._window, global_pos)
        self._title_drag_offset = global_pos - self._window.pos()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        try:
            self._window.grabMouse()
        except Exception:
            pass

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        # Qt can deliver events while a prewarmed dialog is being destroyed.
        if getattr(self, "_title_drag_offset", None) is None:
            return False

        et = event.type()
        if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            # A new gesture can arrive after a popup consumed the previous release.
            self._end_title_drag(snap=False)
            return False
        if isinstance(obj, QWidget) and obj.window() is not self._window:
            return False
        if obj is self._window and et in (
            QEvent.Type.WindowDeactivate,
            QEvent.Type.Hide,
            QEvent.Type.Close,
        ):
            self._end_title_drag(snap=False)
            return False
        if et == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            self._end_title_drag()
            return False
        if et == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self._end_title_drag()
            return True
        if et == QEvent.Type.MouseMove:
            if not event.buttons() & Qt.MouseButton.LeftButton:
                self._end_title_drag(snap=False)
                return False
            global_pos = (
                event.globalPosition().toPoint()
                if hasattr(event, "globalPosition")
                else event.globalPos()
            )
            self._window.move(global_pos - self._title_drag_offset)
            return True
        return False

    def _end_title_drag(self, *, snap: bool = True) -> None:
        self._title_drag_offset = None
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        try:
            if QWidget.mouseGrabber() is self._window:
                self._window.releaseMouse()
        except Exception:
            pass
        if sys.platform != "win32":
            if snap and self._snap_to_top:
                _linux_snap_title_drag_to_top(self._window)
            win = self._window
            QTimer.singleShot(0, lambda w=win: _linux_refresh_traffic_lights(w))


class _LinuxEdgeResizeGrips(QObject):
    """Transparent resize grips over the shell (Linux / macOS)."""

    def __init__(self, window: QWidget):
        super().__init__(window)
        self._window = window
        specs = (
            Qt.Edge.LeftEdge,
            Qt.Edge.RightEdge,
            Qt.Edge.TopEdge,
            Qt.Edge.BottomEdge,
            Qt.Edge.TopEdge | Qt.Edge.LeftEdge,
            Qt.Edge.TopEdge | Qt.Edge.RightEdge,
            Qt.Edge.BottomEdge | Qt.Edge.LeftEdge,
            Qt.Edge.BottomEdge | Qt.Edge.RightEdge,
        )
        self._grips = [_WinResizeGrip(window, edges) for edges in specs]
        window.installEventFilter(self)
        self._layout_grips()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._window and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.WindowStateChange,
        ):
            self._layout_grips()
        return False

    def _layout_grips(self) -> None:
        window = self._window
        if _edge_resize_blocked(window):
            for grip in self._grips:
                grip.hide()
                grip.setEnabled(False)
            return

        w, h = window.width(), window.height()
        b, c = _LINUX_RESIZE_BORDER, _LINUX_RESIZE_CORNER
        tc = _LINUX_RESIZE_TOP_CORNER
        tl = _LINUX_RESIZE_TOP_LEFT_CORNER
        strip = _CONTROL_STRIP_WIDTH
        geos = (
            (0, c, b, max(0, h - 2 * c)),  # left
            (max(0, w - b), c, b, max(0, h - 2 * c)),  # right
            (tl, 0, max(0, w - tl - strip), b),  # top (no traffic-light strip)
            (c, max(0, h - b), max(0, w - 2 * c), b),  # bottom
            (0, 0, tl, tl),  # top-left
            (max(0, w - tc), 0, tc, tc),  # top-right
            (0, max(0, h - c), c, c),  # bottom-left
            (max(0, w - c), max(0, h - c), c, c),  # bottom-right
        )
        for grip, (x, y, gw, gh) in zip(self._grips, geos):
            if gw <= 0 or gh <= 0:
                grip.hide()
                grip.setEnabled(False)
                continue
            grip.setGeometry(x, y, gw, gh)
            grip.setEnabled(True)
            grip.show()
            grip.raise_()
        _layout_chrome_resize_grip_stack(window, self._grips)


def enable_linux_edge_resize(window: QWidget) -> None:
    """Enable corner/edge resize for frameless windows on Linux (and macOS)."""
    if os.name == "nt":
        return
    if getattr(window, "_linux_edge_resize_filter", None) is None:
        window._linux_edge_resize_filter = _LinuxEdgeResizeFilter(window)
    if getattr(window, "_linux_edge_resize_grips", None) is None:
        window._linux_edge_resize_grips = _LinuxEdgeResizeGrips(window)


def _resize_border_thickness(window: QWidget) -> int:
    gsm = ctypes.windll.user32.GetSystemMetrics
    return gsm(_SM_CXSIZEFRAME) + gsm(_SM_CXPADDEDBORDER)


def seed_windows_restore_geometry(window: QWidget, restore: QRect) -> bool:
    """Stamp Win32 ``rcNormalPosition`` without changing the current frame size.

    Startup fills the work area then ``showMaximized()``. That overwrites Qt's
    normalGeometry with ~fullscreen, so the first green-button Restore does
    nothing useful. Seeding ``WINDOWPLACEMENT.rcNormalPosition`` keeps the
    maximized first paint while teaching Windows the real restore size.
    """
    if os.name != "nt":
        return False
    if not isinstance(restore, QRect) or not restore.isValid():
        return False
    if restore.width() < 200 or restore.height() < 200:
        return False
    try:
        hwnd = int(window.winId())
        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
        if not ctypes.windll.user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            return False
        wp.rcNormalPosition.left = int(restore.left())
        wp.rcNormalPosition.top = int(restore.top())
        wp.rcNormalPosition.right = int(restore.left() + restore.width())
        wp.rcNormalPosition.bottom = int(restore.top() + restore.height())
        if not ctypes.windll.user32.SetWindowPlacement(hwnd, ctypes.byref(wp)):
            return False
        window._win_restore_geometry = QRect(restore)
        return True
    except Exception:
        return False


def _sanitize_windows_restored_geometry(window: QWidget) -> None:
    """If Restore left a near-fullscreen shell, snap to stock / last restore."""
    if os.name != "nt":
        return
    try:
        if window.isMaximized() or bool(
            ctypes.windll.user32.IsZoomed(int(window.winId()))
        ):
            return
    except Exception:
        if window.isMaximized():
            return
    screen = window.screen() or QApplication.primaryScreen()
    if screen is None:
        return
    avail = screen.availableGeometry()
    geo = window.geometry()
    nearly_full = (
        abs(geo.width() - avail.width()) <= 48
        and abs(geo.height() - avail.height()) <= 48
    )
    if not nearly_full:
        window._win_restore_geometry = QRect(geo)
        return
    from steempeg.ui.layout_defaults import stock_restore_geometry

    saved = getattr(window, "_win_restore_geometry", None)
    target = stock_restore_geometry(avail)
    if (
        isinstance(saved, QRect)
        and saved.isValid()
        and saved.width() <= avail.width() - 80
        and saved.height() <= avail.height() - 60
    ):
        target = QRect(saved)
    window.setGeometry(target)
    window._win_restore_geometry = QRect(target)


def win32_window_command(window: QWidget, action: str) -> None:
    """Route min/max/close through WM_SYSCOMMAND for native Windows behavior."""
    if os.name != "nt":
        if action == "close":
            window.close()
        elif action == "minimize":
            window.showMinimized()
        elif action == "maximize_toggle":
            # Native showMaximized hard-freezes Qt on NVIDIA XWayland. Fake maximize
            # by snapping to the screen work area (and restore the inset window).
            from PySide6.QtWidgets import QApplication

            screen = window.screen() or QApplication.primaryScreen()
            if screen is None:
                return
            avail = screen.availableGeometry()
            geo = window.geometry()
            nearly_max = (
                abs(geo.x() - avail.x()) <= 16
                and abs(geo.y() - avail.y()) <= 16
                and abs(geo.width() - avail.width()) <= 48
                and abs(geo.height() - avail.height()) <= 48
            )
            if window.isMaximized() or nearly_max:
                window.showNormal()
                restore = getattr(window, "_linux_restore_geometry", None)
                if isinstance(restore, QRect) and restore.isValid():
                    window.setGeometry(restore)
                else:
                    from steempeg.ui.layout_defaults import stock_restore_geometry

                    window.setGeometry(stock_restore_geometry(avail))
            else:
                window._linux_restore_geometry = QRect(window.geometry())
                if window.isMaximized():
                    window.showNormal()
                window.setGeometry(avail)
        return

    hwnd = int(window.winId())
    if action == "close":
        ctypes.windll.user32.SendMessageW(hwnd, _WM_SYSCOMMAND, _SC_CLOSE, 0)
    elif action == "minimize":
        ctypes.windll.user32.SendMessageW(hwnd, _WM_SYSCOMMAND, _SC_MINIMIZE, 0)
    elif action == "maximize_toggle":
        try:
            zoomed = bool(ctypes.windll.user32.IsZoomed(hwnd))
        except Exception:
            zoomed = bool(window.isMaximized())
        if zoomed or window.isMaximized():
            ctypes.windll.user32.SendMessageW(hwnd, _WM_SYSCOMMAND, _SC_RESTORE, 0)
            QTimer.singleShot(
                0, lambda w=window: _sanitize_windows_restored_geometry(w)
            )
        else:
            # Remember the user-sized frame so a polluted normalGeometry can
            # still fall back after Restore.
            window._win_restore_geometry = QRect(window.geometry())
            seed_windows_restore_geometry(window, window._win_restore_geometry)
            ctypes.windll.user32.SendMessageW(hwnd, _WM_SYSCOMMAND, _SC_MAXIMIZE, 0)


class _AltF4NativeCloseFilter(QAbstractNativeEventFilter):
    """Close the Steempeg shell on Alt+F4 even when focus is on a native child.

    Embedded mpv (``wid=``) lives in its own HWND. Windows delivers Alt+F4 to that
    child; DefWindowProc does not SC_CLOSE the top-level parent, so the shortcut
    appears dead. Catch SYSKEYDOWN F4 for our HWND tree and close the shell.
    """

    def __init__(self, window: QWidget):
        super().__init__()
        self._window = window

    def nativeEventFilter(self, eventType, message):  # noqa: N802
        if os.name != "nt":
            return False
        et = _native_event_type_bytes(eventType)
        if et not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False
        try:
            addr = int(message) if not hasattr(message, "__int__") else int(message.__int__())
            msg = _MSG.from_address(addr)
        except (TypeError, ValueError):
            return False

        if msg.message != _WM_SYSKEYDOWN or int(msg.wParam) != _VK_F4:
            return False
        # lParam bit 29 = context code (1 when Alt is down for SYSKEY*).
        if not ((int(msg.lParam) >> 29) & 1):
            return False

        window = self._window
        try:
            if window is None or not window.isVisible():
                return False
        except RuntimeError:
            return False

        # Modal / popup dialogs own Alt+F4 while open.
        if QApplication.activeModalWidget() is not None:
            return False
        if QApplication.activePopupWidget() is not None:
            return False
        active = QApplication.activeWindow()
        if active is not None and active is not window:
            return False

        try:
            hwnd_main = int(window.winId())
        except RuntimeError:
            return False
        hwnd = int(msg.hwnd) if msg.hwnd else 0
        if hwnd != hwnd_main and not bool(
            ctypes.windll.user32.IsChild(hwnd_main, hwnd)
        ):
            return False

        # Defer out of the native filter — close re-enters the event loop.
        QTimer.singleShot(0, window.close)
        return True


def install_alt_f4_close(window: QWidget) -> None:
    """Install a process-wide native filter so Alt+F4 closes *window*."""
    if os.name != "nt":
        return
    if getattr(window, "_alt_f4_native_filter", None) is not None:
        return
    app = QApplication.instance()
    if app is None:
        return
    filt = _AltF4NativeCloseFilter(window)
    app.installNativeEventFilter(filt)
    window._alt_f4_native_filter = filt


def enable_frameless(window: QWidget) -> None:
    """Keep all native window styles, then trigger a frame recalc so our
    WM_NCCALCSIZE handler removes the *painted* caption. Preserves Snap/animations."""
    if os.name != "nt":
        return
    hwnd = int(window.winId())
    user32 = ctypes.windll.user32
    style = user32.GetWindowLongW(hwnd, _GWL_STYLE)
    style |= _WS_CAPTION | _WS_THICKFRAME | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX | _WS_SYSMENU
    user32.SetWindowLongW(hwnd, _GWL_STYLE, style)
    user32.SetWindowPos(
        hwnd, 0, 0, 0, 0, 0,
        _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_FRAMECHANGED,
    )
    refresh_dwm_chrome(window)
    install_alt_f4_close(window)


def ensure_startup_maximized(window: QWidget) -> None:
    """Re-assert maximize after Win32 chrome / post-update settle.

    Startup pre-sizes to an inset rect, then ``showMaximized()``. A later
    ``enable_frameless`` (FRAMECHANGED) or the post-update success dialog can
    leave the shell on that inset — especially noticeable in portable after
    ``--updated-from`` relaunches. Skip immersive fullscreen.
    """
    if os.name != "nt":
        return
    host = getattr(window, "_app_host", None)
    if host is not None and getattr(host, "is_fullscreen", False):
        return
    try:
        if not window.isMaximized():
            window.showMaximized()
    except RuntimeError:
        return


# Back-compat name used by app.py.
apply_native_caption_hidden = enable_frameless


def collapse_content_insets(main_window) -> None:
    """Zero the content wrapper margins for immersive / fullscreen (edge-to-edge video)."""
    wrap = getattr(main_window, "_custom_content_wrap", None)
    if wrap is not None and wrap.layout() is not None:
        wrap.layout().setContentsMargins(0, 0, 0, 0)


def restore_content_insets(main_window) -> None:
    """Restore the normal content wrapper padding after leaving immersive/fullscreen."""
    wrap = getattr(main_window, "_custom_content_wrap", None)
    margins = getattr(main_window, "_custom_content_margins", (9, 9, 9, 9))
    if wrap is not None and wrap.layout() is not None:
        wrap.layout().setContentsMargins(*margins)


_RDW_INVALIDATE = 0x0001
_RDW_ERASE = 0x0004
_RDW_ERASENOW = 0x0200
_RDW_UPDATENOW = 0x0100
_RDW_ALLCHILDREN = 0x0080
_RDW_FRAME = 0x0400


def soft_full_redraw(window) -> None:
    """Invalidate + erase the window tree without changing size.

    Prefer this after ordinary resizes: a 1px SetWindowPos nudge re-enters
    resizeEvent and can leave extra DWM ghost frames when the queue panel is open.
    """
    if os.name != "nt":
        window.update()
        return
    try:
        hwnd = int(window.winId())
        redraw = (
            _RDW_INVALIDATE | _RDW_ERASE | _RDW_ERASENOW
            | _RDW_UPDATENOW | _RDW_ALLCHILDREN | _RDW_FRAME
        )
        ctypes.windll.user32.RedrawWindow(hwnd, None, None, redraw)
        window.update()
    except Exception:
        window.update()


def force_full_redraw(window) -> None:
    """Clear a stale native/DWM ghost left after switching into immersive fullscreen.

    A 1px size nudge alone doesn't erase hidden child regions, so also force a
    full RedrawWindow that invalidates + erases every child (mpv surface included).
    Do not call this from resizeEvent — use soft_full_redraw instead."""
    if os.name != "nt":
        window.update()
        return
    try:
        hwnd = int(window.winId())
        user32 = ctypes.windll.user32
        rect = _RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        x, y = rect.left, rect.top
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        flags = _SWP_NOZORDER | 0x0010  # SWP_NOACTIVATE
        user32.SetWindowPos(hwnd, 0, x, y, w, h - 1, flags)
        user32.SetWindowPos(hwnd, 0, x, y, w, h, flags)
        redraw = (
            _RDW_INVALIDATE | _RDW_ERASE | _RDW_ERASENOW
            | _RDW_UPDATENOW | _RDW_ALLCHILDREN | _RDW_FRAME
        )
        user32.RedrawWindow(hwnd, None, None, redraw)
    except Exception:
        window.update()


_SW_HIDE = 0
_SW_SHOWNA = 8  # show in current state, do not activate / change z-order


_DWMWA_TRANSITIONS_FORCEDISABLED = 3


def set_window_transitions(window, enabled: bool) -> None:
    """Toggle the window's native min/max/restore animations.

    Un-maximizing into fullscreen fires the SW_RESTORE cross-fade, which briefly
    shows the desktop through the not-yet-painted window (transparent edges + torn
    animation). Disabling transitions for the duration of the switch makes it
    instant; re-enable afterwards so normal minimize/maximize animations stay."""
    if os.name != "nt":
        return
    try:
        hwnd = int(window.winId())
        # attribute is BOOL: TRUE = transitions DISABLED
        val = ctypes.c_int(0 if enabled else 1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, _DWMWA_TRANSITIONS_FORCEDISABLED, ctypes.byref(val), ctypes.sizeof(val),
        )
    except Exception:
        pass


def poke_frame(window: QWidget) -> None:
    """Re-trigger WM_NCCALCSIZE so the native caption stays hidden after a
    maximize/restore state change (Windows re-adds it otherwise)."""
    if os.name != "nt":
        return
    try:
        hwnd = int(window.winId())
        ctypes.windll.user32.SetWindowPos(
            hwnd, 0, 0, 0, 0, 0,
            _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_FRAMECHANGED,
        )
    except Exception:
        pass


def _want_rounded_shell_corners(window: QWidget) -> bool:
    """Win11 DWM round corners for normal shells; square in immersive edge-fill."""
    host = getattr(window, "_app_host", None)
    if host is None and hasattr(window, "is_fullscreen"):
        host = window
    # Theatre only collapses docks — still a normal framed shell. Fullscreen
    # grows to the monitor edge-to-edge, where round corners leave dark gaps.
    if host is not None and getattr(host, "is_fullscreen", False):
        return False
    return True


def _hex_to_colorref(hex_color: str) -> int:
    """Convert ``#RRGGBB`` to Win32 ``COLORREF`` (``0x00BBGGRR``)."""
    text = str(hex_color or "").strip().lstrip("#")
    if len(text) != 6:
        return _DWMWA_COLOR_NONE
    try:
        r = int(text[0:2], 16)
        g = int(text[2:4], 16)
        b = int(text[4:6], 16)
    except ValueError:
        return _DWMWA_COLOR_NONE
    return (b << 16) | (g << 8) | r


def refresh_dwm_chrome(window: QWidget) -> None:
    """Dark immersive mode + matching border color (no glass, no frame extend)."""
    if os.name != "nt":
        return
    if not window.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
        return
    try:
        from steempeg.ui import ui_theme as ut

        hwnd = int(window.winId())
        dwm = ctypes.windll.dwmapi
        dark = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(
            hwnd, _DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark), ctypes.sizeof(dark),
        )
        # Restored / maximized desktop: round like VS Code / Explorer. Immersive
        # fullscreen stays square so edge-to-edge fill has no dark gaps.
        want_round = _want_rounded_shell_corners(window)
        border_val = _hex_to_colorref(ut.window_border_color()) if want_round else _DWMWA_COLOR_NONE
        border_c = ctypes.c_uint(border_val)
        try:
            dwm.DwmSetWindowAttribute(
                hwnd, _DWMWA_BORDER_COLOR, ctypes.byref(border_c), ctypes.sizeof(border_c),
            )
        except Exception:
            pass
        prefer = _DWMWCP_ROUND if want_round else _DWMWCP_DONOTROUND
        corner = ctypes.c_int(prefer)
        try:
            dwm.DwmSetWindowAttribute(
                hwnd,
                _DWMWA_WINDOW_CORNER_PREFERENCE,
                ctypes.byref(corner),
                ctypes.sizeof(corner),
            )
        except Exception:
            pass
    except Exception:
        pass


def _native_event_type_bytes(eventType) -> bytes:
    """Normalize Qt/PySide nativeEvent type to bytes.

    PySide6 may pass ``b'windows_generic_MSG'``, a QByteArray, or a plain
    ``str``. Comparing only to ``bytes`` silently disables WM_NCHITTEST and
    kills corner/edge resize on Windows.
    """
    if isinstance(eventType, (bytes, bytearray)):
        return bytes(eventType)
    if isinstance(eventType, memoryview):
        return eventType.tobytes()
    # QByteArray / str / anything with data()
    data = getattr(eventType, "data", None)
    if callable(data):
        try:
            raw = data()
            if isinstance(raw, (bytes, bytearray)):
                return bytes(raw)
        except Exception:
            pass
    return str(eventType).encode("ascii", "ignore")


def handle_native_event(window, eventType, message):
    """Return (True, result) for handled WM_* messages, else None.

    Call from MainWindow.nativeEvent."""
    if os.name != "nt":
        return None
    et = _native_event_type_bytes(eventType)
    if et not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
        return None
    try:
        addr = int(message) if not hasattr(message, "__int__") else int(message.__int__())
        msg = _MSG.from_address(addr)
    except (TypeError, ValueError):
        return None

    # NCCALCSIZE is handled unconditionally so the native caption stays suppressed
    # in every state, including immersive fullscreen (where the title bar is hidden).
    # Fullscreen makes the window a plain non-maximized window sized to the monitor,
    # so there is nothing to double up with and no Aero "box in a box" halo.
    if msg.message == _WM_NCCALCSIZE:
        return _on_nccalcsize(window, msg)
    if msg.message == _WM_NCHITTEST:
        return _on_nchittest(window, msg)
    return None


def _on_nccalcsize(window, msg):
    if not msg.wParam:
        return True, 0
    params = cast(msg.lParam, POINTER(_NCCALCSIZE_PARAMS)).contents
    rect = params.rgrc[0]
    tb = getattr(window, "title_bar", None)
    tb_visible = tb is not None and tb.isVisible()
    maximized = (
        bool(ctypes.windll.user32.IsZoomed(msg.hwnd))
        if msg.hwnd
        else bool(window.isMaximized())
    )
    if maximized and tb_visible:
        # A maximized native window overhangs the monitor by the frame thickness;
        # inset the client so content isn't clipped and the taskbar stays visible.
        # Skipped in immersive fullscreen (title bar hidden) so the client fills the
        # entire monitor edge-to-edge with no inset border.
        th = _resize_border_thickness(window)
        rect.left += th
        rect.top += th
        rect.right -= th
        rect.bottom -= th
    # Returning 0 (full client rect) removes the standard title bar/frame paint.
    # The stray 1px border line is killed via DWMWA_BORDER_COLOR = COLOR_NONE.
    return True, 0


def _on_nchittest(window, msg):
    tb = getattr(window, "title_bar", None)
    if tb is None or not tb.isVisible():
        # Immersive fullscreen: whole window is client area — no resize borders,
        # no caption drag.
        return True, HTCLIENT

    # lParam is physical screen coords.
    x = ctypes.c_short(msg.lParam & 0xFFFF).value
    y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value

    # Edge/corner resize is owned by ``enable_windows_edge_resize`` (Qt grips).
    # Force HTCLIENT on the grip bands so Win32 does not swallow presses via
    # HTLEFT/HTBOTTOMRIGHT (broken under our DWM + NCCALCSIZE chrome).
    hwnd = int(window.winId())
    maximized = bool(window.isMaximized()) or bool(ctypes.windll.user32.IsZoomed(hwnd))
    if not maximized:
        rect = _RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
        dpr = max(1.0, float(window.devicePixelRatioF()))
        border = max(int(round(_WIN_RESIZE_BORDER * dpr)), 8)
        corner = max(int(round(_WIN_RESIZE_CORNER * dpr)), 12)
        top_corner = max(int(round(_WIN_RESIZE_TOP_CORNER * dpr)), 8)
        top_left = max(int(round(_WIN_RESIZE_TOP_LEFT_CORNER * dpr)), 12)
        left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
        on_edge = (
            left <= x < left + border
            or right - border <= x < right
            or top <= y < top + border
            or bottom - border <= y < bottom
            or (left <= x < left + top_left and top <= y < top + top_left)
            or (right - top_corner <= x < right and top <= y < top + top_corner)
            or (left <= x < left + corner and bottom - corner <= y < bottom)
            or (right - corner <= x < right and bottom - corner <= y < bottom)
        )
        if on_edge:
            return True, HTCLIENT

    # Keep the title strip in Qt; Windows caption moves start only on a drag.
    # Including the traffic-light strip — returning None here used to let DefWindowProc
    # treat the top-right as non-client after layout thrash, so HoverEnter never fired
    # on the close/minimize/maximize dots (glyphs looked dead after clicking tabs).
    dpr = max(1.0, float(window.devicePixelRatioF()))
    pos = window.mapFromGlobal(QPoint(int(round(x / dpr)), int(round(y / dpr))))
    px, py = int(pos.x()), int(pos.y())
    if py < tok.TITLE_BAR_HEIGHT and 0 <= px < window.width():
        return True, HTCLIENT

    return None
