"""Companion widgets and tool-window helpers for ``steempeg.ui.player.controls.timeline``."""
from __future__ import annotations

import sys
from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QAbstractSlider,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)
from steempeg.ui.pro_appearance import accent_qcolor
from steempeg.ui import design_tokens as tok
from steempeg.ui.interface_scale import InterfaceScale
from steempeg.core.preview_decoder import WIDTH as PREVIEW_WIDTH, HEIGHT as PREVIEW_HEIGHT


def _detach_timeline_tool(widget) -> None:
    """Drop Win32 owner so Tool ``show()`` cannot bury Explorer/browser tabs."""
    if sys.platform != "win32" or widget is None:
        return
    try:
        from steempeg.infra.window_focus import detach_tool_ownership

        detach_tool_ownership(widget)
    except Exception:
        pass


def _show_timeline_tool(widget) -> None:
    """Show a frameless timeline Tool without activating / re-stacking the shell."""
    if widget is None:
        return
    try:
        widget.setAttribute(Qt.WA_DontShowOnScreen, False)
        widget.setAttribute(Qt.WA_ShowWithoutActivating, True)
    except Exception:
        pass
    _detach_timeline_tool(widget)
    if sys.platform == "win32":
        try:
            import ctypes

            widget.createWinId()
            hwnd = int(widget.winId())
            if hwnd:
                # SW_SHOWNOACTIVATE — same path as queue hover / buffering overlay.
                ctypes.windll.user32.ShowWindow(hwnd, 4)
                if not widget.isVisible():
                    widget.setVisible(True)
                return
        except Exception:
            pass
    widget.show()


def _timeline_strip_fill() -> str:
    from steempeg.ui import ui_theme as ut

    return ut.active_palette().bg_timeline_strip


def _paint_timeline_marker_pixmap(
    painter: QPainter,
    pix: QPixmap,
    draw_x: float,
    draw_y: float,
    *,
    scale: float = 1.0,
) -> None:
    """Draw a DPR-aware marker pixmap into an explicit logical ``QRectF``.

    Always use the rect path (Windows + Linux). ``drawPixmap(QPointF)`` can
    under-size or smear pins depending on compositor / DPR; the rect path
    matches the Linux/Deck fix and keeps cold-start Windows pins readable.
    Hover scale is done via the target rect (no ``painter.scale``).
    """
    dpr = max(float(pix.devicePixelRatio() or 1.0), 1.0)
    lw = pix.width() / dpr
    lh = pix.height() / dpr
    if scale != 1.0:
        cx = draw_x + lw / 2.0
        cy = draw_y + lh / 2.0
        lw *= scale
        lh *= scale
        draw_x = cx - lw / 2.0
        draw_y = cy - lh / 2.0
    target = QRectF(draw_x, draw_y, lw, lh)
    source = QRectF(0.0, 0.0, float(pix.width()), float(pix.height()))
    painter.drawPixmap(target, pix, source)


class _TimelineMarkerTip(QFrame):
    """Marker hover card under the strip: caret toward the pin, icon disc, title + note.

    Painted chrome + window mask — QSS radius on a Tool HWND leaves square corner
    fill, and Win11 would otherwise round / border the HWND itself.
    """

    _RADIUS = 10.0
    _CARET_W = 14.0
    _CARET_H = 7.0
    _ICON_DISC = 28
    _ICON_PX = 18
    _DESC_MAX_W = 280
    _APPEAR_MS = 150
    _SLIDE_PX = 5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("timelineMarkerTip")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._caret_x = 0.0
        self._target_pos = QPoint()

        row = QHBoxLayout(self)
        row.setContentsMargins(10, int(self._CARET_H) + 8, 14, 8)
        row.setSpacing(10)
        self._icon = QLabel(self)
        self._icon.setFixedSize(self._ICON_DISC, self._ICON_DISC)
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self._title = QLabel(self)
        self._title.setTextFormat(Qt.TextFormat.PlainText)
        self._desc = QLabel(self)
        self._desc.setTextFormat(Qt.TextFormat.PlainText)
        self._desc.setWordWrap(True)
        text_col.addWidget(self._title)
        text_col.addWidget(self._desc)
        row.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addLayout(text_col)

        self._anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._anim.setDuration(self._APPEAR_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide = QPropertyAnimation(self, b"pos", self)
        self._slide.setDuration(self._APPEAR_MS)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.apply_theme()

    def apply_theme(self) -> None:
        from steempeg.ui import ui_theme as ut

        _, _, _, fg = ut.timeline_hover_preview_colors()
        self._icon.setStyleSheet(
            "background-color: rgba(255, 255, 255, 22);"
            f" border-radius: {self._ICON_DISC // 2}px;"
        )
        # Fonts live on the widgets. A stylesheet font is what gets painted, but
        # fontMetrics() keeps the widget font, so a measured width clips the glyphs.
        title_font = QFont(tok.FONT_FAMILIES[0])
        title_font.setPixelSize(13)
        title_font.setWeight(QFont.Weight.Bold)
        self._title.setFont(title_font)
        desc_font = QFont(tok.FONT_FAMILIES[0])
        desc_font.setPixelSize(11)
        desc_font.setWeight(QFont.Weight.Normal)
        self._desc.setFont(desc_font)
        self._title.setStyleSheet(f"background: transparent; color: {fg};")
        self._desc.setStyleSheet("background: transparent; color: #a8a8a8;")

    def _fit_card(self, title: str, desc: str, *, icon_on: bool) -> None:
        """Size the card to this marker's own text.

        A word-wrapped label that is already on screen reports its current
        width as the preferred width, so a short neighbour kept the long card.
        """
        self._title.setText(title)
        self._desc.setText(desc)
        self._desc.setVisible(bool(desc))
        self._title.setMinimumWidth(0)
        self._title.setMaximumWidth(16777215)
        self._desc.setMinimumWidth(0)
        self._desc.setMaximumWidth(16777215)

        title_w = self._title.fontMetrics().horizontalAdvance(title) + 8
        if desc:
            desc_w = min(
                self._desc.fontMetrics().horizontalAdvance(desc) + 8,
                self._DESC_MAX_W,
            )
        else:
            desc_w = 0
        text_w = max(title_w, desc_w, 1)
        self._title.setFixedWidth(text_w)
        if desc:
            self._desc.setFixedWidth(text_w)
            desc_h = self._desc.fontMetrics().boundingRect(
                QRect(0, 0, text_w, 1000),
                int(Qt.TextFlag.TextWordWrap),
                desc,
            ).height()
        else:
            desc_h = 0
        text_h = self._title.fontMetrics().height()
        if desc_h:
            text_h += 1 + desc_h

        margins = self.layout().contentsMargins()
        card_w = margins.left() + margins.right() + text_w
        row_h = text_h
        if icon_on:
            card_w += self._ICON_DISC + self.layout().spacing()
            row_h = max(row_h, self._ICON_DISC)
        card_h = margins.top() + margins.bottom() + row_h
        # resize() alone loses to the layout's previous size hint, which clips
        # the new text or keeps the previous marker's width.
        self.setFixedSize(card_w, card_h)
        self.layout().activate()

    def show_marker(self, title: str, desc: str, pix, anchor_x: int, top_y: int) -> None:
        """Pop under ``top_y`` with the caret on global ``anchor_x``."""
        was_visible = self.isVisible()
        icon_on = pix is not None and not pix.isNull()
        if icon_on:
            from steempeg.ui.icon_utils import square_fit_pixmap

            self._icon.setPixmap(square_fit_pixmap(pix, self._ICON_PX))
            self._icon.show()
        else:
            self._icon.clear()
            self._icon.hide()
        self._fit_card(title, desc, icon_on=icon_on)

        w = self.width()
        x = int(anchor_x - w / 2)
        screen = QApplication.screenAt(QPoint(int(anchor_x), int(top_y)))
        if screen is not None:
            geo = screen.availableGeometry()
            x = max(geo.left() + 4, min(x, geo.right() - w - 4))
        edge = self._RADIUS + self._CARET_W / 2 + 2
        self._caret_x = max(edge, min(float(anchor_x - x), w - edge))
        self._apply_mask()
        self.update()

        self._target_pos = QPoint(x, int(top_y))
        self._anim.stop()
        self._slide.stop()
        if was_visible:
            self.move(self._target_pos)
            self.setWindowOpacity(1.0)
            return
        start = QPoint(x, int(top_y) - self._SLIDE_PX)
        self.move(start)
        self.setWindowOpacity(0.0)
        _show_timeline_tool(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._slide.setStartValue(start)
        self._slide.setEndValue(self._target_pos)
        self._anim.start()
        self._slide.start()

    def hideEvent(self, event):
        self._anim.stop()
        self._slide.stop()
        super().hideEvent(event)

    def _shape(self, inset: float = 0.5) -> QPainterPath:
        r = QRectF(self.rect()).adjusted(inset, self._CARET_H + inset, -inset, -inset)
        path = QPainterPath()
        path.addRoundedRect(r, self._RADIUS, self._RADIUS)
        caret = QPainterPath()
        cx = self._caret_x
        caret.moveTo(cx - self._CARET_W / 2, r.top() + 1.0)
        caret.lineTo(cx, inset)
        caret.lineTo(cx + self._CARET_W / 2, r.top() + 1.0)
        caret.closeSubpath()
        return path.united(caret)

    def _apply_mask(self) -> None:
        # Keep the full painted border inside the integer window mask.
        poly = self._shape(inset=0.0).toFillPolygon().toPolygon()
        if poly.isEmpty():
            self.clearMask()
        else:
            self.setMask(QRegion(poly))
        if sys.platform == "win32":
            try:
                import ctypes

                hwnd = int(self.winId())
                pref = ctypes.c_int(1)  # DWMWCP_DONOTROUND
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref)
                )
            except Exception:
                pass

    def paintEvent(self, event):
        from steempeg.ui import ui_theme as ut

        bg, border, _, _ = ut.timeline_hover_preview_colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = self._shape()
        painter.fillPath(path, QColor(bg))
        painter.setPen(QPen(QColor(border), 1.0))
        painter.drawPath(path)


class TimelineOverviewScrollBar(QScrollBar):
    """Rounded zoom overview strip + white playhead stick on full duration.

    Thumb keeps a grab-friendly minimum width. Past that zoom, a lighter
    inner pill shrinks/moves inside the outer thumb to show true viewport
    scale and position (giga-zoom nest).
    """

    # Match the filled pill look from the player chrome screenshots.
    _TRACK = QColor("#4a4a4a")
    _THUMB = QColor("#9f8dba")
    _THUMB_HOVER = QColor("#cdbfe6")
    # Inner nest — darker violet so it reads against the outer thumb
    # (white is reserved for the playhead stick).
    _THUMB_INNER = QColor("#5c4d7a")
    _THUMB_INNER_HOVER = QColor("#6e5c91")
    _MARK = QColor("#ffffff")
    _MIN_THUMB_W = 30
    _M_L = 4
    _M_R = 4
    _M_T = 0
    _M_B = 5

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self._canvas = None
        self._menu_open = False
        self._dragging = False
        self._drag_offset_x = 0.0
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

    def _value_for_thumb_left(self, thumb_left: float, groove: QRect, thumb_w: int) -> int:
        gmin, gmax = int(self.minimum()), int(self.maximum())
        span = gmax - gmin
        if span <= 0:
            return gmin
        usable = max(1, int(groove.width()) - int(thumb_w))
        clamped = max(0.0, min(float(usable), float(thumb_left) - float(groove.left())))
        return gmin + int(round((clamped / float(usable)) * float(span)))

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        if self._canvas is None or int(self.maximum()) <= int(self.minimum()):
            return super().mousePressEvent(event)
        groove = self._groove_rect()
        thumb = self._thumb_rect(groove)
        scale = float(self._canvas.interface_scale.factor)
        pad = max(6.0, 6.0 * scale)
        px = float(event.position().x())
        if thumb.left() - pad <= px <= thumb.right() + pad:
            self._drag_offset_x = px - float(thumb.left())
        else:
            self._drag_offset_x = float(thumb.width()) * 0.5
            self.setValue(
                self._value_for_thumb_left(
                    px - self._drag_offset_x, groove, thumb.width()
                )
            )
        self._dragging = True
        self.setSliderDown(True)
        self.update()
        event.accept()

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._dragging and self._canvas is not None:
            groove = self._groove_rect()
            thumb = self._thumb_rect(groove)
            self.setValue(
                self._value_for_thumb_left(
                    float(event.position().x()) - self._drag_offset_x,
                    groove,
                    thumb.width(),
                )
            )
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self.setSliderDown(False)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def set_canvas(self, canvas) -> None:
        self._canvas = canvas

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def refresh_caret(self) -> None:
        self.update()

    def contextMenuEvent(self, event):  # noqa: N802
        self._show_context_menu(event.pos())
        event.accept()

    def _show_context_menu(self, position: QPoint) -> None:
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.asset_menu import AssetMenu

        menu = AssetMenu(self)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())
        actions = (
            ("Scroll here", QAbstractSlider.SliderAction.SliderMove),
            ("Left edge", QAbstractSlider.SliderAction.SliderToMinimum),
            ("Right edge", QAbstractSlider.SliderAction.SliderToMaximum),
            ("Page left", QAbstractSlider.SliderAction.SliderPageStepSub),
            ("Page right", QAbstractSlider.SliderAction.SliderPageStepAdd),
            ("Scroll left", QAbstractSlider.SliderAction.SliderSingleStepSub),
            ("Scroll right", QAbstractSlider.SliderAction.SliderSingleStepAdd),
        )
        for label, action_type in actions:
            action = menu.addAction(label)
            action.setData(action_type)
        self._menu_open = True
        self.update()
        try:
            chosen = menu.exec(self.mapToGlobal(position))
        finally:
            self._menu_open = False
            self.update()
        if chosen is not None:
            action_type = chosen.data()
            if action_type == QAbstractSlider.SliderAction.SliderMove:
                ratio = max(0.0, min(1.0, position.x() / max(1, self.width())))
                self.setValue(self.minimum() + round(
                    ratio * (self.maximum() - self.minimum())
                ))
            else:
                self.triggerAction(action_type)

    def _groove_rect(self) -> QRect:
        px = self._canvas.interface_scale.pixels
        return self.rect().adjusted(px(self._M_L), px(self._M_T), -px(self._M_R), -px(self._M_B))

    def _true_thumb_width(self, groove: QRect) -> float:
        """Unclamped viewport width in groove px (can be < min grab width)."""
        gmin, gmax = int(self.minimum()), int(self.maximum())
        page = max(1, int(self.pageStep()))
        span = gmax - gmin
        gw = max(1, float(groove.width()))
        if span <= 0:
            return gw
        return gw * float(page) / float(span + page)

    def _thumb_rect(self, groove: QRect) -> QRect:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        thumb = self.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar,
            opt,
            QStyle.SubControl.SC_ScrollBarSlider,
            self,
        )
        if thumb.width() > 1 and thumb.height() > 1:
            return QRect(thumb.x(), groove.y(), thumb.width(), groove.height())

        gmin, gmax = int(self.minimum()), int(self.maximum())
        page = max(1, int(self.pageStep()))
        span = gmax - gmin
        gw = max(1, groove.width())
        if span <= 0:
            return QRect(groove.left(), groove.top(), gw, groove.height())
        thumb_w = max(self._canvas.interface_scale.pixels(self._MIN_THUMB_W),
                      int(round(gw * page / float(span + page))))
        thumb_w = min(thumb_w, gw)
        usable = max(0, gw - thumb_w)
        x = groove.left() + int(round(usable * (int(self.value()) - gmin) / float(span)))
        return QRect(x, groove.top(), thumb_w, groove.height())

    def paintEvent(self, event):
        # Full custom paint so the white stick cannot be covered by QSS.
        if self._canvas is None:
            return
        groove = self._groove_rect()
        if groove.width() <= 1 or groove.height() <= 1:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillRect(self.rect(), QColor(_timeline_strip_fill()))
        scale = self._canvas.interface_scale.factor

        # Capsule track (full round ends).
        radius = float(groove.height()) * 0.5
        painter.setBrush(self._TRACK)
        painter.drawRoundedRect(QRectF(groove), radius, radius)

        thumb = self._thumb_rect(groove)
        active = self.underMouse() or self.isSliderDown() or self._menu_open
        if thumb.width() > 0 and thumb.height() > 0:
            painter.setBrush(accent_qcolor(self._THUMB_HOVER if active else self._THUMB))
            painter.drawRoundedRect(QRectF(thumb), radius, radius)

            # Giga-zoom nest: outer stays at min grab width; inner shows true scale.
            true_w = self._true_thumb_width(groove)
            outer_w = float(thumb.width())
            if true_w + 0.5 < outer_w:
                inner_w = max(2.0 * scale, true_w)
                # Keep a visible sliver even at extreme zoom.
                if inner_w > outer_w - scale:
                    inner_w = max(2.0 * scale, outer_w - scale)
                # The outer pill is the grab target. Keep the true viewport
                # indicator centered inside it at every zoom level.
                inner_x = float(thumb.left()) + (outer_w - inner_w) * 0.5
                inset = scale
                inner_h = max(2.0 * scale, float(thumb.height()) - inset * 2.0)
                inner_y = float(thumb.top()) + inset
                inner_r = max(scale, inner_h * 0.5)
                painter.setBrush(
                    accent_qcolor(self._THUMB_INNER_HOVER if active else self._THUMB_INNER)
                )
                painter.drawRoundedRect(
                    QRectF(inner_x, inner_y, inner_w, inner_h),
                    inner_r,
                    inner_r,
                )

        canvas = self._canvas
        if canvas is not None:
            duration = float(getattr(canvas, "duration_ms", 0) or 0)
            if duration > 1.0:
                ms = float(getattr(canvas, "visual_ms", 0) or 0)
                ratio = max(0.0, min(1.0, ms / duration))
                x = float(groove.left()) + ratio * float(groove.width())
                edge = 2.0 * scale
                x = max(float(groove.left()) + edge, min(float(groove.right()) - edge, x))
                stick_w = 3.0 * scale
                painter.setBrush(self._MARK)
                painter.drawRoundedRect(
                    QRectF(
                        x - stick_w * 0.5,
                        float(groove.top()) + scale,
                        stick_w,
                        max(edge, float(groove.height()) - edge),
                    ),
                    scale,
                    scale,
                )

        painter.end()


class CustomTimelineWidget(QScrollArea):
    interface_scale_changed = Signal(object)
    pause_requested = Signal()        
    seek_requested = Signal(int)      
    playhead_time_changed = Signal(int)
    resume_requested = Signal()
    trim_changed = Signal(int, int)
    trim_state_changed = Signal(object)
    

    screenshot_requested = Signal(object)
    screenshot_preview_requested = Signal(object)
    add_marker_requested = Signal(float)
    open_steam_screenshot_requested = Signal(object)
    open_steam_screenshot_folder_requested = Signal(object)
    open_marker_settings_requested = Signal(object)
    duplicate_marker_requested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMouseTracking(True)
        overview = TimelineOverviewScrollBar(Qt.Orientation.Horizontal, self)
        self.setHorizontalScrollBar(overview)

        from steempeg.ui.player.controls.timeline import TimelineCanvas

        self.canvas = TimelineCanvas(self)
        self.canvas.repeat_changed.connect(self._apply_timeline_chrome_stylesheet)
        self.canvas.trim_changed.connect(lambda *_: self.canvas._remember_repeat_range())
        overview.set_canvas(self.canvas)
        self.canvas._overview_bar = overview
        self.setWidget(self.canvas)
        self.setWidgetResizable(False)
        vp = self.viewport()
        if vp is not None:
            vp.setMouseTracking(True)
        
        self.canvas.pause_requested.connect(self.pause_requested.emit)
        self.canvas.seek_requested.connect(self.seek_requested.emit)
        self.canvas.playhead_time_changed.connect(self.playhead_time_changed.emit)
        self.canvas.resume_requested.connect(self.resume_requested.emit)
        self.canvas.trim_changed.connect(self.trim_changed.emit)
        self.canvas.trim_controller.state_changed.connect(self.trim_state_changed.emit)
        
        # Connecting the Canvas to the Widget
        self.canvas.screenshot_requested.connect(self.screenshot_requested.emit)
        self.canvas.screenshot_preview_requested.connect(self.screenshot_preview_requested.emit)
        self.canvas.add_marker_requested.connect(self.add_marker_requested.emit)
        self.canvas.open_steam_screenshot_requested.connect(self.open_steam_screenshot_requested.emit)
        self.canvas.open_steam_screenshot_folder_requested.connect(
            self.open_steam_screenshot_folder_requested.emit
        )
        self.canvas.open_marker_settings_requested.connect(
            self.open_marker_settings_requested.emit
        )
        self.canvas.duplicate_marker_requested.connect(
            self.duplicate_marker_requested.emit
        )

        # The CONTAINER is rigidly and permanently set to 38px! No changes when zooming, nothing will creep up!        self.setFixedHeight(38)

        self._timeline_top_gap = 0    # Gap from divisions to strip
        self._timeline_bar_h = 13    # Height of the scrollbar itself
        self._timeline_bottom_gap = 5  # Gap from the bottom of the strip to the button panel
        self._recompute_container_height()

        # Customize styles: the f-line will insert your gaps directly into the style sheet!
        self._apply_timeline_chrome_stylesheet()
        # Own stylesheet on the bar so parent QSS cannot repaint over the stick.
        overview.setStyleSheet(self._overview_bar_stylesheet())
        self.zoom_level = 1.0
        self.update_scrollbar_visibility()
        self._pending_interface_scale = None
        self._scaled_view_geometry = None
        self._scale_view_anchor = None
        self._scale_restore_timer = QTimer(self)
        self._scale_restore_timer.setSingleShot(True)
        self._scale_restore_timer.timeout.connect(self._restore_scaled_viewport)
        self.canvas.interaction_finished.connect(self._apply_pending_interface_scale)
        overview.sliderReleased.connect(self._apply_pending_interface_scale)
        controller = getattr(QApplication.instance(), "timeline_interface_scale", None)
        if controller is not None:
            controller.changed.connect(self.set_interface_scale)
            self.set_interface_scale(controller.scale)
            for keys, direction in (
                (("Ctrl++", "Ctrl+=", "Ctrl+Shift++", "Ctrl+Shift+="), 1),
                (("Ctrl+-",), -1),
            ):
                shortcut = QShortcut(self)
                shortcut.setKeys([QKeySequence(key) for key in keys])
                shortcut.setEnabled(controller.shortcuts_enabled)
                controller.shortcuts_enabled_changed.connect(shortcut.setEnabled)
                shortcut.activated.connect(lambda step=direction: controller.step(step))

    def set_interface_scale(self, scale: InterfaceScale) -> None:
        bar = self.horizontalScrollBar()
        if self.canvas.drag_state != "none" or bar.isSliderDown():
            self._pending_interface_scale = scale
            return
        self._pending_interface_scale = None
        if scale == self.canvas.interface_scale:
            return
        if scale.factor == self.canvas.interface_scale.factor:
            self.canvas.interface_scale = scale
            return

        geometry = self._viewport_geometry()
        if not self._scale_restore_timer.isActive() and geometry != self._scaled_view_geometry:
            old_scroll, viewport_width, _, _ = geometry
            self._scale_view_anchor = (
                old_scroll == bar.minimum(),
                old_scroll == bar.maximum(),
                self.canvas.x_to_ms(old_scroll + viewport_width / 2),
            )

        self.canvas.set_interface_scale(scale)
        self._apply_timeline_chrome_stylesheet()
        bar.setStyleSheet(self._overview_bar_stylesheet())
        self._recompute_container_height()
        # QScrollArea can recompute its viewport after the stylesheet change.
        self._scale_restore_timer.start(0)
        self.interface_scale_changed.emit(scale)

    def _viewport_geometry(self):
        return (
            self.horizontalScrollBar().value(), self.viewport().width(),
            self.canvas.width(), self.canvas.duration_ms,
        )

    def _restore_scaled_viewport(self) -> None:
        bar = self.horizontalScrollBar()
        at_left, at_right, center_ms = self._scale_view_anchor
        self._resize_canvas_to_viewport()
        if at_left:
            bar.setValue(bar.minimum())
        elif at_right:
            bar.setValue(bar.maximum())
        else:
            bar.setValue(round(self.canvas.ms_to_x(center_ms) - self.viewport().width() / 2))
        # Preserve the original time across consecutive scale changes instead
        # of treating the rounded scrollbar value as a fresh user position.
        self._scaled_view_geometry = self._viewport_geometry()
        bar.update()

    def _apply_pending_interface_scale(self) -> None:
        if self._pending_interface_scale is not None:
            self.set_interface_scale(self._pending_interface_scale)

    def _recompute_container_height(self) -> None:
        total_h = (
            self.canvas._CANVAS_H + self._timeline_top_gap
            + self._timeline_bar_h + self._timeline_bottom_gap + 6
        )
        self.setFixedHeight(self.canvas.interface_scale.pixels(total_h))

    def _overview_bar_stylesheet(self) -> str:
        px = self.canvas.interface_scale.pixels
        return f"""
            QScrollBar:horizontal {{
                height: {px(self._timeline_bar_h)}px;
                background: transparent;
                border: none;
                margin: {px(self._timeline_top_gap)}px {px(4)}px {px(self._timeline_bottom_gap)}px;
            }}
            QScrollBar::handle:horizontal {{
                background: transparent;
                min-width: {px(TimelineOverviewScrollBar._MIN_THUMB_W)}px;
            }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
                width: 0px;
            }}
        """

    def _apply_timeline_chrome_stylesheet(self) -> None:
        from steempeg.ui import ui_theme as ut

        self.setStyleSheet(
            ut.timeline_strip_stylesheet(
                repeating=self.canvas.repeat_enabled, scale=self.canvas.interface_scale
            )
            + self._overview_bar_stylesheet()
        )

    def apply_strip_size(self, size: object | None = None) -> None:
        """Live-apply Settings S/M/L to the time ruler (track height unchanged)."""
        from steempeg.ui.timeline_strip_size import (
            get_timeline_strip_size,
            metrics_for,
            set_timeline_strip_size,
        )

        if size is not None:
            set_timeline_strip_size(size)
        metrics = metrics_for(get_timeline_strip_size())
        self.canvas.apply_strip_metrics(metrics)
        self._recompute_container_height()
        self._apply_timeline_chrome_stylesheet()
        overview = self.horizontalScrollBar()
        if overview is not None:
            overview.setStyleSheet(self._overview_bar_stylesheet())
        self.canvas.resize(max(1, self.canvas.width()), self.canvas.scaled_height)
        self.updateGeometry()
        self.update_scrollbar_visibility()
        if hasattr(overview, "refresh_caret"):
            overview.refresh_caret()
        elif overview is not None and overview.isVisible():
            overview.update()

    def apply_tooltip_theme(self) -> None:
        """Re-tint canvas floating scrub tip for the active UI theme."""
        canvas = getattr(self, "canvas", None)
        if canvas is not None and hasattr(canvas, "apply_tooltip_theme"):
            canvas.apply_tooltip_theme()

    def set_zoom_state(self, zoom_level: float, scroll_x: int = 0) -> None:
        """Restore timeline zoom/scroll without wheel interaction (per-clip session)."""
        self.zoom_level = max(1.0, float(zoom_level))
        base_width = max(1, self.viewport().width())
        new_width = max(base_width, int(base_width * self.zoom_level))
        self.canvas.setMinimumWidth(new_width)
        self.canvas.resize(new_width, self.canvas.height())
        self.update_scrollbar_visibility()
        bar = self.horizontalScrollBar()
        if bar is not None:
            bar.setValue(max(0, int(scroll_x))) 

    def update_scrollbar_visibility(self):
        """ Toggles the scrollbar ON/OFF, LEAVING the container height constant """
        if self.zoom_level <= 1.01:
            # There is no scrollbar - hide it at the root
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        else:
           # There is a scale: we draw a thin horizontal line without compressing the canvas
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
            self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.updateGeometry()
        bar = self.horizontalScrollBar()
        if bar is not None and hasattr(bar, "refresh_caret"):
            bar.refresh_caret()
        elif bar is not None and bar.isVisible():
            bar.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_canvas_to_viewport()

    def _resize_canvas_to_viewport(self):
        base_width = self.viewport().width()
        new_width = max(base_width, int(base_width * self.zoom_level))
        self.canvas.setMinimumWidth(new_width)
        self.canvas.resize(new_width, self.canvas.height())

    def handle_zoom(self, event):
        delta = event.angleDelta().y()
        if delta == 0: return
        zoom_factor = 1.15 if delta > 0 else 0.85 
        
        old_zoom = self.zoom_level
        
        # We're raising the limit from 100 to 3,000!
        new_zoom = max(1.0, min(old_zoom * zoom_factor, 3000.0))
        
        if new_zoom == old_zoom: return
        self.zoom_level = new_zoom

        # GLUING THE STICK TO THE CANVAS
        self.canvas.is_zooming = True
        if hasattr(self, '_zoom_timer'):
            self._zoom_timer.stop()
        else:
            self._zoom_timer = QTimer(self)
            self._zoom_timer.setSingleShot(True)
            # 150ms after the wheel stops, lift the freeze.
            self._zoom_timer.timeout.connect(lambda: setattr(self.canvas, 'is_zooming', False))
        self._zoom_timer.start(150)

        # Treat the mouse globally
        viewport_pos = self.viewport().mapFromGlobal(event.globalPosition().toPoint())
        mouse_x = viewport_pos.x()
        
        h_bar = self.horizontalScrollBar()
        old_scroll = h_bar.value()
        
        target_x_canvas = old_scroll + mouse_x
        old_width = self.canvas.width()
        ratio = target_x_canvas / old_width if old_width > 0 else 0

        # Stretching the Canvas
        base_width = self.viewport().width()
        new_width = max(base_width, int(base_width * new_zoom))
        self.canvas.setMinimumWidth(new_width)
        self.canvas.resize(new_width, self.canvas.height())

        
        new_scroll = int((new_width * ratio) - mouse_x)
        h_bar.setValue(new_scroll)
        self.update_scrollbar_visibility()

    def wheelEvent(self, event):
        if (event.modifiers() & Qt.AltModifier) or (event.modifiers() & Qt.ControlModifier):
            self.handle_zoom(event)
            event.accept()
        else:
            # Scrolling without holding Alt/Ctrl moves the strip left/right!
            delta = event.angleDelta().y()
            if delta != 0:
                h_bar = self.horizontalScrollBar()
                old_val = h_bar.value()

                step = 40
                if delta < 0:
                    new_val = old_val + step
                else:
                    new_val = old_val - step
                h_bar.setValue(max(h_bar.minimum(), min(new_val, h_bar.maximum())))
                event.accept()
            else:
                super().wheelEvent(event)

    @property
    def trim_controller(self):
        return self.canvas.trim_controller

    @property
    def trim_model(self):
        return self.canvas.trim_model

    @property
    def is_trim_mode(self): return self.canvas.is_trim_mode
    @property
    def trim_start_ms(self): return self.canvas.trim_start_ms
    @property
    def trim_end_ms(self): return self.canvas.trim_end_ms
    @property
    def visual_ms(self): return self.canvas.visual_ms
    @property
    def preview_widget(self):
        return getattr(self.canvas, "preview_widget", None)

    @property
    def sniper(self):
        return getattr(self.canvas, "sniper", None)

    @property
    def thumb_dir(self): return getattr(self.canvas, 'thumb_dir', None)
    @thumb_dir.setter
    def thumb_dir(self, val):
        self.canvas.thumb_dir = val
        if val:
            src = (
                getattr(self.canvas, "sniper_source_path", "")
                or getattr(self.canvas, "current_video_path", "")
                or ""
            )
            self.canvas._thumb_dir_media_path = src
        else:
            self.canvas._thumb_dir_media_path = ''

    @property
    def current_video_path(self):
        return self.canvas.current_video_path

    @property
    def sniper_source_path(self):
        return getattr(self.canvas, "sniper_source_path", "") or ""

    @sniper_source_path.setter
    def sniper_source_path(self, val):
        self.canvas.sniper_source_path = val or ""

    @current_video_path.setter
    def current_video_path(self, val):
        val = val or ""
        old = getattr(self.canvas, 'current_video_path', '') or ''
        if not val:
            self.canvas.sniper_source_path = ""
        new_sniper = (self.canvas.sniper_source_path or val) if val else ""
        if hasattr(self.canvas, 'sniper') and self.canvas.sniper:
            norm = self.canvas._norm_media_path
            if norm(new_sniper) != norm(self.canvas.sniper.video_path):
                self.canvas.sniper.kill_worker()
            self.canvas.sniper.video_path = new_sniper
        if val != old:
            self.canvas._hover_preview_bucket = -1
            self.canvas.thumb_dir = None
            self.canvas._thumb_dir_media_path = ''
            if hasattr(self.canvas, 'preview_widget'):
                self.canvas.preview_widget.clear_for_new_media()
        self.canvas.current_video_path = val

    def force_jump(self, ms, *, seek=True): self.canvas.force_jump(ms, seek=seek)
    def set_duration(self, ms): self.canvas.set_duration(ms)
    def set_vlc_time(self, ms, is_p, *, at_eof: bool = False):
        self.canvas.set_vlc_time(ms, is_p, at_eof=at_eof)
    def enable_trim_mode(self): self.canvas.enable_trim_mode()
    def disable_trim_mode(
        self,
        *,
        record_undo: bool = True,
        clear_history: bool = False,
    ):
        self.canvas.disable_trim_mode(
            record_undo=record_undo,
            clear_history=clear_history,
        )


class PreviewSpinnerOverlay(QWidget):
    """MPV-style loading arc over the hover thumbnail (no text)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._angle = 0
        self._spin = QTimer(self)
        self._spin.setInterval(33)
        self._spin.timeout.connect(self._advance)
        self.hide()

    def _advance(self):
        self._angle = (self._angle + 24) % 360
        self.update()

    def start(self):
        if not self._spin.isActive():
            self._spin.start()
        self.show()
        self.raise_()

    def stop(self):
        self._spin.stop()
        self.hide()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 110))

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        radius = 14.0
        pen = QPen(accent_qcolor(QColor("#b29ae7")))
        pen.setWidth(4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(
            int(cx - radius), int(cy - radius), int(2 * radius), int(2 * radius),
            self._angle * 16, 110 * 16,
        )


class SniperSensorBadge(QWidget):
    """Tiny corner sensor on the hover tip: RAM / DISK / … / PyAV / FFmpeg / MISS."""

    _PAD_X = 6
    _PAD_Y = 3

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._text = ""
        self._bg = QColor(0, 0, 0, 0)
        self._fg = QColor("#ffffff")
        self.hide()

    def set_state(self, state: str, elapsed_ms: float = 0.0) -> None:
        key = (state or "").strip().lower()
        if key in ("", "idle", "hide"):
            self.hide()
            return
        if key == "disk":
            ms = int(round(float(elapsed_ms or 0.0)))
            self._text = f"DISK {ms}ms" if ms > 0 else "DISK"
            self._bg = QColor(40, 44, 52, 210)
            self._fg = QColor("#c8cdd6")
        elif key == "gen":
            self._text = "…"
            self._bg = QColor(120, 78, 18, 220)
            self._fg = QColor("#ffd27a")
        elif key in ("pyav", "ffmpeg", "ram", "ok"):
            ms = int(round(float(elapsed_ms or 0.0)))
            label = {"ram": "RAM", "ffmpeg": "FFmpeg"}.get(key, "PyAV")
            self._text = f"{label} {ms}ms" if ms > 0 else label
            self._bg = QColor(18, 92, 48, 220)
            self._fg = QColor("#b6f2c8")
        elif key in ("miss", "err", "error"):
            ms = int(round(float(elapsed_ms or 0.0)))
            self._text = f"MISS {ms}ms" if ms > 0 else "MISS"
            self._bg = QColor(120, 28, 28, 220)
            self._fg = QColor("#ffb4b4")
        else:
            self._text = key.upper()
            self._bg = QColor(40, 44, 52, 210)
            self._fg = QColor("#ffffff")

        fm = QFontMetrics(self.font())
        w = fm.horizontalAdvance(self._text) + self._PAD_X * 2
        h = fm.height() + self._PAD_Y * 2
        self.setFixedSize(max(28, w), max(16, h))
        self.move(4, 4)
        self.show()
        self.raise_()
        self.update()

    def paintEvent(self, event):
        if not self._text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._bg)
        painter.drawRoundedRect(self.rect(), 4, 4)
        painter.setPen(self._fg)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._text)


class ThumbnailPreviewWidget(QWidget):
    """A floating tooltip-like widget that shows a video frame and time on hover."""
    # Slightly larger than the classic 160×90 tip for 2K readability (v47 polish).
    _THUMB_W = PREVIEW_WIDTH
    _THUMB_H = PREVIEW_HEIGHT
    _TRIM_ICON_PX = 14

    def __init__(self, parent=None):
        super().__init__(parent)
        # Qt.ToolTip is killed by QToolTip.hideText() and often stacks under the
        # native mpv HWND. Tool (no StaysOnTop) stays above the shell without
        # yanking Steempeg over Explorer when the tip appears.
        self.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        _detach_timeline_tool(self)

        self._in_trim = False
        self._trim_icon_pm = self._load_trim_icon()

        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)

        self.frame = QFrame()
        self.frame_layout = QVBoxLayout(self.frame)
        self.frame_layout.setContentsMargins(3, 3, 3, 3)
        self.frame_layout.setSpacing(3)

        self._thumb_host = QWidget()
        self._thumb_host.setFixedSize(self._THUMB_W, self._THUMB_H)

        self.img_label = QLabel(self._thumb_host)
        self.img_label.setGeometry(0, 0, self._THUMB_W, self._THUMB_H)
        self.img_label.setStyleSheet("background-color: #000000; border-radius: 3px;")
        self.img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._loading_overlay = PreviewSpinnerOverlay(self._thumb_host)
        self._loading_overlay.setGeometry(0, 0, self._THUMB_W, self._THUMB_H)

        self._sniper_sensor = SniperSensorBadge(self._thumb_host)
        self._sniper_sensor.raise_()

        self._time_row = QWidget()
        time_row_layout = QHBoxLayout(self._time_row)
        time_row_layout.setContentsMargins(4, 1, 4, 1)
        time_row_layout.setSpacing(4)

        self._scissors = QLabel()
        self._scissors.setFixedSize(self._TRIM_ICON_PX, self._TRIM_ICON_PX)
        self._scissors.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scissors.setStyleSheet("background: transparent; border: none;")
        if self._trim_icon_pm is not None and not self._trim_icon_pm.isNull():
            self._scissors.setPixmap(self._trim_icon_pm)
        self._scissors.hide()

        self.time_label = QLabel("00:00")
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time_label.setStyleSheet("background: transparent; border: none;")

        time_row_layout.addStretch(1)
        time_row_layout.addWidget(self._scissors, 0, Qt.AlignmentFlag.AlignVCenter)
        time_row_layout.addWidget(self.time_label, 0, Qt.AlignmentFlag.AlignVCenter)
        time_row_layout.addStretch(1)

        self.frame_layout.addWidget(self._thumb_host)
        self.frame_layout.addWidget(self._time_row)
        self.layout.addWidget(self.frame)
        self.apply_theme()
        self.adjustSize()
        self.hide()

    @classmethod
    def _load_trim_icon(cls) -> QPixmap | None:
        try:
            from steempeg.ui.icon_assets import tinted_pixmap

            # Match trim-zone timestamp (#ffcc00 in timeline_hover_preview_time_stylesheet).
            pm = tinted_pixmap("trim_icon.png", "#ffcc00", cls._TRIM_ICON_PX)
            return pm if not pm.isNull() else None
        except Exception:
            return None

    def apply_theme(self) -> None:
        """Re-tint frame + timestamp after Default ↔ TrueDark switch."""
        try:
            from steempeg.ui import ui_theme as ut

            self.frame.setStyleSheet(ut.timeline_hover_preview_frame_stylesheet())
            self._time_row.setStyleSheet(ut.timeline_hover_preview_time_row_stylesheet())
            self.time_label.setStyleSheet(
                ut.timeline_hover_preview_time_stylesheet(in_trim=self._in_trim)
            )
        except Exception:
            pass

    def hideEvent(self, event):
        self._loading_overlay.stop()
        self._sniper_sensor.set_state("idle")
        super().hideEvent(event)

    def clear_for_new_media(self):
        self._loading_overlay.stop()
        self.img_label.clear()
        self.img_label.setPixmap(QPixmap())

    def update_time_display(self, time_str, is_in_trim):
        self._in_trim = bool(is_in_trim)
        self.time_label.setText(time_str)
        try:
            from steempeg.ui import ui_theme as ut

            self.time_label.setStyleSheet(
                ut.timeline_hover_preview_time_stylesheet(in_trim=self._in_trim)
            )
        except Exception:
            pass
        if self._in_trim and self._trim_icon_pm is not None and not self._trim_icon_pm.isNull():
            self._scissors.show()
        else:
            self._scissors.hide()

    def _apply_pixmap(self, pixmap):
        if pixmap is not None and not pixmap.isNull():
            self.img_label.setPixmap(
                pixmap.scaled(
                    self._THUMB_W, self._THUMB_H,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        self._loading_overlay.stop()

    def start_loading(self):
        pm = self.img_label.pixmap()
        if pm is not None and not pm.isNull():
            # Keep the previous frame visible until the new one replaces it.
            self._loading_overlay.stop()
            self._sniper_sensor.raise_()
            return
        self.img_label.clear()
        self.img_label.setPixmap(QPixmap())
        self._loading_overlay.start()
        self._sniper_sensor.raise_()

    def set_preview_pixmap(self, pixmap):
        if pixmap is not None and not pixmap.isNull():
            self._apply_pixmap(pixmap)

    def update_image_from_ram(self, pixmap):
        """Instantly applies a generated QPixmap from the Sniper's RAM cache."""
        self.set_preview_pixmap(pixmap)

    def set_sniper_sensor(self, state: str, elapsed_ms: float = 0.0) -> None:
        """Corner sensor: disk batch vs live PyAV sniper decode (Dev Tools opt-in)."""
        from steempeg.ui.player.controls.timeline import sniper_sensor_enabled

        if not sniper_sensor_enabled():
            self._sniper_sensor.set_state("idle")
            if (state or "").strip().lower() in ("ok", "pyav", "ffmpeg", "ram", "miss", "err", "error", "disk"):
                self._loading_overlay.stop()
            return
        self._sniper_sensor.set_state(state, elapsed_ms)
        if (state or "").strip().lower() in ("ok", "pyav", "ffmpeg", "ram", "miss", "err", "error", "disk"):
            self._loading_overlay.stop()
        self._sniper_sensor.raise_()
