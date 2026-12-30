"""Shared frameless dialog chrome — a custom title bar (logo + title + close dot)
that matches the main window's SteempegTitleBar, plus a draggable rounded card.

Dialogs subclass ``SteempegDialog`` and add their widgets to ``self.content_layout``
instead of building their own outer layout, so every window shares one top bar.
"""
from __future__ import annotations

import os
import sys

from PySide6.QtCore import QEvent, Qt, QPoint, QRect, QRectF, QSize, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from steempeg.ui import design_tokens as tok
from steempeg.ui.app_events import dispatch_app_event, suspend_app_events
from steempeg.ui.icon_utils import (
    app_logo_pixmap,
    app_window_icon,
    apply_square_icon,
    chrome_icon_slot_size,
    configure_title_bar_brand_logo,
    square_fit_pixmap,
)
from steempeg.ui.widgets.combo_chrome import COMBO_POPUP_ITEM_RULES, apply_dark_combo_popup
from steempeg.ui.window_chrome import (
    _LinuxEdgeResizeFilter,
    _TrafficLight,
    _linux_prefer_manual_resize,
    install_windows_title_drag,
)

_CARD_RADIUS_PX = 10


def _resolve_center_host(dialog: QWidget, host: QWidget | None) -> QWidget | None:
    """Resolve the outer visible window (main window, never nested QDialog)."""
    ref: QWidget | None = host if isinstance(host, QWidget) else dialog.parentWidget()
    if isinstance(ref, QWidget) and ref.window() is not None:
        ref = ref.window()
    while isinstance(ref, QDialog):
        outer = ref.parentWidget()
        outer_win = outer.window() if isinstance(outer, QWidget) else None
        if outer_win is None or outer_win is ref or not outer_win.isVisible():
            break
        ref = outer_win
    if ref is None or ref is dialog or not ref.isVisible():
        aw = QApplication.activeWindow()
        ref = aw if isinstance(aw, QWidget) and aw is not dialog else None
        while isinstance(ref, QDialog):
            outer = ref.parentWidget()
            outer_win = outer.window() if isinstance(outer, QWidget) else None
            if outer_win is None or outer_win is ref or not outer_win.isVisible():
                break
            ref = outer_win
    return ref if (ref is not None and ref is not dialog and ref.isVisible()) else None


def center_dialog_on_host(dialog: QWidget, host: QWidget | None = None) -> None:
    """Center ``dialog`` over its host window (or screen), clamping to work area."""
    ref = _resolve_center_host(dialog, host)
    dw, dh = dialog.width(), dialog.height()
    if dw <= 1 or dh <= 1:
        hint = dialog.sizeHint()
        dw = max(dw, hint.width(), 1)
        dh = max(dh, hint.height(), 1)
    dw, dh = max(dw, 1), max(dh, 1)

    screen = None
    if ref is not None:
        wh = ref.windowHandle()
        if (
            ref.isWindow()
            and wh is not None
            and wh.isVisible()
            and wh.width() > 0
            and wh.height() > 0
        ):
            ref_rect = QRect(wh.geometry())
        else:
            ref_rect = QRect(ref.mapToGlobal(QPoint(0, 0)), ref.size())
        rw, rh = max(ref_rect.width(), 1), max(ref_rect.height(), 1)
        x = ref_rect.x() + (rw - dw) // 2
        y = ref_rect.y() + (rh - dh) // 2
        screen = QGuiApplication.screenAt(ref_rect.center()) or ref.screen()
    else:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        x = avail.x() + (avail.width() - dw) // 2
        y = avail.y() + (avail.height() - dh) // 2

    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        x = max(avail.x(), min(x, avail.x() + max(0, avail.width() - dw)))
        y = max(avail.y(), min(y, avail.y() + max(0, avail.height() - dh)))
    dialog.move(x, y)


class _DialogTitleBar(QWidget):
    """Logo + title on the left, optional minimize + close dots on the right. Draggable."""

    close_requested = Signal()

    def __init__(
        self,
        dialog: QDialog,
        *,
        title: str,
        show_minimize: bool = False,
        show_maximize: bool = False,
        bar_icon: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._dialog = dialog
        install_windows_title_drag(self, dialog)
        self._drag_offset: QPoint | None = None
        self._linux_drag = None
        if sys.platform.startswith("linux") and _linux_prefer_manual_resize():
            self._linux_drag = _LinuxEdgeResizeFilter(dialog, snap_to_top=False)
        self.setObjectName("SteempegDialogBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(tok.TITLE_BAR_HEIGHT)

        bar_h = tok.TITLE_BAR_HEIGHT
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 0, 10, 0)
        root.setSpacing(0)

        # Square slot capped to bar height — never 16×bar_h (stretches on HD chrome).
        icon_sz = chrome_icon_slot_size(16, bar_height=bar_h)
        icon_path = bar_icon if bar_icon and os.path.isfile(bar_icon) else None
        pixmap = None
        if icon_path:
            source = QPixmap(icon_path)
            if not source.isNull():
                pixmap = square_fit_pixmap(source, icon_sz)
            if pixmap is not None and not pixmap.isNull():
                icon_lbl = QLabel()
                if self._linux_drag is not None:
                    icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                apply_square_icon(icon_lbl, pixmap, icon_sz)
                root.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
                root.addSpacing(7)
        else:
            icon_lbl = QLabel()
            if self._linux_drag is not None:
                icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            icon_lbl.setObjectName("SteempegBrandLogo")
            if configure_title_bar_brand_logo(icon_lbl, bar_height=bar_h):
                root.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
                root.addSpacing(7)
            else:
                icon_lbl.deleteLater()

        title_lbl = QLabel(title)
        if self._linux_drag is not None:
            title_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        title_lbl.setObjectName("SteempegDialogTitle")
        font = QFont()
        font.setFamilies(["Cascadia UI", "Segoe UI Variable", "Segoe UI"])
        font.setPointSize(tok.FONT_TITLE_SIZE)
        font.setWeight(QFont.Weight.DemiBold)
        title_lbl.setFont(font)
        title_lbl.setFixedHeight(bar_h)
        title_lbl.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        title_lbl.setContentsMargins(0, 0, 0, 2)
        root.addWidget(title_lbl)

        root.addStretch(1)

        if show_minimize:
            self.btn_minimize = _TrafficLight(
                tok.TRAFFIC_MINIMIZE, tok.TRAFFIC_MINIMIZE_HOVER, "minimize"
            )
            self.btn_minimize.clicked.connect(dialog.showMinimized)
            root.addWidget(self.btn_minimize, 0, Qt.AlignmentFlag.AlignVCenter)
            root.addSpacing(12)
        else:
            self.btn_minimize = None

        if show_maximize:
            self.btn_maximize = _TrafficLight(
                tok.TRAFFIC_MAXIMIZE, tok.TRAFFIC_MAXIMIZE_HOVER, "maximize"
            )
            self.btn_maximize.setToolTip("Maximize")
            self.btn_maximize.clicked.connect(self._toggle_maximize)
            root.addWidget(self.btn_maximize, 0, Qt.AlignmentFlag.AlignVCenter)
            root.addSpacing(12)
        else:
            self.btn_maximize = None

        self.btn_close = _TrafficLight(tok.TRAFFIC_CLOSE, tok.TRAFFIC_CLOSE_HOVER, "close")
        self.btn_close.clicked.connect(self.close_requested.emit)
        root.addWidget(self.btn_close, 0, Qt.AlignmentFlag.AlignVCenter)

        self.setStyleSheet(
            f"""
            QWidget#SteempegDialogBar {{
                background-color: transparent;
                border: none;
            }}
            QLabel#SteempegDialogTitle {{
                color: {tok.TEXT_TITLE};
                font-family: {tok.FONT_UI};
                background: transparent;
            }}
            """
        )

    def _toggle_maximize(self) -> None:
        """Snap frameless dialogs to the work area (and restore).

        ``QWidget.showMaximized()`` is a no-op (or worse) for translucent
        frameless dialogs — they lack ``WS_MAXIMIZEBOX`` on Windows, and on
        Linux/NVIDIA XWayland native maximize is avoided for the main shell.
        Match ``win32_window_command(..., "maximize_toggle")`` Linux path.
        """
        dlg = self._dialog
        screen = dlg.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        geo = dlg.geometry()
        nearly_max = (
            abs(geo.x() - avail.x()) <= 16
            and abs(geo.y() - avail.y()) <= 16
            and abs(geo.width() - avail.width()) <= 48
            and abs(geo.height() - avail.height()) <= 48
        )
        if dlg.isMaximized() or nearly_max:
            if dlg.isMaximized():
                dlg.showNormal()
            restore = getattr(dlg, "_dialog_restore_geometry", None)
            if isinstance(restore, QRect) and restore.isValid():
                dlg.setGeometry(restore)
            else:
                dlg.setGeometry(avail.adjusted(80, 60, -80, -60))
        else:
            dlg._dialog_restore_geometry = QRect(geo)
            if dlg.isMaximized():
                dlg.showNormal()
            dlg.setGeometry(avail)
        self._sync_maximize_button()

    def _sync_maximize_button(self) -> None:
        if self.btn_maximize is None:
            return
        dlg = self._dialog
        maximized = dlg.isMaximized()
        if not maximized:
            screen = dlg.screen() or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                geo = dlg.geometry()
                maximized = (
                    abs(geo.x() - avail.x()) <= 16
                    and abs(geo.y() - avail.y()) <= 16
                    and abs(geo.width() - avail.width()) <= 48
                    and abs(geo.height() - avail.height()) <= 48
                )
        if maximized:
            self.btn_maximize.setToolTip("Restore")
            self.btn_maximize._glyph = "restore"
        else:
            self.btn_maximize.setToolTip("Maximize")
            self.btn_maximize._glyph = "maximize"
        self.btn_maximize.update()

    # --- Drag the frameless dialog by its title bar -----------------------
    def mousePressEvent(self, event):
        if sys.platform != "win32" and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            if self._linux_drag is not None:
                self._linux_drag.begin_title_drag(event.globalPosition().toPoint())
                event.accept()
                return
            handle = self._dialog.windowHandle()
            if handle is not None:
                try:
                    if handle.startSystemMove():
                        event.accept()
                        return
                except Exception:
                    pass
            self._drag_offset = (
                event.globalPosition().toPoint() - self._dialog.frameGeometry().topLeft()
            )
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._dialog.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class _DialogCard(QWidget):
    """Rounded shell painted with antialiasing — avoids jagged QRegion masks."""

    def __init__(self, parent, *, bar_color: str, bg_color: str, border_color: str | None = None):
        super().__init__(parent)
        from steempeg.ui import ui_theme as ut

        self._bar_fill = QColor(bar_color)
        self._body_fill = QColor(bg_color)
        self._border_color = QColor(border_color or ut.window_border_color())
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_colors(self, bar_color: str, bg_color: str, border_color: str | None = None) -> None:
        self._bar_fill = QColor(bar_color)
        self._body_fill = QColor(bg_color)
        if border_color is not None:
            self._border_color = QColor(border_color)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # Inset by 0.5px so the AA edge sits on pixel centers (less staircasing).
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, _CARD_RADIUS_PX, _CARD_RADIUS_PX)
        title_height = tok.TITLE_BAR_HEIGHT + 1
        painter.setClipRect(0, 0, self.width(), title_height)
        painter.fillPath(path, self._bar_fill)
        painter.setClipRect(0, title_height, self.width(), max(0, self.height() - title_height))
        painter.fillPath(path, self._body_fill)
        painter.setClipping(False)
        pen = QPen(self._border_color, 1.0)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(pen)
        painter.drawPath(path)


class SteempegDialog(QDialog):
    """Frameless dialog with the shared Steempeg title bar.

    Subclasses add their content to ``self.content_layout``. Colors default to the
    active chrome theme so dialogs match the main window's title bar / background.

    ``suppress_map=True`` (portable prewarm): the dialog is demoted to a plain
    ``Qt.Widget`` inside a hidden garage — no top-level HWND, so Windows never
    flashes a native «Steempeg» caption. Call ``release_map_suppression(host)``
    before ``exec()`` to promote it back to a real frameless dialog.
    """

    def __init__(
        self,
        title: str,
        parent=None,
        *,
        bar_color: str | None = None,
        bg_color: str | None = None,
        content_margins: tuple[int, int, int, int] = (16, 16, 16, 16),
        show_minimize: bool = False,
        show_maximize: bool = False,
        suppress_map: bool = False,
        bar_icon: str | None = None,
    ):
        super().__init__(parent)
        self._map_suppressed = bool(suppress_map)
        self._map_host = None
        # GNOME attaches modal X11 dialogs to their parent and ignores moves.
        # A regular top-level window keeps Qt modality but can move on its own.
        window_type = Qt.WindowType.Dialog
        if sys.platform.startswith("linux") and QApplication.platformName() == "xcb":
            window_type = Qt.WindowType.Window
        self._dialog_window_flags = window_type | Qt.WindowType.FramelessWindowHint
        if self._map_suppressed:
            # Demote BEFORE any polish/winId — embedded widget, not a top-level window.
            self.setWindowFlags(Qt.WindowType.Widget)
            self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        else:
            self.setWindowFlags(self._dialog_window_flags)

        from steempeg.ui import ui_theme as ut

        theme = ut.chrome_colors_for_active()
        bar_color = bar_color or theme["title_bar"]
        bg_color = bg_color or theme["app_bg"]
        border_color = theme["border"]
        self._bar_color = bar_color
        self._bg_color = bg_color
        self._border_color = border_color

        self.setWindowTitle(title)
        icon = app_window_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        # Translucent only when allowed on screen — otherwise DWM paints a gray ghost.
        if not self._map_suppressed:
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._card = _DialogCard(
            self,
            bar_color=bar_color,
            bg_color=bg_color,
            border_color=border_color,
        )
        self._card.setObjectName("SteempegDialogCard")
        outer.addWidget(self._card)

        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(1, 1, 1, 1)
        card_layout.setSpacing(0)

        self._title_bar = _DialogTitleBar(
            self,
            title=title,
            show_minimize=show_minimize,
            show_maximize=show_maximize,
            bar_icon=bar_icon,
        )
        self._title_bar.close_requested.connect(self.reject)
        card_layout.addWidget(self._title_bar)

        content = QWidget(self._card)
        content.setObjectName("SteempegDialogContent")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.content_layout = QVBoxLayout(content)
        self.content_layout.setContentsMargins(*content_margins)
        self.content_layout.setSpacing(12)
        card_layout.addWidget(content, 1)

        self._apply_card_chrome(bar_color, bg_color, border_color)
        self._comfort_size: tuple[int, int] | None = None
        # Never use QRegion masks for rounding — they are binary and look jagged.
        self.clearMask()

        if self._map_suppressed:
            self.hide()

    def setVisible(self, visible: bool) -> None:
        if self._map_suppressed and visible:
            return
        want = bool(visible)
        modal_transition = (
            bool(self.isModal())
            and want != bool(self.isVisible())
            and not self._map_suppressed
        )
        if not modal_transition:
            super().setVisible(visible)
            return
        app = QApplication.instance()
        with suspend_app_events(app):
            super().setVisible(visible)
        if want and self.isVisible():
            dispatch_app_event(app, self, QEvent(QEvent.Type.Show))

    def _park_as_embedded_widget(self, garage: QWidget | None = None) -> None:
        """First-time park: embed as Qt.Widget in the garage (no top-level HWND).

        Only used during prewarm construction. After the first real open we keep a
        Dialog HWND and use ``_park_hidden_dialog`` instead — demoting every close
        forced a full setWindowFlags recreate on each Add a Clip (slow open).
        """
        self._map_suppressed = True
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setWindowFlags(Qt.WindowType.Widget)
        if garage is not None:
            self.setParent(garage)
        self.hide()

    def _park_hidden_dialog(self) -> None:
        """Keep the Dialog HWND alive but unmapped between opens (fast reopen)."""
        self._map_suppressed = True
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        # Do NOT clear WA_TranslucentBackground here — after winId() exists,
        # flipping it off/on leaves opaque black corners on the next show.
        self.hide()
        self.reset_title_bar_chrome()

    def reset_title_bar_chrome(self) -> None:
        """Clear stuck traffic-light hover after park/unpark or nested modals."""
        bar = getattr(self, "_title_bar", None)
        if bar is None:
            return
        for attr in ("btn_close", "btn_minimize", "btn_maximize"):
            btn = getattr(bar, attr, None)
            if btn is not None and hasattr(btn, "_set_hovered"):
                btn._set_hovered(False)

    def release_map_suppression(self, host: QWidget | None = None) -> None:
        """Promote / unsuspend immediately before exec()/show()."""
        if host is not None:
            self._map_host = host
        host = self._map_host or host
        flags = self.windowFlags()
        already_dialog = (flags & self._dialog_window_flags) == self._dialog_window_flags

        self._map_suppressed = False
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)

        if not already_dialog:
            # One-time promote from garage Widget → frameless Dialog.
            if host is not None:
                self.setParent(host)
            self.setWindowFlags(self._dialog_window_flags)
            self.hide()

        # Must be True before the window is exposed — opaque HWND = black corners
        # around the rounded card.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setWindowOpacity(1.0)
        self.reset_title_bar_chrome()

    def silent_promote_for_prewarm(self, host: QWidget) -> None:
        """After garage build: create the Dialog HWND once while still unmapped.

        Pays the setWindowFlags cost during idle startup so the first Add a Clip
        click does not stall on HWND creation.
        """
        if not self._map_suppressed:
            return
        if (self.windowFlags() & self._dialog_window_flags) == self._dialog_window_flags:
            return
        self._map_host = host
        # Stay DontShowOnScreen for the entire promote — no visible flash.
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.setParent(host)
        self.setWindowFlags(self._dialog_window_flags)
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        # Build the HWND already translucent so later opens keep rounded corners.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.setWindowOpacity(0.0)
        self.hide()
        self._map_suppressed = True
        # Touch winId only while DontShowOnScreen is set so DWM does not map us.
        try:
            _ = int(self.winId())
        except Exception:
            pass
        self.hide()
        self.setWindowOpacity(0.0)

    def set_comfort_size(self, width: int, height: int) -> None:
        """Design size at desktop density; auto-shrinks on Deck-class screens."""
        self._comfort_size = (int(width), int(height))
        self._apply_scaled_size()

    def _apply_scaled_size(self) -> None:
        if not self._comfort_size:
            return
        from steempeg.ui.ui_density import scaled_dialog_size

        w, h = scaled_dialog_size(*self._comfort_size, parent=self.parent())
        self.setFixedSize(w, h)

    def _resolve_map_size(self) -> QSize:
        """Size used for pre-map centering — keep author size; only fill in if tiny."""
        if self._comfort_size:
            from steempeg.ui.ui_density import scaled_dialog_size

            w, h = scaled_dialog_size(*self._comfort_size, parent=self.parent())
            return QSize(w, h)
        w, h = self.width(), self.height()
        if w >= 80 and h >= 80:
            return QSize(w, h)
        hint = self.sizeHint()
        if hint.width() >= 80 and hint.height() >= 80:
            return QSize(hint.width(), hint.height())
        return QSize(max(w, 80), max(h, 80))

    def _prepare_geometry_before_map(self) -> None:
        """Size + center before the window is mapped.

        Moving a translucent frameless dialog *after* first expose leaves a tiny
        empty dark ghost window on Windows (seen next to Update Center). On
        Linux/XWayland the same flash is a bare micro-surface until resize.

        Only bump size when the pre-map footprint is still ~0×0 — never inflate
        to sizeHint (that blew Shell Chooser / Settings up toward fullscreen).
        """
        self._apply_scaled_size()
        self.ensurePolished()
        sz = self._resolve_map_size()
        if self._comfort_size:
            self.setFixedSize(sz)
        elif self.width() < 80 or self.height() < 80:
            self.resize(sz)
        self._center_on_parent()

    def _show_without_map_flash(self):
        """Create the surface off-screen, then map at the final geometry (Linux)."""
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self._prepare_geometry_before_map()
        super().show()
        self.hide()
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
        self._prepare_geometry_before_map()
        return super().show()

    def show(self):
        if self._map_suppressed:
            return super().show()
        # Windows: size/center once before map (DWM ghost HWND fix).
        # Linux: off-screen warm show so the compositor never flashes a 0×0 frame.
        if sys.platform != "win32":
            return self._show_without_map_flash()
        self._prepare_geometry_before_map()
        return super().show()

    def exec(self):
        if not self._map_suppressed:
            # QDialog.exec() calls show(); still prep once so Windows centers before
            # the modal loop, and Linux has a non-tiny size before map flash guard.
            self._prepare_geometry_before_map()
        try:
            return super().exec()
        finally:
            self._reset_modal_widget_cursors()
            self._resync_cursor_after_modal()

    def _resync_cursor_after_modal(self) -> None:
        # PointingHand on cards/buttons can stick after modal close until move.
        from PySide6.QtCore import QTimer
        from steempeg.ui.window_chrome import force_app_cursor_resync

        force_app_cursor_resync()
        QTimer.singleShot(0, force_app_cursor_resync)
        QTimer.singleShot(50, force_app_cursor_resync)

    def _reset_modal_widget_cursors(self) -> None:
        from PySide6.QtWidgets import QWidget

        try:
            for w in self.findChildren(QWidget):
                try:
                    if hasattr(w, "_set_hovered"):
                        w._set_hovered(False)
                    w.unsetCursor()
                except RuntimeError:
                    pass
            self.unsetCursor()
        except RuntimeError:
            pass

    def showEvent(self, event):
        if self._map_suppressed:
            event.ignore()
            self.hide()
            return
        # Do NOT move/resize here — window is already becoming visible.
        super().showEvent(event)
        self.clearMask()
        self._polish_combo_popups()

    def _polish_combo_popups(self) -> None:
        # Combo popups are separate HWNDs; polish after children exist so Windows
        # light theme cannot force black list text onto our dark popup chrome.
        from PySide6.QtWidgets import QComboBox

        combos = self.findChildren(QComboBox)
        polished_count = getattr(self, "_combo_popups_polished_count", None)
        if polished_count == len(combos):
            return
        for combo in combos:
            apply_dark_combo_popup(combo)
        self._combo_popups_polished_count = len(combos)

    def _center_on_parent(self) -> None:
        """Place the dialog on the parent (or available screen) so HD/Deck windows stay in view."""
        center_dialog_on_host(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.clearMask()

    def _apply_card_chrome(
        self, bar_color: str, bg_color: str, border_color: str | None = None
    ) -> None:
        """Paint the title and content on one continuous rounded surface."""
        self._card.set_colors(bar_color, bg_color, border_color)
        self.setStyleSheet(
            f"""
            QDialog {{
                background-color: transparent;
            }}
            QWidget#SteempegDialogCard {{
                background-color: transparent;
                border: none;
            }}
            QWidget#SteempegDialogContent {{
                background-color: transparent;
            }}
            /* Opaque scroll/stack fills — transparent + OS light palette = white panels. */
            QScrollArea {{
                background-color: {bg_color};
                border: none;
            }}
            QScrollArea > QWidget {{
                background-color: {bg_color};
            }}
            QStackedWidget {{
                background-color: {bg_color};
            }}
            /* Dark combo popups — light ink (OS light theme must not override). */
            {COMBO_POPUP_ITEM_RULES}
            """
        )

    def apply_ui_theme_chrome(self) -> None:
        """Re-tint title bar + body from the active UI theme palette."""
        from steempeg.ui import ui_theme as ut

        colors = ut.chrome_colors_for_active()
        bar = colors["title_bar"]
        bg = colors["app_bg"]
        border = colors["border"]
        self._bar_color = bar
        self._bg_color = bg
        self._border_color = border
        self._apply_card_chrome(bar, bg, border)
