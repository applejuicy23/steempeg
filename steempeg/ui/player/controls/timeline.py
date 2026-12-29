"""The seekable timeline: zoomable canvas, scroll wrapper and hover preview.

TimelineCanvas is the inner widget that draws the playhead, trim handles, chapter
and event markers and reacts to clicks and drags, emitting seek/trim/marker signals.
CustomTimelineWidget wraps it in a horizontally scrolling, zoomable QScrollArea.
ThumbnailPreviewWidget is the floating thumbnail shown while hovering the timeline,
fed by PreviewSniperWorker.
"""
import json
import math
import os
import re
import sys
import time

import PySide6.QtWidgets as qtw
from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QImage,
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
    QMenu,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from steempeg.ui.pro_appearance import accent_qcolor
from steempeg.ui.app_events import install_app_filter, remove_app_filter

from steempeg.infra.paths import get_resource_path
from steempeg.ui import design_tokens as tok
from steempeg.ui.edit_marker_dialog import EditSteamMarkerDialog
from steempeg.ui.interface_scale import InterfaceScale
from steempeg.ui.marker_icons import TIMELINE_MARKER_LOGICAL
from steempeg.core.preview_decoder import WIDTH as PREVIEW_WIDTH, HEIGHT as PREVIEW_HEIGHT
from steempeg.ui.player.thumbnails import PreviewSniperWorker, preview_bucket_sec
from steempeg.ui.player.trim_controller import TrimStateController
from steempeg.core.steam_screenshots import timeline_json_start_utc
from steempeg.services.steam_markers import MarkerIconStore, app_id_from_clip_paths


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


# Dev Tools opt-in: hover tip PyAV/DISK badge. Stock default = off.
_sniper_sensor_on: bool | None = None


def sniper_sensor_enabled() -> bool:
    """True when Developer Tools → Show PyAV preview sensor is on."""
    global _sniper_sensor_on
    if _sniper_sensor_on is not None:
        return bool(_sniper_sensor_on)
    return False


def set_sniper_sensor_enabled(enabled: bool) -> None:
    global _sniper_sensor_on
    _sniper_sensor_on = bool(enabled)


def sync_sniper_sensor_pref_from_host(host) -> bool:
    """Load ``dev_sniper_sensor`` from settings.json (default off)."""
    global _sniper_sensor_on
    enabled = False
    try:
        from steempeg.ui.settings_prefs import load_dev_sniper_sensor

        settings = {}
        if host is not None and hasattr(host, "load_user_settings"):
            settings = host.load_user_settings() or {}
        enabled = bool(load_dev_sniper_sensor(settings))
    except Exception:
        enabled = False
    _sniper_sensor_on = enabled
    return enabled
from steempeg.ui.timeline_strip_size import (
    TimelineStripMetrics,
    metrics_for_current,
)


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


class TimelineCanvas(QWidget):
    """The timeline canvas, including the expanded content when zoomed."""

    _session_repeat_ranges = {}
    repeat_changed = Signal()

    # Class defaults = Large (pre-pref baseline). Instance attrs follow Settings S/M/L.
    _RULER_GAP = 4
    _MAJOR_TICK_H = 11
    _MINOR_TICK_H = 5
    _TICK_PEN_W = 1.0
    _RULER_FONT_PT = 9
    _BOTTOM_PAD = 8
    # Seek strip height: Steam Game Recording bar ≈13px at 2560×1440 (= Large).
    # S/M/L keep this height — only digits / ticks scale.
    _TRACK_H = 13.0
    _TRACK_PAD = 12.0
    # Leave room above the strip for timeline pins (20px logical).
    _TRACK_Y = float(TIMELINE_MARKER_LOGICAL + 10)
    _CANVAS_H = int(_TRACK_Y + _TRACK_H + _RULER_GAP + _MAJOR_TICK_H + _BOTTOM_PAD)

    pause_requested = Signal()        
    seek_requested = Signal(int)      
    playhead_time_changed = Signal(int)
    resume_requested = Signal()
    trim_changed = Signal(int, int)
    trim_state_changed = Signal(object)
    
    screenshot_requested = Signal(float) 
    screenshot_preview_requested = Signal(object)
    add_marker_requested = Signal(float)
    open_steam_screenshot_requested = Signal(object)
    open_steam_screenshot_folder_requested = Signal(object)
    open_marker_settings_requested = Signal(object)
    duplicate_marker_requested = Signal(object)
    # Host chrome (Marker settings gear) follows empty vs non-empty pin list.
    marker_chrome_changed = Signal()
    interaction_finished = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.interface_scale = InterfaceScale()
        self.duration_ms = 0
        self.setMouseTracking(True)

        # Parent for QObject lifetime; on Windows Win32 owner is detached so
        # repeated hover ``show()`` cannot bury Explorer / browser tabs.
        self.preview_widget = ThumbnailPreviewWidget(
            None if sys.platform == "win32" else self
        )
        if sys.platform == "win32":
            _detach_timeline_tool(self.preview_widget)

        self.visual_ms = 0.0  
        self.target_ms = 0.0  
        self.vlc_last_update_time = time.perf_counter()
        
        self.is_playing = False
        self._eof_gliding = False
        # Current mpv playback rate. The 60fps interpolation advances the playhead by
        # wall-clock time, so it must be scaled by this or it races ahead at 1x and gets
        # yanked back (visible jitter when zoomed in, especially at 0.1x).
        self.playback_speed = 1.0
        self.user_seek_lock_time = 0
        self._seek_hold_active = False
        self._seek_hold_user_initiated = False
        self._seek_hold_until = 0.0
        self._seek_hold_target_ms = 0.0
        self._seek_hold_last_vlc_ms: float | None = None
        
        self.trim_controller = TrimStateController(self)
        self.multi_trim_enabled = True
        self._legacy_trim_active = False
        self._legacy_trim_start_ms = 0.0
        self._legacy_trim_end_ms = 0.0
        self._legacy_trim_start_pending = False
        self._legacy_trim_end_pending = False
        self._drag_trim_segment_id: str | None = None
        self._hovered_trim_handle: tuple[str, str] | None = None
        self._drag_trim_last_bounds: tuple[float, float] | None = None
        self._mpv_multi_repeat_active = False
        self.trim_controller.legacy_trim_changed.connect(self.trim_changed.emit)
        self.trim_controller.state_changed.connect(self.trim_state_changed.emit)
        self.trim_controller.state_changed.connect(self._on_trim_state_changed_canvas)

        self.repeat_enabled = False
        self.repeat_segment_id: str | None = None
        self._repeat_clip = None
        self._repeat_player = None
        self._mpv_repeat_bounds = None
        self._repeat_last_ms = None
        
        self.drag_state = 'none'
        # LMB on a custom pin: arm → click (jump) or drag past threshold.
        self._marker_press = None  # {marker, x, y, jump_ok, on_strip}
        self._MARKER_DRAG_THRESHOLD_PX = 6.0
        self.last_frame_time = time.perf_counter()
        self._last_drag_seek_at = 0.0
        self._last_emitted_seek_ms: float | None = None
        self._drag_seek_timer = QTimer(self)
        self._drag_seek_timer.setSingleShot(True)
        self._drag_seek_timer.timeout.connect(self._flush_drag_seek)

        # Match timer cadence to the primary display (up to 144 Hz) to prevent VSync beat.
        tick_ms = 16
        try:
            screen = QGuiApplication.primaryScreen()
            hz = float(screen.refreshRate()) if screen is not None else 60.0
            if hz > 0:
                tick_ms = max(7, int(1000.0 / max(60.0, min(hz, 144.0))))
        except Exception:
            tick_ms = 16
        self.fps_timer = QTimer(self)
        self.fps_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.fps_timer.timeout.connect(self.process_60fps_frame)
        self.fps_timer.start(tick_ms)
        
        # Colors
        self.track_color = QColor(255, 255, 255, 40)
        self.fill_color = QColor("#b29ae7")
        self.handle_color = QColor(255, 255, 255)
        self.trim_body_color = QColor(255, 204, 0, 80) 
        self.trim_handle_color = QColor(255, 204, 0) 

        self.has_custom_scroller = False
        self.master_scroller_w = 4.0
        self.master_head_h = 0.0
        self._scroller_src_h = None
        self._scroller_src_b = None
        self._scroller_src_p = None
        h = QImage(get_resource_path("scrollerhead2.png"))
        b = QImage(get_resource_path("scrollerbody.png"))
        p = QImage(get_resource_path("scrolleback.png"))
        if not (h.isNull() or b.isNull() or p.isNull()):
            self._scroller_src_h = h
            self._scroller_src_b = b
            self._scroller_src_p = p

        self.hover_x = -1.0
        self.is_hovering = False

        self.current_video_path = ""
        # Linux mpv bridge plays remuxed .mkv but sniper decodes DASH chunks from .mpd.
        self.sniper_source_path = ""
        self.current_preview_pixmap = None
        self._thumb_dir_media_path = ""
        self.sniper = PreviewSniperWorker()
        self.sniper.preview_ready.connect(self.on_preview_ready)
        self.sniper.preview_status.connect(self.on_preview_status)

        # Debounce leave: brief edge flicker shouldn't restart background warm.
        self._sniper_leave_timer = QTimer(self)
        self._sniper_leave_timer.setSingleShot(True)
        self._sniper_leave_timer.timeout.connect(self._start_sniper_background_warm)
        self.pending_sec = -1
        self._hover_preview_bucket = -1

        # LABELS AND ICONS CS2
        self.markers = []
        # Express paints every pin. A screenshot opens a preview; right-click
        # does not open Marker Settings.
        self.light_screenshot_marks = False
        self.mode_segments = []
        self.clip_ranges = []
        self.hovered_marker = None
        # 0…1 — faded in when a clip’s pins are revealed on open.
        self._marker_pin_opacity = 1.0
        self._marker_pin_anim = None
        self._marker_band_anim = None
        # True while a timeline QMenu is up — Leave from popup grab must not
        # clear marker selection (fullscreen auto-hide / re-RMB would break).
        self._context_menu_open = False
        self.cached_pixmaps = {}
        self.current_app_id = None
        self.marker_store = MarkerIconStore()
        
        # NEW FLOATING TOOLTIP (Will reside beneath the scrollbar)
        from steempeg.ui import ui_theme as ut

        self.text_tooltip = _TimelineMarkerTip(self)
        # No WindowStaysOnTopHint — owned TOPMOST Tools yank the Steempeg shell
        # over Explorer / browser when the tip shows. Tool alone still stacks
        # above the shell (incl. native mpv) without promoting other apps under us.
        self.text_tooltip.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.text_tooltip.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        # Flags recreate the HWND; re-apply translucent so QSS cannot leak squares.
        self.text_tooltip.setAttribute(Qt.WA_TranslucentBackground, True)
        self.text_tooltip.setAttribute(Qt.WA_NoSystemBackground, True)
        self.text_tooltip.setAttribute(Qt.WA_ShowWithoutActivating)
        self.text_tooltip.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.text_tooltip.setStyleSheet(ut.floating_tooltip_chip_stylesheet())
        _detach_timeline_tool(self.text_tooltip)
        self.text_tooltip.hide()

        # Strip + ruler from Settings S/M/L (Large = class defaults above; track stays).
        self.apply_strip_metrics(metrics_for_current())
        self._install_hover_deactivate_guard()
        
        # We use your get_resource_path function so that the icons are always found!
        self.icon_paths = {
            'kill': get_resource_path("kill.png"),
            'knife': get_resource_path("knife.png"),
            'tazer': get_resource_path("tazer.png"),
            'grenade': get_resource_path("grenade.png"),
            'firemolotov': get_resource_path("firemolotov.png"),
            'flashbang': get_resource_path("flashbang.png"),
            'smoke': get_resource_path("smoke.png"),
            'bomb': get_resource_path("bomb.png"),
            'explosion': get_resource_path("explosion.png"),
            'defuse': get_resource_path("defuse.png"),
            'death': get_resource_path("death.png"),
            'screenshot': get_resource_path("screenshot.png"),
            'restrict': get_resource_path("restrict.png"),
            'point': get_resource_path("point.png"),
            'usermarker': get_resource_path("pointuser.png")
        }
            
        
        self.digit_paths = {
            '0': get_resource_path("zero.png"),
            '1': get_resource_path("one.png"),
            '2': get_resource_path("two.png"),
            '3': get_resource_path("three.png"),
            '4': get_resource_path("four.png"),
            '5': get_resource_path("five.png"),
            '6': get_resource_path("six.png"),
            '7': get_resource_path("seven.png"),
            '8': get_resource_path("eight.png"),
            '9': get_resource_path("nine.png")
        }

    def apply_strip_metrics(self, metrics: TimelineStripMetrics) -> None:
        """Apply S/M/L ruler metrics (track height stays at Large)."""
        self._TRACK_H = float(metrics.track_h)
        self._MAJOR_TICK_H = int(metrics.major_tick_h)
        self._MINOR_TICK_H = int(metrics.minor_tick_h)
        self._TICK_PEN_W = float(metrics.tick_pen_w)
        self._RULER_FONT_PT = int(metrics.ruler_font_pt)
        self._RULER_GAP = int(metrics.ruler_gap)
        self._BOTTOM_PAD = int(metrics.bottom_pad)
        # Provisional Y so scroller rebuild has a track height; finalize after head size.
        self._TRACK_Y = self._marker_track_y()
        self._ruler_font = QFont()
        try:
            from steempeg.ui.design_tokens import FONT_FAMILIES

            self._ruler_font.setFamilies(list(FONT_FAMILIES))
        except Exception:
            self._ruler_font.setFamilies(
                [
                    "Segoe UI",
                    "Liberation Sans",
                    "Noto Sans",
                    "Twemoji",
                    "Noto Emoji",
                    "DejaVu Sans",
                    "Arial",
                ]
            )
        self._ruler_font.setPointSize(max(6, int(self._RULER_FONT_PT)))
        self._ruler_font.setWeight(QFont.Weight.DemiBold)
        self._rebuild_playhead_scroller()
        self._TRACK_Y = self._marker_track_y()
        self._CANVAS_H = int(
            self._TRACK_Y
            + self._TRACK_H
            + self._RULER_GAP
            + self._MAJOR_TICK_H
            + self._BOTTOM_PAD
        )
        self.setMinimumHeight(self.scaled_height)
        self.update()

    @property
    def scaled_height(self) -> int:
        return self.interface_scale.pixels(self._CANVAS_H)

    def set_interface_scale(self, scale: InterfaceScale) -> None:
        self.interface_scale = scale
        self.setMinimumHeight(self.scaled_height)
        self.resize(self.width(), self.scaled_height)
        self.dismiss_hover_tools()

    def apply_tooltip_theme(self) -> None:
        """Re-tint floating scrub tip + hover preview after Default ↔ TrueDark switch."""
        try:
            from steempeg.ui import ui_theme as ut

            tip = getattr(self, "text_tooltip", None)
            if tip is not None:
                tip.setStyleSheet(ut.floating_tooltip_chip_stylesheet())
                tip.apply_theme()
                tip.update()
            pw = getattr(self, "preview_widget", None)
            if pw is not None and hasattr(pw, "apply_theme"):
                pw.apply_theme()
        except RuntimeError:
            pass

    def _markers_on_strip(self) -> bool:
        """True when Settings → Visual → Markers on the strip is enabled."""
        try:
            from steempeg.ui.settings_prefs import current_markers_on_strip

            return bool(current_markers_on_strip())
        except Exception:
            return False

    def _compact_marker_track_y(self) -> float:
        """Groove Y when pins sit on the track (Settings → Markers on the strip)."""
        # Leave room for the playhead head; icons sit centered on the groove.
        head = float(getattr(self, "master_head_h", 0.0) or 0.0)
        overflow = max(
            0.0, (float(TIMELINE_MARKER_LOGICAL) - float(self._TRACK_H)) / 2.0
        )
        return max(8.0, head, overflow + 2.0)

    def _marker_band_track_y(self) -> float:
        """Full above-row pad so pins sit above the seek groove."""
        return float(TIMELINE_MARKER_LOGICAL + 10)

    def _idle_marker_track_y(self) -> float:
        """No pins: center the groove so the strip does not look top-squashed.

        Top pad ≈ ruler block below → seek bar sits mid-panel until markers
        expand the band upward.
        """
        below = float(
            int(self._RULER_GAP) + int(self._MAJOR_TICK_H) + int(self._BOTTOM_PAD)
        )
        head = float(getattr(self, "master_head_h", 0.0) or 0.0)
        return max(below, head, 10.0)

    def _marker_track_y(self) -> float:
        """Target Y of the seek groove for the current marker / Settings mode."""
        if self._markers_on_strip():
            return self._compact_marker_track_y()
        if getattr(self, "markers", None):
            return self._marker_band_track_y()
        return self._idle_marker_track_y()

    def _apply_marker_track_y(self, y: float) -> None:
        """Apply groove Y + canvas height; notify the scroll host if height changed."""
        prev_h = self.scaled_height
        self._TRACK_Y = float(y)
        self._CANVAS_H = int(
            self._TRACK_Y
            + self._TRACK_H
            + self._RULER_GAP
            + self._MAJOR_TICK_H
            + self._BOTTOM_PAD
        )
        height = self.scaled_height
        self.setMinimumHeight(height)
        if height != prev_h:
            w = self.parentWidget()
            while w is not None:
                if hasattr(w, "_recompute_container_height"):
                    self.resize(max(1, self.width()), height)
                    w._recompute_container_height()
                    break
                w = w.parentWidget()
        self.update()

    def _stop_marker_band_anim(self) -> None:
        anim = getattr(self, "_marker_band_anim", None)
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
            self._marker_band_anim = None

    def _stop_marker_pin_anim(self) -> None:
        anim = getattr(self, "_marker_pin_anim", None)
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
            self._marker_pin_anim = None

    def _set_marker_pin_opacity(self, value: float) -> None:
        self._marker_pin_opacity = max(0.0, min(1.0, float(value)))
        self.update()

    def _animate_marker_pin_opacity(self, start: float, end: float) -> None:
        self._stop_marker_pin_anim()
        self._set_marker_pin_opacity(start)
        if abs(float(end) - float(start)) < 0.02:
            self._set_marker_pin_opacity(end)
            return
        anim = QVariantAnimation(self)
        anim.setDuration(220)
        anim.setStartValue(float(start))
        anim.setEndValue(float(end))
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v: self._set_marker_pin_opacity(float(v)))
        anim.finished.connect(lambda: self._set_marker_pin_opacity(end))
        self._marker_pin_anim = anim
        anim.start()

    def _refresh_marker_band_layout(self, *, animate: bool = True) -> None:
        """Collapse/expand the above-strip pad when the clip gains or loses pins."""
        target = self._marker_track_y()
        current = float(getattr(self, "_TRACK_Y", target) or target)
        self._stop_marker_band_anim()

        if (not animate) or abs(current - target) < 0.5:
            self._apply_marker_track_y(target)
            return

        anim = QVariantAnimation(self)
        anim.setDuration(220)
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(lambda v: self._apply_marker_track_y(float(v)))
        anim.finished.connect(lambda: self._apply_marker_track_y(target))
        self._marker_band_anim = anim
        anim.start()

    def notify_markers_changed(self, *, animate: bool = True, reveal: bool = False) -> None:
        """Call after markers are loaded, added, cleared, or deleted.

        ``reveal=True`` (clip open / timeline load): expand from the idle band and
        fade pins in (above-row mode only).

        Settings → Visual → **Markers on the strip**: height stays compact always —
        nothing to raise/lower; only pin fade still runs on reveal.
        """
        has = bool(getattr(self, "markers", None))
        on_strip = self._markers_on_strip()

        if on_strip:
            # Groove-only layout: never run idle↔band height animation.
            self._stop_marker_band_anim()
            self._apply_marker_track_y(self._compact_marker_track_y())
            if reveal and has:
                self._stop_marker_pin_anim()
                self._set_marker_pin_opacity(0.0)
                self._animate_marker_pin_opacity(0.0, 1.0)
            else:
                self._stop_marker_pin_anim()
                self._marker_pin_opacity = 1.0
            self.marker_chrome_changed.emit()
            return

        if reveal and has:
            self._stop_marker_band_anim()
            self._stop_marker_pin_anim()
            # Force idle → band so expand always plays on open.
            self._apply_marker_track_y(self._idle_marker_track_y())
            self._set_marker_pin_opacity(0.0)
            self._refresh_marker_band_layout(animate=True)
            self._animate_marker_pin_opacity(0.0, 1.0)
        elif not has:
            # Close clip / empty load / last pin deleted — collapse band smoothly.
            self._stop_marker_pin_anim()
            self._marker_pin_opacity = 1.0
            self._refresh_marker_band_layout(animate=animate)
        else:
            self._refresh_marker_band_layout(animate=animate)
        self.marker_chrome_changed.emit()

    def _rebuild_playhead_scroller(self) -> None:
        """Rebuild the playhead stem so it matches the current track height."""
        h = getattr(self, "_scroller_src_h", None)
        b = getattr(self, "_scroller_src_b", None)
        p = getattr(self, "_scroller_src_p", None)
        if h is None or b is None or p is None:
            self.has_custom_scroller = False
            self.master_scroller_w = 4.0
            self.master_head_h = 0.0
            return

        # Readable playhead on the seek track. Steam-thin (8×6 head / 2px stem)
        # was nearly invisible; keep the pre-thin sizes that read clearly.
        # Even head_w + even body_w keeps the stem pixel-centered.
        head_w = 10
        body_w = 6
        h_s = h.scaledToWidth(head_w, Qt.SmoothTransformation)
        b_s = b.scaledToWidth(body_w, Qt.SmoothTransformation)
        p_s = p.scaledToWidth(body_w, Qt.SmoothTransformation)

        self.master_head_h = float(h_s.height())
        track_h = int(self._TRACK_H)
        total_h = h_s.height() + track_h + p_s.height()
        body_x = (head_w - body_w) // 2

        master = QImage(head_w, total_h, QImage.Format_ARGB32)
        master.fill(Qt.transparent)

        mp = QPainter(master)
        mp.setRenderHint(QPainter.Antialiasing, True)
        mp.setRenderHint(QPainter.SmoothPixmapTransform, True)

        body_rect = QRect(body_x, h_s.height() - 1, body_w, track_h + 2)
        brush = QBrush(b_s)
        mp.setBrushOrigin(body_rect.topLeft())
        mp.fillRect(body_rect, brush)

        mp.drawImage(0, 0, h_s)
        mp.drawImage(body_x, h_s.height() + track_h, p_s)
        mp.end()

        self.master_scroller_img = master
        self._repeat_scroller_img = master.copy()
        tint = QPainter(self._repeat_scroller_img)
        tint.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
        gold = QColor(self.trim_handle_color)
        gold.setAlpha(128)
        tint.fillRect(master.rect(), gold)
        tint.end()
        self.master_scroller_w = float(head_w)
        self.has_custom_scroller = True

    def load_steempeg_markers_only(self, *, clip_path=None, cache_dir=None, json_path=None):
        """Bind a clip folder and load Steempeg-owned markers when Steam JSON is missing.

        Cured / salvage previews often have no ``timeline_*.json`` — without this,
        markers were cleared and new ones saved under an unstable identity.
        """
        from steempeg.core.clip_markers_cache import merge_cached_user_markers

        self.current_json_path = json_path
        self.current_offset_ms = 0
        self.current_clip_path = clip_path
        self.current_json_start_utc = None
        self.current_app_id = app_id_from_clip_paths(json_path, clip_path)
        if cache_dir is not None:
            self._markers_cache_dir = cache_dir
        self.markers.clear()
        self.mode_segments = []
        self.clip_ranges = []
        try:
            self.markers = merge_cached_user_markers(
                [],
                getattr(self, "_markers_cache_dir", None),
                clip_path=clip_path,
                json_path=json_path,
            )
        except Exception as exc:
            print(f"Clip markers cache load: {exc}")
        self.notify_markers_changed(reveal=True)

    def apply_preparsed_timeline(
        self,
        *,
        json_path=None,
        offset_ms: int = 0,
        clip_path=None,
        cache_dir=None,
        markers=None,
        mode_segments=None,
        clip_ranges=None,
        remembered_ids=None,
        json_start_utc=None,
        app_id=None,
        reveal: bool = True,
    ) -> None:
        """Paint markers already parsed off-thread — no second json.load on the UI."""
        self.current_json_path = json_path
        self.current_offset_ms = int(offset_ms or 0)
        self.current_clip_path = clip_path
        self.current_json_start_utc = json_start_utc
        self.current_app_id = app_id or app_id_from_clip_paths(json_path, clip_path)
        if cache_dir is not None:
            self._markers_cache_dir = cache_dir

        self.markers = list(markers or [])
        self.mode_segments = list(mode_segments or [])
        self.clip_ranges = list(clip_ranges or [])

        if remembered_ids:
            try:
                from steempeg.services import marker_prefs as mprefs

                prefs = mprefs.load_marker_prefs()
                before_n = len(prefs.get("known_marker_ids") or [])
                mprefs.remember_marker_ids(remembered_ids, data=prefs, save=True)
                if len(prefs.get("known_marker_ids") or []) > before_n:
                    self.invalidate_marker_prefs_cache()
            except Exception:
                pass

        self.notify_markers_changed(reveal=reveal)

    def load_timeline_json(
        self,
        json_path,
        offset_ms=0,
        clip_path=None,
        cache_dir=None,
        *,
        merge_marker_cache: bool = True,
    ):
        """ Reads JSON, adjusts chunk times, and populates the self.markers list. """
        
        self.current_json_path = json_path  
        self.current_offset_ms = offset_ms
        self.current_clip_path = clip_path
        self.current_json_start_utc = timeline_json_start_utc(json_path)
        self.current_app_id = app_id_from_clip_paths(json_path, clip_path)
        if cache_dir is not None:
            self._markers_cache_dir = cache_dir
        elif not hasattr(self, "_markers_cache_dir"):
            self._markers_cache_dir = None
        
        self.markers.clear()
        self.mode_segments = []
        self.clip_ranges = []
        if not json_path or not os.path.exists(json_path):
            # Still restore Steempeg markers for this clip folder.
            try:
                from steempeg.core.clip_markers_cache import merge_cached_user_markers

                self.markers = merge_cached_user_markers(
                    [],
                    getattr(self, "_markers_cache_dir", None),
                    clip_path=clip_path,
                    json_path=json_path,
                )
            except Exception as exc:
                print(f"Clip markers cache load: {exc}")
            self.notify_markers_changed(reveal=True)
            return
        
        try:
            with open(json_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
                
            entries = data.get('entries', [])
            from steempeg.core.clip_markers_cache import is_steempeg_timeline_json

            steempeg_file = is_steempeg_timeline_json(json_path)
            for entry in entries:
               # Subtract the time of the cut pieces!
                raw_time = int(entry.get('time', 0))
                time_ms = raw_time - offset_ms
                
                if time_ms < 0: continue 

                type_ = entry.get('type', '')
                title = entry.get('title', '')
                desc = entry.get('description', '')
                m_id = str(entry.get('id', '')) # TAKE STEAM ID!
                
                if type_ not in ['event', 'screenshot', 'error', 'restrict', 'usermarker']: continue
                
                icon_key, is_round = self.parse_event_to_icon(type_, title, desc)
                if icon_key == 'screenshot' and not title: title = "A screenshot"

                marker = {
                    'id': m_id,  # SAVING THE ID IN MEMORY!
                    'time_ms': time_ms,
                    'raw_time_ms': raw_time,
                    'icon': entry.get('icon', ''),
                    'icon_key': icon_key,
                    'is_round': is_round,
                    'title': title,
                    'desc': desc,
                    'self_kill': self._is_self_kill_event(title, desc),
                }
                if icon_key == 'usermarker' and steempeg_file:
                    marker['steempeg_owned'] = True
                self.markers.append(marker)

            # Steam timeline: merge Steempeg cache. Our steempeg_timeline.json is SoT.
            if merge_marker_cache:
                try:
                    from steempeg.core.clip_markers_cache import merge_cached_user_markers

                    self.markers = merge_cached_user_markers(
                        self.markers,
                        getattr(self, "_markers_cache_dir", None),
                        clip_path=clip_path,
                        json_path=json_path,
                    )
                except Exception as exc:
                    print(f"Clip markers cache merge: {exc}")

            try:
                from steempeg.services import marker_prefs as mprefs

                steam_ids = [
                    str(m.get("icon") or "")
                    for m in self.markers
                    if m.get("icon")
                ]
                legacy_ids = [
                    str(m.get("icon_key") or "")
                    for m in self.markers
                    if m.get("icon_key")
                ]
                prefs = mprefs.load_marker_prefs()
                before_n = len(prefs.get("known_marker_ids") or [])
                mprefs.remember_marker_ids(
                    steam_ids + legacy_ids, data=prefs, save=True
                )
                # Only bust icon caches when prefs actually learned new ids.
                if len(prefs.get("known_marker_ids") or []) > before_n:
                    self.invalidate_marker_prefs_cache()
            except Exception:
                pass

            # --- Gamemode segments: menu/lobby/loading = hatching on the strip ---
            # Offset-aware: entries before the clip start only set the mode the clip OPENS in,
            # instead of collapsing to 0 (which smeared 'loading' across the whole gameplay).
            raw_gm = sorted(
                (int(e.get('time', 0)), int(e.get('mode', 0)))
                for e in entries if e.get('type') == 'gamemode'
            )
            start_mode = 0
            gm = []
            for raw_t, m in raw_gm:
                t = raw_t - offset_ms
                if t <= 0:
                    start_mode = m          # last mode active before the clip begins
                else:
                    gm.append((t, m))
            gm = [(0, start_mode)] + gm     # the clip opens in start_mode
            for i, (t, m) in enumerate(gm):
                end = gm[i + 1][0] if i + 1 < len(gm) else 10**12
                if end > t:
                    self.mode_segments.append((t, end, m))

            # --- Featured clip moments (possible_clip>=3): use each event's own duration ---
            CLIP_LEAD = 2000  # clip starts slightly before the event; tune to match Steam
            feat = []
            for ev in entries:
                if ev.get('type') == 'event' and int(ev.get('possible_clip', 0) or 0) >= 3:
                    t = max(0, int(ev.get('time', 0)) - offset_ms - CLIP_LEAD)
                    dur = int(ev.get('duration', 0) or 0)
                    if dur > 0:
                        feat.append((t, t + dur))
            feat.sort()
            for a, b in feat:
                if self.clip_ranges and a <= self.clip_ranges[-1][1]:
                    self.clip_ranges[-1] = (self.clip_ranges[-1][0], max(self.clip_ranges[-1][1], b))
                else:
                    self.clip_ranges.append((a, b))

            self.notify_markers_changed(reveal=True)
        except Exception as e:
            print(f"Error loading JSON: {e}")
            self.notify_markers_changed(reveal=True)

    @staticmethod
    def _is_self_kill_event(title, desc="") -> bool:
        """True when Steam/CS2 marks a self-kill (nade, molotov, fall, …)."""
        blob = f"{title or ''} {desc or ''}".lower()
        return (
            "killed yourself" in blob
            or "kill yourself" in blob
            or "you killed yourself" in blob
            or ("suicide" in blob and "assist" not in blob)
        )

    def parse_event_to_icon(self, type_, title, desc):
        """ Smart detector: understands who killed whom and with what """
        t_low = title.lower()
        d_low = desc.lower()
        
        if type_ == 'usermarker': return 'usermarker', False 
        if type_ == 'screenshot': return 'screenshot', False
        if type_ in ['error', 'restrict']: return 'restrict', False
        
       # Catching rounds ("Start of round 16")
        round_match = re.search(r"start of round (\d+)", t_low)
        if round_match: 
            return round_match.group(1), True 
            
        if 'bomb planted' in t_low: return 'bomb', False
        if 'bomb exploded' in t_low or 'explosion' in t_low: return 'explosion', False
        if 'bomb defused' in t_low or 'defuse' in t_low: return 'defuse', False 
        # Self-kill (nade / molotov / world) — same death glyph, greyer on draw.
        if 'killed yourself' in t_low or 'kill yourself' in t_low:
            return 'death', False
        if 'killed by' in t_low: return 'death', False
        
        
        # Kills 
        if 'kill' in t_low:
            if 'knife' in d_low: return 'knife', False
            if 'zeus' in d_low or 'taser' in d_low: return 'tazer', False
            if 'he grenade' in d_low or 'grenade' in d_low: return 'grenade', False
            if 'fire' in d_low or 'molotov' in d_low or 'incendiary' in d_low: return 'firemolotov', False
            if 'flashbang' in d_low: return 'flashbang', False
            if 'smoke' in d_low: return 'smoke', False
            return 'kill', False 
            
        return 'point', False 

    def _marker_icon_dpr(self) -> float:
        from steempeg.ui.marker_icons import timeline_marker_dpr

        return timeline_marker_dpr()

    def _legacy_icon_pixmap(self, icon_key, is_round):
        """Bundled PNG markers — square-fit + ≥2× DPR (round digits stay wide)."""
        from steempeg.ui.marker_icons import (
            TIMELINE_MARKER_LOGICAL,
            load_timeline_marker_pixmap,
        )

        dpr = self._marker_icon_dpr()
        cache_key = (str(icon_key), bool(is_round), round(dpr, 3))
        if cache_key in self.cached_pixmaps:
            return self.cached_pixmaps[cache_key]

        if is_round:
            phys_h = max(1, int(round(TIMELINE_MARKER_LOGICAL * dpr)))
            pixmaps = []
            for digit in str(icon_key):
                path = self.digit_paths.get(digit)
                if path and os.path.exists(path):
                    raw = QPixmap(path)
                    raw.setDevicePixelRatio(1.0)
                    pixmaps.append(
                        raw.scaledToHeight(
                            phys_h, Qt.TransformationMode.SmoothTransformation
                        )
                    )

            if not pixmaps:
                return None

            total_width = sum(p.width() for p in pixmaps)
            result = QPixmap(total_width, phys_h)
            result.fill(Qt.GlobalColor.transparent)
            painter = QPainter(result)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            x_offset = 0
            for p in pixmaps:
                painter.drawPixmap(x_offset, 0, p)
                x_offset += p.width()
            painter.end()
            result.setDevicePixelRatio(dpr)
            self.cached_pixmaps[cache_key] = result
            return result

        path = self.icon_paths.get(icon_key, self.icon_paths["point"])
        if path and os.path.exists(path):
            pixmap = load_timeline_marker_pixmap(path)
            if pixmap is not None:
                self.cached_pixmaps[cache_key] = pixmap
                return pixmap
        return None

    def get_icon_pixmap(self, marker):
        """Icon: prefs override → CS2 pack / Steam SVG → legacy PNG assets."""
        from steempeg.services import marker_prefs as mprefs
        from steempeg.ui.marker_icons import (
            TIMELINE_MARKER_LOGICAL,
            load_timeline_marker_pixmap,
            tint_pixmap,
            timeline_marker_dpr,
        )

        prefs = getattr(self, "_marker_prefs_cache", None)
        if prefs is None:
            prefs = mprefs.load_marker_prefs()
            self._marker_prefs_cache = prefs

        steam_icon = str(marker.get("icon") or "")
        icon_key = str(marker.get("icon_key") or "point")
        app_id = self.current_app_id
        tintable = mprefs.is_tintable_marker(marker)
        logical = TIMELINE_MARKER_LOGICAL
        dpr = timeline_marker_dpr()
        self_kill = bool(marker.get("self_kill")) or self._is_self_kill_event(
            marker.get("title"), marker.get("desc")
        )
        tint = mprefs.resolve_tint_color_for_marker(marker, prefs=prefs) if tintable else None
        custom = mprefs.resolve_custom_icon_path_for_marker(marker, prefs=prefs)
        tint_key = (
            tint or "",
            bool(tintable),
            str(custom or ""),
            steam_icon,
            icon_key,
            str(app_id or ""),
            bool(marker.get("is_round", False)),
            bool(self_kill),
            round(dpr, 3),
            logical,
        )
        tint_cache = getattr(self, "_tinted_marker_pixmaps", None)
        if tint_cache is None:
            tint_cache = {}
            self._tinted_marker_pixmaps = tint_cache
        if tint_key in tint_cache:
            return tint_cache[tint_key]

        pix = None
        # 1) Explicit custom icon (per-instance / per-type / class).
        if custom:
            pix = load_timeline_marker_pixmap(custom)

        # 2) CS2 Steempeg pack — Emily's PNGs win over Steam SVG.
        if pix is None:
            use_steempeg = mprefs.prefer_steempeg_pack(app_id, prefs)
            if use_steempeg:
                pix = self._legacy_icon_pixmap(icon_key, marker.get("is_round", False))

        # 3) Steam SVG sprite.
        if pix is None and steam_icon and app_id:
            pix = self.marker_store.get_icon(app_id, steam_icon, logical, dpr=dpr)

        # 4) Legacy / bundled PNGs.
        if pix is None:
            pix = self._legacy_icon_pixmap(icon_key, marker.get("is_round", False))

        if pix is None:
            tint_cache[tint_key] = None
            return None
        # Custom full-color art is never tinted (resolve_tint_color already None).
        if tint and tintable and not custom:
            pix = tint_pixmap(pix, tint, height=logical)
        # Self-kill death skull → grey (Steam stock SVG / bundled death.png).
        elif self_kill and not custom and (
            steam_icon == "cs2_death" or icon_key == "death"
        ):
            pix = tint_pixmap(pix, "#9a9a9a", height=logical)
        tint_cache[tint_key] = pix
        return pix

    def invalidate_marker_prefs_cache(self) -> None:
        self._marker_prefs_cache = None
        self.cached_pixmaps.clear()
        self._tinted_marker_pixmaps = {}
        self.update()
    def _hide_hover_preview(self) -> None:
        self._hover_preview_bucket = -1
        if hasattr(self, "preview_widget"):
            self.preview_widget.hide()

    def _install_hover_deactivate_guard(self) -> None:
        """Clear frozen hover ghost playhead if focus leaves to Start menu / another app."""
        app = QGuiApplication.instance()
        if app is None:
            return
        install_app_filter(app, self, QEvent.Type.WindowDeactivate)

        def _on_state(state) -> None:
            if state != Qt.ApplicationState.ApplicationActive:
                self._clear_hover_on_deactivate()

        app.applicationStateChanged.connect(_on_state)

        def _disconnect() -> None:
            try:
                app.applicationStateChanged.disconnect(_on_state)
            except (RuntimeError, TypeError):
                pass
            try:
                remove_app_filter(app, self)
            except (RuntimeError, TypeError):
                pass

        self.destroyed.connect(_disconnect)

    def _clear_hover_on_deactivate(self) -> None:
        try:
            if getattr(self, "_context_menu_open", False):
                return
            if (
                getattr(self, "is_hovering", False)
                or float(getattr(self, "hover_x", -1.0)) >= 0.0
                or getattr(self, "hovered_marker", None) is not None
            ):
                self.dismiss_hover_tools()
        except RuntimeError:
            pass

    def eventFilter(self, obj, event):  # noqa: N802
        if event is not None and event.type() == QEvent.Type.WindowDeactivate:
            win = self.window()
            if obj is win or obj is self:
                self._clear_hover_on_deactivate()
        return super().eventFilter(obj, event)

    def dismiss_hover_tools(self) -> None:
        """Hide timeline Tool tips (preview + marker chip).

        Call when a modeless dialog takes the cursor — Leave on the strip is
        unreliable once a Tool already stacks above the dialog.
        """
        self._hide_hover_preview()
        tip = getattr(self, "text_tooltip", None)
        if tip is not None:
            tip.hide()
        self.is_hovering = False
        self.hover_x = -1.0
        self.hovered_marker = None
        self.update()

    def _preview_anchor(self) -> QWidget:
        """Scroll host used to pin the hover thumb above the strip."""
        w = self.parentWidget()
        while w is not None:
            if isinstance(w, QScrollArea):
                return w
            w = w.parentWidget()
        return self

    def _place_hover_preview(self, global_x: float) -> None:
        pw = getattr(self, "preview_widget", None)
        if pw is None:
            return
        pw.adjustSize()
        anchor = self._preview_anchor()
        top_left = anchor.mapToGlobal(anchor.rect().topLeft())
        target_x = int(global_x) - (pw.width() // 2)
        target_y = top_left.y() - pw.height() - 5
        min_x = top_left.x()
        max_x = min_x + max(0, anchor.width() - pw.width())
        pw.move(max(min_x, min(target_x, max_x)), target_y)
        # No raise_() — owned Tool raise re-stacks the Steempeg shell over Explorer.
        _show_timeline_tool(pw)

    def on_preview_ready(self, sec, pixmap):
        if self.duration_ms <= 0:
            return
        if getattr(self, "hovered_marker", None):
            return
        if getattr(self, 'sniper', None) and not self._sniper_path_matches():
            return
        if not getattr(self, 'is_hovering', False):
            return
        hover_ms = max(0.0, min(self.x_to_ms(self.hover_x), float(self.duration_ms)))
        # Must match preview_bucket_sec / sniper request (floor) — round() discarded
        # frames on short clips (hover 2.x s → request 0, expect 3 → drop forever).
        current_target_sec = preview_bucket_sec(hover_ms, self.duration_ms)
        if int(sec) != int(current_target_sec):
            return
        # A queued completion from the previous clip can have the same second.
        current = self.sniper.cache.get(sec)
        if current is None or current.cacheKey() != pixmap.cacheKey():
            return
        if hasattr(self, 'preview_widget') and self.preview_widget.isVisible():
            self.preview_widget.update_image_from_ram(pixmap)

    def on_preview_status(self, sec, state, elapsed_ms):
        """Hover tip sensor: show whether sniper PyAV decode is running / ok / miss."""
        if not getattr(self, "is_hovering", False):
            return
        if getattr(self, "hovered_marker", None):
            return
        if getattr(self, "sniper", None) and not self._sniper_path_matches():
            return
        if self.duration_ms <= 0:
            return
        hover_ms = max(0.0, min(self.x_to_ms(self.hover_x), float(self.duration_ms)))
        current_target_sec = preview_bucket_sec(hover_ms, self.duration_ms)
        if int(sec) != int(current_target_sec):
            return
        pw = getattr(self, "preview_widget", None)
        if pw is None or not pw.isVisible():
            return
        pw.set_sniper_sensor(state, elapsed_ms)

    def _norm_media_path(self, path) -> str:
        if not path:
            return ""
        return os.path.normcase(os.path.normpath(str(path))).replace("\\", "/")

    def _sniper_media_path(self) -> str:
        src = getattr(self, "sniper_source_path", "") or ""
        return src or (self.current_video_path or "")

    def _sniper_path_matches(self) -> bool:
        if not hasattr(self, 'sniper') or not self._sniper_media_path():
            return False
        return self._norm_media_path(self.sniper.video_path) == self._norm_media_path(
            self._sniper_media_path()
        )

    def _thumb_dir_is_valid(self):
        thumb_dir = getattr(self, 'thumb_dir', None)
        if not thumb_dir:
            return False
        src = getattr(self, '_thumb_dir_media_path', '')
        return bool(src) and self._norm_media_path(src) == self._norm_media_path(
            self._sniper_media_path()
        )

    def trigger_sniper(self):
        sniper_path = self._sniper_media_path()
        if hasattr(self, 'sniper') and sniper_path and self.pending_sec >= 0:
            cache_dir = getattr(self, "_markers_cache_dir", None)
            if cache_dir:
                self.sniper.cache_dir = cache_dir
            batch = self.thumb_dir if self._thumb_dir_is_valid() else None
            return self.sniper.request_frame(
                sniper_path, self.pending_sec, batch_dir=batch, duration_ms=self.duration_ms,
            )

    def _start_sniper_background_warm(self) -> None:
        if getattr(self, "is_hovering", False):
            return
        if hasattr(self, "sniper") and self.sniper:
            cache_dir = getattr(self, "_markers_cache_dir", None)
            if cache_dir:
                self.sniper.cache_dir = cache_dir
            self.sniper.pause_hover()

    def _cancel_sniper_leave_warm(self) -> None:
        if hasattr(self, "_sniper_leave_timer"):
            self._sniper_leave_timer.stop()
        if hasattr(self, "sniper") and self.sniper:
            self.sniper._cancel_background_warm()

    def _update_x_band(self, x1: float, x2: float, *, pad: float = 20.0) -> None:
        """Schedule a repaint only for the horizontal band spanning *x1*..*x2*."""
        w = self.width()
        h = self.height()
        if w <= 0 or h <= 0:
            return
        scale = max(0.5, float(self.interface_scale.factor))
        pad_px = float(pad) * scale
        lo = max(0, int(math.floor(min(x1, x2) - pad_px)))
        hi = min(w, int(math.ceil(max(x1, x2) + pad_px)))
        if hi <= lo:
            return
        self.update(lo, 0, hi - lo, h)

    def _on_trim_state_changed_canvas(self, snapshot) -> None:
        """Refresh either the dragged segment's dirty band or the full strip."""
        if self.repeat_segment_id is not None:
            if not snapshot.is_trim_mode or self.trim_controller.get_segment(
                self.repeat_segment_id
            ) is None:
                self.set_repeat_enabled(False)
            elif not snapshot.is_multi_trim:
                self.repeat_segment_id = None
                self._remember_repeat_range()
                self.repeat_changed.emit()
        if (
            self.drag_state in ("trim_l", "trim_r")
            and self._drag_trim_segment_id
        ):
            seg = self.trim_controller.model.get_segment(self._drag_trim_segment_id)
            if seg is not None:
                sx = self.ms_to_x(seg.start_ms)
                ex = self.ms_to_x(seg.end_ms)
                prev = self._drag_trim_last_bounds
                self._drag_trim_last_bounds = (sx, ex)
                if prev is not None:
                    self._update_x_band(
                        min(prev[0], sx), max(prev[1], ex), pad=16.0
                    )
                else:
                    self._update_x_band(sx, ex, pad=16.0)
                return
        self.update()

    def _trim_handle_hit(self, x: float, y: float) -> tuple[str, str] | None:
        """Return ``(segment_id, 'trim_l' | 'trim_r')`` under *(x, y)*, or None."""
        if not self.is_trim_mode:
            return None
        scale = self.interface_scale.factor
        y_unscaled = y / scale
        track_y, track_height = self._TRACK_Y, self._TRACK_H
        hit_tolerance = 10.0 * scale
        vertical_pad = 10.0
        if (
            y_unscaled < track_y - vertical_pad
            or y_unscaled > track_y + track_height + vertical_pad
        ):
            return None

        segs = self.trim_controller.segments
        if not segs:
            start_x = self.ms_to_x(self.trim_start_ms)
            end_x = self.ms_to_x(self.trim_end_ms)
            dl = abs(x - start_x)
            dr = abs(x - end_x)
            if dl <= hit_tolerance and (dl <= dr or x <= (start_x + end_x) * 0.5):
                return ("", "trim_l")
            if dr <= hit_tolerance:
                return ("", "trim_r")
            return None

        active_id = self.trim_controller.active_segment_id
        best: tuple[str, str] | None = None
        best_score: tuple[float, int, int] | None = None

        for seg in segs:
            sx = self.ms_to_x(seg.start_ms)
            ex = self.ms_to_x(seg.end_ms)
            mid = (sx + ex) * 0.5
            active_pen = 0 if seg.id == active_id else 1

            dl = abs(x - sx)
            dr = abs(x - ex)
            in_left = dl <= hit_tolerance
            in_right = dr <= hit_tolerance

            if in_left and in_right:
                if x <= mid:
                    cand = ((dl, 0 if x >= sx else 1, active_pen), (seg.id, "trim_l"))
                else:
                    cand = ((dr, 0 if x <= ex else 1, active_pen), (seg.id, "trim_r"))
                if best_score is None or cand[0] < best_score:
                    best_score, best = cand
                continue

            if in_left:
                # Interior side gets priority on touching seams (end_i == start_{i+1}).
                score = (dl, 0 if x >= sx else 1, active_pen)
                if best_score is None or score < best_score:
                    best_score = score
                    best = (seg.id, "trim_l")
            if in_right:
                score = (dr, 0 if x <= ex else 1, active_pen)
                if best_score is None or score < best_score:
                    best_score = score
                    best = (seg.id, "trim_r")
        return best

    def _trim_handle_at(self, x, y):
        """Return 'trim_l', 'trim_r', or None. Vertical grab zone matches paint + hover cursor."""
        hit = self._trim_handle_hit(x, y)
        return hit[1] if hit is not None else None

    def segment_at_x(self, x: float, *, pixel_tolerance: float = 3.0):
        """Return the TrimSegment under widget coordinate *x*, if any."""
        if not self.is_trim_mode or self.duration_ms <= 0:
            return None
        segs = self.trim_controller.segments
        if not segs:
            return None
        ms = self.x_to_ms(x)
        exact = self.trim_controller.model.segment_at(ms)
        if exact is not None:
            return exact

        tol = max(0.0, float(pixel_tolerance) * self.interface_scale.factor)
        if tol <= 0.0:
            return None
        active_id = self.trim_controller.active_segment_id
        best = None
        best_dist = tol + 1.0
        for seg in segs:
            sx = self.ms_to_x(seg.start_ms)
            ex = self.ms_to_x(seg.end_ms)
            if sx - tol <= x <= ex + tol:
                dist = 0.0 if sx <= x <= ex else min(abs(x - sx), abs(x - ex))
                if (
                    best is None
                    or dist < best_dist - 1e-6
                    or (abs(dist - best_dist) <= 1e-6 and seg.id == active_id)
                ):
                    best = seg
                    best_dist = dist
        return best

    def segment_at_pos(self, x: float, y: float):
        """Return the TrimSegment under canvas coordinates *(x, y)*, or None."""
        if not self.is_trim_mode or self.duration_ms <= 0:
            return None
        scale = self.interface_scale.factor
        y_unscaled = y / scale
        track_y, track_height = self._TRACK_Y, self._TRACK_H
        if y_unscaled < track_y - 6.0 or y_unscaled > track_y + track_height + 6.0:
            return None
        return self.segment_at_x(x)

    @property
    def trim_model(self):
        return self.trim_controller.model

    def _clear_legacy_trim_staging(self) -> None:
        self._legacy_trim_active = False
        self._legacy_trim_start_pending = False
        self._legacy_trim_end_pending = False

    @property
    def is_trim_mode(self) -> bool:
        return bool(self.trim_controller.is_trim_mode or self._legacy_trim_active)

    @is_trim_mode.setter
    def is_trim_mode(self, value: bool) -> None:
        if not value:
            self._clear_legacy_trim_staging()
            self._legacy_trim_start_ms = 0.0
            self._legacy_trim_end_ms = 0.0
            self.trim_controller.disable(record_undo=False)
            return
        self._legacy_trim_active = True

    @property
    def trim_start_ms(self) -> float:
        if self._legacy_trim_start_pending:
            return float(self._legacy_trim_start_ms)
        if self.trim_controller.is_trim_mode:
            return float(self.trim_controller.active_start_ms)
        return float(self._legacy_trim_start_ms)

    @trim_start_ms.setter
    def trim_start_ms(self, value: float) -> None:
        val = float(value)
        self._legacy_trim_start_ms = val
        if not self.is_trim_mode:
            return
        active = self.trim_controller.active_segment
        if self._legacy_trim_end_pending:
            end = self._legacy_trim_end_ms
            if end > val:
                self._clear_legacy_trim_staging()
                if active is not None:
                    self.trim_controller.update_segment(
                        active.id,
                        start_ms=val,
                        end_ms=end,
                        clamp=True,
                        record_undo=False,
                    )
                else:
                    self.trim_controller.set_single_range(
                        val, end, record_undo=False, silent_legacy=True
                    )
            else:
                self._legacy_trim_start_pending = True
            return
        if active is not None:
            if val < active.end_ms:
                self._legacy_trim_start_pending = False
                self.trim_controller.update_segment(
                    active.id, start_ms=val, clamp=True, record_undo=False
                )
            else:
                self._legacy_trim_start_pending = True
        elif self._legacy_trim_end_ms > val:
            self._clear_legacy_trim_staging()
            self.trim_controller.set_single_range(
                val, self._legacy_trim_end_ms, record_undo=False, silent_legacy=True
            )
        else:
            self._legacy_trim_start_pending = True

    @property
    def trim_end_ms(self) -> float:
        if self._legacy_trim_end_pending:
            return float(self._legacy_trim_end_ms)
        if self.trim_controller.is_trim_mode:
            return float(self.trim_controller.active_end_ms)
        return float(self._legacy_trim_end_ms)

    @trim_end_ms.setter
    def trim_end_ms(self, value: float) -> None:
        val = float(value)
        self._legacy_trim_end_ms = val
        if not self.is_trim_mode:
            return
        active = self.trim_controller.active_segment
        if self._legacy_trim_start_pending:
            start = self._legacy_trim_start_ms
            if val > start:
                self._clear_legacy_trim_staging()
                if active is not None:
                    self.trim_controller.update_segment(
                        active.id,
                        start_ms=start,
                        end_ms=val,
                        clamp=True,
                        record_undo=False,
                    )
                else:
                    self.trim_controller.set_single_range(
                        start, val, record_undo=False, silent_legacy=True
                    )
            else:
                self._legacy_trim_end_pending = True
            return
        if active is not None:
            if val > active.start_ms:
                self._legacy_trim_end_pending = False
                self.trim_controller.update_segment(
                    active.id, end_ms=val, clamp=True, record_undo=False
                )
            else:
                self._legacy_trim_end_pending = True
        elif val > self._legacy_trim_start_ms:
            self._clear_legacy_trim_staging()
            self.trim_controller.set_single_range(
                self._legacy_trim_start_ms, val, record_undo=False, silent_legacy=True
            )
        else:
            self._legacy_trim_end_pending = True

    def set_duration(self, duration_ms):
        new_dur = max(0, int(duration_ms))
        if new_dur == self.duration_ms and new_dur > 0:
            return
        self.duration_ms = new_dur
        self.trim_controller.set_duration(self.duration_ms)
        # Clip switch clears duration to 0 — also park the stick so a stale
        # visual_ms from the previous clip cannot clamp to "end of bar".
        if self.duration_ms <= 0:
            self._eof_gliding = False
            self._last_emitted_seek_ms = None
            self.visual_ms = 0.0
            self.target_ms = 0.0
            self.vlc_last_update_time = time.perf_counter()
            self._clear_seek_hold()
        self.update()

    @property
    def is_repeat_active(self) -> bool:
        """True when Always Repeat is enabled on an active TM or Multi-Trim selection."""
        if not (self.repeat_enabled and self.is_trim_mode):
            return False
        if self.trim_controller.segments:
            return True
        end = min(self.trim_end_ms, self.duration_ms)
        return end > self.trim_start_ms

    @property
    def repeat_bounds(self):
        if not (self.repeat_enabled and self.is_trim_mode):
            return None
        if self.repeat_segment_id is not None:
            seg = self.trim_controller.get_segment(self.repeat_segment_id)
            if seg is not None:
                end = min(seg.end_ms, self.duration_ms)
                if end > seg.start_ms:
                    return seg.start_ms, end
            return None
        if self.trim_controller.has_multi_step_sequence:
            return None
        if self.trim_controller.segments:
            ordered = self.trim_controller.ordered_segments
            if ordered:
                seg = ordered[0]
                end = min(seg.end_ms, self.duration_ms)
                if end > seg.start_ms:
                    return seg.start_ms, end
        end = min(self.trim_end_ms, self.duration_ms)
        if end > self.trim_start_ms:
            return self.trim_start_ms, end
        return None

    def set_repeat_clip(self, path):
        key = os.path.normcase(os.path.abspath(path)) if path else None
        if key == self._repeat_clip:
            return False
        self._repeat_clip = key
        saved = self._session_repeat_ranges.get(key)
        saved_seg_id: str | None = None
        if saved is not None:
            self._clear_legacy_trim_staging()
            snap_obj = saved
            if isinstance(saved, dict):
                snap_obj = saved.get("snapshot")
                raw_sid = saved.get("repeat_segment_id")
                saved_seg_id = str(raw_sid) if raw_sid else None
            if hasattr(snap_obj, "segments"):
                self.trim_controller.load_snapshot(
                    snap_obj, record_undo=False, clear_history=False, silent_legacy=True
                )
            elif isinstance(snap_obj, (tuple, list)) and len(snap_obj) >= 2:
                self.trim_controller.set_single_range(
                    snap_obj[0], snap_obj[1], record_undo=False, silent_legacy=True
                )
        self.set_repeat_enabled(bool(saved), segment_id=saved_seg_id)
        return bool(saved)

    def set_repeat_enabled(self, enabled, *, segment_id: str | None = None):
        if enabled:
            valid_seg_id: str | None = None
            if segment_id and self.trim_controller.is_multi_trim:
                if self.trim_controller.get_segment(segment_id) is not None:
                    valid_seg_id = str(segment_id)
            self.repeat_enabled = True
            self.repeat_segment_id = valid_seg_id
            if valid_seg_id is not None:
                self._mpv_multi_repeat_active = False
        else:
            self.repeat_enabled = False
            self.repeat_segment_id = None
            self._mpv_multi_repeat_active = False
        self._repeat_last_ms = None
        self._remember_repeat_range()
        self.repeat_changed.emit()
        self.update()

    def _remember_repeat_range(self):
        if self._repeat_clip is None:
            return
        if self.repeat_enabled and self.is_trim_mode:
            if self.trim_controller.is_trim_mode:
                self._session_repeat_ranges[self._repeat_clip] = {
                    "snapshot": self.trim_controller.snapshot,
                    "repeat_segment_id": self.repeat_segment_id,
                }
            else:
                self._session_repeat_ranges[self._repeat_clip] = (
                    self.trim_start_ms,
                    self.trim_end_ms,
                )
        else:
            self._session_repeat_ranges.pop(self._repeat_clip, None)

    def sync_repeat_player(self, player, position):
        """Apply mpv's frame-accurate A–B loop (TM / single-seg) or Multi-Trim repeat state."""
        bounds = self.repeat_bounds
        if bounds is None and self.trim_controller.has_multi_step_sequence:
            player_changed = self._repeat_player is not player
            if player_changed:
                self._repeat_player = player
            if self._mpv_repeat_bounds is not None or player_changed:
                player.ab_loop_a = "no"
                player.ab_loop_b = "no"
                self._mpv_repeat_bounds = None
            want_multi = bool(self.repeat_enabled)
            if want_multi != self._mpv_multi_repeat_active or (want_multi and player_changed):
                self._mpv_multi_repeat_active = want_multi
                self._remember_repeat_range()
                self._repeat_last_ms = None
                ordered = self.trim_controller.ordered_segments
                if want_multi and ordered:
                    pos_ms = None if position is None else float(position) * 1000.0
                    in_seg = pos_ms is not None and any(
                        seg.start_ms <= pos_ms < seg.end_ms for seg in ordered
                    )
                    if not in_seg:
                        first_start = float(ordered[0].start_ms)
                        from steempeg.core.dash.mpd_playback import mpv_dash_demuxer_at_eof

                        if mpv_dash_demuxer_at_eof(player):
                            player.loadfile(player.path, start=max(0.0, first_start / 1000.0))
                        else:
                            player.seek(
                                first_start / 1000.0, reference="absolute", precision="exact"
                            )
                        self.force_jump(first_start, seek=False)
                        return False
            return True

        self._mpv_multi_repeat_active = False
        if self._repeat_player is not player:
            self._repeat_player = player
            self._mpv_repeat_bounds = None
        if bounds != self._mpv_repeat_bounds:
            if bounds:
                start, end = bounds
                player.ab_loop_a = start / 1000.0
                player.ab_loop_b = end / 1000.0
            else:
                player.ab_loop_a = "no"
                player.ab_loop_b = "no"
            self._mpv_repeat_bounds = bounds
            self._remember_repeat_range()
            self._repeat_last_ms = None
            if bounds and (position is None or not start <= position * 1000 < end):
                from steempeg.core.dash.mpd_playback import mpv_dash_demuxer_at_eof

                if mpv_dash_demuxer_at_eof(player):
                    player.loadfile(player.path, start=max(0.0, start / 1000.0))
                else:
                    player.seek(start / 1000.0, reference="absolute", precision="exact")
                self.force_jump(start, seek=False)
                return False
        return True

    def _clamp_playhead(self, ms):
        bounds = self.repeat_bounds
        if bounds:
            start, end = bounds
            return max(start, min(float(ms), end))
        val = max(0.0, min(float(ms), float(self.duration_ms)))
        if self.repeat_enabled and self.is_trim_mode and self.trim_controller.segments:
            ordered = self.trim_controller.ordered_segments
            active_ids = {seg.id for seg in ordered} if ordered else set()
            segs = (
                tuple(seg for seg in self.trim_controller.segments if seg.id in active_ids)
                if active_ids
                else self.trim_controller.segments
            )
            if val <= segs[0].start_ms:
                return float(segs[0].start_ms)
            if val >= segs[-1].end_ms:
                return float(segs[-1].end_ms)
            for i, seg in enumerate(segs):
                if seg.start_ms <= val <= seg.end_ms:
                    return val
                if i + 1 < len(segs) and seg.end_ms < val < segs[i + 1].start_ms:
                    if val >= float(self.visual_ms):
                        return float(segs[i + 1].start_ms)
                    return float(seg.end_ms)
        return val

    def _begin_seek_hold(self, target_ms: float, timeout_s: float = 1.5) -> None:
        """Hold wall-clock extrapolation until mpv finishes seeking and advances frames."""
        now = time.perf_counter()
        self._seek_hold_active = True
        self._seek_hold_user_initiated = True
        self._seek_hold_target_ms = float(target_ms)
        self._seek_hold_until = now + float(timeout_s)
        self._seek_hold_last_vlc_ms = None
        self.vlc_last_update_time = now

    def _clear_seek_hold(self) -> None:
        """Release any pending seek-hold freeze."""
        self._seek_hold_active = False
        self._seek_hold_user_initiated = False
        self._seek_hold_until = 0.0
        self._seek_hold_last_vlc_ms = None

    def notify_player_seeking(self) -> None:
        """Extend seek hold while libmpv reports active seeking."""
        now = time.perf_counter()
        if not (self._seek_hold_active and self._seek_hold_user_initiated):
            self._seek_hold_active = True
            self._seek_hold_user_initiated = False
            self._seek_hold_target_ms = float(self.visual_ms)
        self._seek_hold_until = max(self._seek_hold_until, now + 0.5)
        self._seek_hold_last_vlc_ms = None
        self.vlc_last_update_time = now

    def is_user_holding_playhead(self) -> bool:
        """True while dragging the playhead or waiting for a user seek to land."""
        if self.drag_state == "playhead":
            return True
        if time.time() < float(getattr(self, "user_seek_lock_time", 0.0) or 0.0):
            return True
        return bool(
            getattr(self, "_seek_hold_active", False)
            and getattr(self, "_seek_hold_user_initiated", False)
            and time.perf_counter() < float(getattr(self, "_seek_hold_until", 0.0) or 0.0)
        )

    def set_vlc_time(self, vlc_ms, is_playing, *, at_eof: bool = False):
        was_playing = self.is_playing
        self.is_playing = bool(is_playing)
        if self.drag_state == 'playhead':
            self._eof_gliding = False
            return
        # Scrub / force_jump owns the stick briefly — don't let lagging PTS fight it.
        if time.time() < getattr(self, "user_seek_lock_time", 0):
            return
        vlc_ms = float(vlc_ms)
        prev_visual = float(self.visual_ms)
        prev_target = float(self.target_ms)
        if self.repeat_bounds:
            self._eof_gliding = False
            last_ms = self._repeat_last_ms
            self._repeat_last_ms = vlc_ms
            if is_playing and last_ms is not None and vlc_ms < last_ms:
                self.force_jump(vlc_ms, seek=False)
                return
            vlc_ms = self._clamp_playhead(vlc_ms)
        elif not self.is_playing and (
            at_eof or (self.duration_ms > 0 and vlc_ms >= float(self.duration_ms) - 1.0)
        ):
            self._clear_seek_hold()
            end_ms = float(self.duration_ms) if self.duration_ms > 0 else vlc_ms
            speed = max(0.1, float(self.playback_speed))
            remaining = end_ms - prev_visual
            if (was_playing or self._eof_gliding) and 0.01 < remaining <= 500.0 * speed:
                self._eof_gliding = True
                self.target_ms = end_ms
                self.vlc_last_update_time = time.perf_counter()
                return
            self._eof_gliding = False
            changed = (
                was_playing
                or abs(prev_visual - end_ms) > 0.01
                or abs(prev_target - end_ms) > 0.01
            )
            self.target_ms = end_ms
            self.visual_ms = end_ms
            self.vlc_last_update_time = time.perf_counter()
            if changed:
                self.update()
                self._refresh_overview_playhead_marker()
            return

        self._eof_gliding = False
        if self._seek_hold_active:
            if not self.is_playing:
                self._clear_seek_hold()
            elif not self._seek_hold_user_initiated:
                self._clear_seek_hold()
                self.target_ms = vlc_ms
                self.vlc_last_update_time = time.perf_counter()
                self.visual_ms = vlc_ms
                return
            else:
                now = time.perf_counter()
                if (
                    now < self._seek_hold_until
                    and abs(vlc_ms - self._seek_hold_target_ms) > 500.0
                ):
                    return
                if self._seek_hold_last_vlc_ms is None and now < self._seek_hold_until:
                    self._seek_hold_last_vlc_ms = vlc_ms
                    self.target_ms = vlc_ms
                    self.vlc_last_update_time = now
                    return
                if (
                    now < self._seek_hold_until
                    and self._seek_hold_last_vlc_ms is not None
                    and vlc_ms <= self._seek_hold_last_vlc_ms + 0.5
                ):
                    self.vlc_last_update_time = now
                    return
                self._clear_seek_hold()
                self.target_ms = vlc_ms
                self.vlc_last_update_time = now
                if (
                    vlc_ms > float(self.visual_ms)
                    or abs(vlc_ms - float(self.visual_ms)) > 500.0
                ):
                    self.visual_ms = vlc_ms
                return

        if was_playing and not self.is_playing:
            # Pause: freeze where wall-clock extrapolation left the playhead.
            # Clip switch also hits this path with vlc_ms=0 — honor the reset
            # or the stick stays at the previous clip's end.
            if vlc_ms <= 1.0:
                self.target_ms = vlc_ms
                self.visual_ms = vlc_ms
            else:
                self.target_ms = float(self.visual_ms)
            self.vlc_last_update_time = time.perf_counter()
        elif not was_playing and self.is_playing:
            # Resume: anchor reference clock; snap on fresh open/restart or real skips.
            self.target_ms = vlc_ms
            self.vlc_last_update_time = time.perf_counter()
            if (
                (float(self.visual_ms) <= 1.0 and vlc_ms > 0.0)
                or abs(vlc_ms - float(self.visual_ms)) > 250.0
            ):
                self.visual_ms = vlc_ms
        elif self.is_playing and abs(vlc_ms - self.target_ms) > 0.5:
            # New mpv sample while playing: update reference clock; snap only on real skips.
            self.target_ms = vlc_ms
            self.vlc_last_update_time = time.perf_counter()
            if abs(vlc_ms - float(self.visual_ms)) > 500.0:
                self.visual_ms = vlc_ms
        elif not self.is_playing:
            # Paused: ignore small frame-rounding PTS diffs (e.g. 10-60ms on drop) and 1 FPS
            # lagging frames; honor clip-switch resets (0) and real external seeks.
            visual = float(self.visual_ms)
            if vlc_ms <= 1.0:
                self.target_ms = vlc_ms
                self.visual_ms = vlc_ms
                self.vlc_last_update_time = time.perf_counter()
            elif vlc_ms + 80.0 < visual and (visual - vlc_ms) <= 1500.0:
                # Lagging frame PTS under a frozen mid-clip stick — keep stick.
                self.target_ms = visual
            elif abs(vlc_ms - visual) > 150.0:
                self.target_ms = vlc_ms
                self.visual_ms = vlc_ms
                self.vlc_last_update_time = time.perf_counter()
            else:
                self.target_ms = visual

    @staticmethod
    def _marker_jump_offset_ms() -> int:
        try:
            from steempeg.ui.settings_prefs import current_marker_jump_offset_ms

            return max(0, int(current_marker_jump_offset_ms()))
        except Exception:
            return 2000

    @staticmethod
    def _trim_lead_in_ms() -> int:
        try:
            from steempeg.ui.settings_prefs import current_trim_start_offset_ms

            return max(0, int(current_trim_start_offset_ms()))
        except Exception:
            return 0

    @staticmethod
    def _trim_button_lead_in_ms() -> int:
        try:
            from steempeg.ui.settings_prefs import current_trim_button_offset_ms

            return max(0, int(current_trim_button_offset_ms()))
        except Exception:
            return 0

    def _new_trim_menu_label(self, *, can_add: bool) -> str:
        has_trims = bool(self.is_trim_mode and self.trim_controller.segments)
        base = "New trim" if has_trims else "Start new trim"
        return base if can_add else f"{base} (Not enough space)"

    def enable_trim_mode(self):
        if self.duration_ms <= 0:
            return
        self._clear_legacy_trim_staging()
        anchor = max(0.0, float(self.visual_ms) - self._trim_button_lead_in_ms())
        self.trim_controller.enable_default(anchor)
        self.update()

    def disable_trim_mode(
        self,
        *,
        record_undo: bool = True,
        clear_history: bool = False,
    ):
        if self.repeat_enabled:
            self.set_repeat_enabled(False)
        self._clear_legacy_trim_staging()
        self._legacy_trim_start_ms = 0.0
        self._legacy_trim_end_ms = 0.0
        self._drag_trim_segment_id = None
        self._drag_trim_last_bounds = None
        self._hovered_trim_handle = None
        self.trim_controller.disable(record_undo=record_undo)
        if clear_history:
            self.trim_controller.clear_history()
        self.update()

    def process_60fps_frame(self):
        now = time.perf_counter()
        delta_ms = (now - self.last_frame_time) * 1000.0
        self.last_frame_time = now # Update NO MATTER WHAT to avoid any jumps!
        
        if self.drag_state == 'playhead' or self.duration_ms <= 0: return
        if time.time() < getattr(self, 'user_seek_lock_time', 0): return
        if self._seek_hold_active:
            if now < self._seek_hold_until:
                return
            self._clear_seek_hold()
            self.vlc_last_update_time = now

        # Perfect Interpolation During Zoom
        if getattr(self, 'is_zooming', False):
            # Detach from the MPV player (so it doesn't snap us back)
            # But continue to smoothly move the stick under our own power!
            if self.is_playing:
                self.visual_ms += delta_ms * self.playback_speed
                
            self.visual_ms = self._clamp_playhead(self.visual_ms)
            self.update() # Rendering the frame: the canvas stretches, but the stick lives on!
            return

        # --- STANDARD ENGINE LOGIC (When zoom is finished) ---
        if self.is_playing:
            # Phase-lock smoothly toward the extrapolated MPV clock without discrete jumps.
            clock_ms = (
                self.target_ms
                + (now - self.vlc_last_update_time) * 1000.0 * self.playback_speed
            )
            self.visual_ms += delta_ms * self.playback_speed
            err = clock_ms - self.visual_ms
            if abs(err) > 500.0:
                self.visual_ms = clock_ms
            elif err > 0.0:
                self.visual_ms += err * min(1.0, delta_ms * 0.012)
            elif err < -80.0:
                self.visual_ms += err * min(1.0, delta_ms * 0.008)
        else:
            if self._eof_gliding:
                step = min(max(0.0, delta_ms), 25.0) * max(
                    0.1, float(self.playback_speed)
                )
                if self.visual_ms + step >= self.target_ms - 0.01:
                    self.visual_ms = self.target_ms
                    self._eof_gliding = False
                else:
                    self.visual_ms += step
            else:
                drift = self.target_ms - self.visual_ms
                if abs(drift) < 0.01:
                    return
                if abs(drift) < 2.0 or (
                    self.target_ms >= float(self.duration_ms) - 1.0 and abs(drift) < 80.0
                ):
                    self.visual_ms = self.target_ms
                else:
                    self.visual_ms += drift * 0.3

        self.visual_ms = self._clamp_playhead(self.visual_ms)
        self.update()
        self._refresh_overview_playhead_marker()

    def _refresh_overview_playhead_marker(self) -> None:
        """Repaint the zoom scrollbar's playhead caret."""
        bar = getattr(self, "_overview_bar", None)
        if bar is not None and bar.isVisible():
            if hasattr(bar, "refresh_caret"):
                bar.refresh_caret()
            else:
                bar.update()
            return
        host = self.parentWidget()
        while host is not None:
            if isinstance(host, CustomTimelineWidget):
                bar = host.horizontalScrollBar()
                if bar is not None and bar.isVisible():
                    if hasattr(bar, "refresh_caret"):
                        bar.refresh_caret()
                    else:
                        bar.update()
                return
            host = host.parentWidget()

    def _paint_trim_segments(
        self,
        painter: QPainter,
        track_y: float,
        track_height: float,
    ) -> None:
        """Render all non-overlapping TM/TA trim segments with active emphasis."""
        if not self.is_trim_mode:
            return
        segs = self.trim_controller.segments
        if not segs:
            start_x = self._x_for_time(self.trim_start_ms)
            end_x = self._x_for_time(self.trim_end_ms)
            painter.fillRect(
                QRectF(start_x, track_y, max(1.0, end_x - start_x), track_height),
                self.trim_body_color,
            )
            painter.fillRect(
                QRectF(start_x, track_y - 2.0, 4.0, track_height + 4.0),
                self.trim_handle_color,
            )
            painter.fillRect(
                QRectF(end_x - 4.0, track_y - 2.0, 4.0, track_height + 4.0),
                self.trim_handle_color,
            )
            return

        active_id = self.trim_controller.active_segment_id
        is_multi = len(segs) >= 2
        draw_order = [s for s in segs if s.id != active_id] + [
            s for s in segs if s.id == active_id
        ]
        hovered_handle = getattr(self, "_hovered_trim_handle", None)

        snap = self.trim_controller.snapshot
        show_seq_badges = bool(
            is_multi and (snap.has_custom_sequence or snap.is_separate_export)
        )
        per_seg_repeat_id = (
            self.repeat_segment_id
            if (self.repeat_enabled and is_multi and self.repeat_segment_id is not None)
            else None
        )

        for seg in draw_order:
            start_x = self._x_for_time(seg.start_ms)
            end_x = self._x_for_time(seg.end_ms)
            seg_w = max(2.0, end_x - start_x)
            base = QColor(seg.color)
            if not base.isValid():
                base = QColor(self.trim_handle_color)
            is_active = seg.id == active_id
            is_repeating_this = per_seg_repeat_id == seg.id

            if not is_multi:
                body_alpha = 80
            elif per_seg_repeat_id is not None:
                body_alpha = 128 if is_repeating_this else 38
            elif is_active:
                body_alpha = 115
            else:
                body_alpha = 65
            body_color = QColor(base.red(), base.green(), base.blue(), body_alpha)
            painter.fillRect(QRectF(start_x, track_y, seg_w, track_height), body_color)

            if is_multi:
                if is_repeating_this:
                    edge_color = QColor("#ffe680")
                    edge_h = 2.0
                else:
                    edge_alpha = (
                        90
                        if per_seg_repeat_id is not None
                        else (255 if is_active else 145)
                    )
                    edge_h = 1.5 if is_active else 1.0
                    edge_color = QColor(base.red(), base.green(), base.blue(), edge_alpha)
                painter.fillRect(QRectF(start_x, track_y, seg_w, edge_h), edge_color)
                painter.fillRect(
                    QRectF(start_x, track_y + track_height - edge_h, seg_w, edge_h),
                    edge_color,
                )
                if is_active and not is_repeating_this:
                    painter.fillRect(
                        QRectF(start_x, track_y - 1.0, seg_w, 1.0),
                        QColor(255, 255, 255, 195),
                    )

            handle_w = min(4.0 if (is_active or not is_multi) else 3.0, max(1.5, seg_w * 0.5))
            overhang = 2.0 if (is_active or not is_multi or is_repeating_this) else 1.0
            if is_repeating_this:
                handle_color = QColor("#ffe680")
            else:
                h_alpha = 120 if (per_seg_repeat_id is not None and not is_active) else (
                    255 if is_active else 215
                )
                handle_color = QColor(base.red(), base.green(), base.blue(), h_alpha)
            l_rect = QRectF(start_x, track_y - overhang, handle_w, track_height + overhang * 2.0)
            r_rect = QRectF(
                end_x - handle_w,
                track_y - overhang,
                handle_w,
                track_height + overhang * 2.0,
            )
            painter.fillRect(l_rect, handle_color)
            painter.fillRect(r_rect, handle_color)

            if show_seq_badges:
                positions = snap.sequence_positions_for(seg.id)
                if positions:
                    if len(positions) <= 3:
                        badge_text = f"({','.join(str(p) for p in positions)})"
                    else:
                        badge_text = f"({positions[0]}..×{len(positions)})"
                    badge_font = painter.font()
                    badge_font.setPixelSize(9)
                    badge_font.setBold(True)
                    painter.save()
                    painter.setFont(badge_font)
                    bfm = QFontMetrics(badge_font)
                    bw = float(bfm.horizontalAdvance(badge_text)) + 6.0
                    bh = min(13.0, float(track_height) - 2.0)
                    if seg_w >= bw + 10.0 and bh >= 9.0:
                        bx = start_x + handle_w + 2.0
                        by = track_y + (track_height - bh) / 2.0
                        painter.setPen(Qt.PenStyle.NoPen)
                        painter.setBrush(QColor(15, 15, 20, 210))
                        painter.drawRoundedRect(QRectF(bx, by, bw, bh), 3.0, 3.0)
                        painter.setPen(QColor("#ffffff"))
                        painter.drawText(
                            QRectF(bx, by, bw, bh),
                            Qt.AlignmentFlag.AlignCenter,
                            badge_text,
                        )
                    painter.restore()

            if hovered_handle == (seg.id, "trim_l") or (
                self.drag_state == "trim_l" and self._drag_trim_segment_id == seg.id
            ):
                painter.fillRect(
                    QRectF(start_x, track_y - overhang, 1.0, track_height + overhang * 2.0),
                    QColor(255, 255, 255, 210),
                )
            if hovered_handle == (seg.id, "trim_r") or (
                self.drag_state == "trim_r" and self._drag_trim_segment_id == seg.id
            ):
                painter.fillRect(
                    QRectF(end_x - 1.0, track_y - overhang, 1.0, track_height + overhang * 2.0),
                    QColor(255, 255, 255, 210),
                )

    def paintEvent(self, event):
        
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        
        scale = self.interface_scale.factor
        width = self.width() / scale
        pad = self._TRACK_PAD
        usable_w = width - (pad * 2)

        painter.fillRect(self.rect(), QColor(_timeline_strip_fill()))
        painter.scale(scale, scale)
        
        track_height = self._TRACK_H
        track_y = self._TRACK_Y

        painter.fillRect(QRectF(pad, track_y, usable_w, track_height), self.track_color)

        # Disabled / no-clip state: hatch the whole track so it clearly reads as "locked"
        # (and so stale game-mode segments from a previous clip can't bleed across the bar).
        if not self.isEnabled() or self.duration_ms <= 1:
            track_rect = QRectF(pad, track_y, usable_w, track_height)
            painter.save()
            painter.setClipRect(track_rect)
            painter.setPen(QPen(QColor(255, 255, 255, 70), 2))
            step = 7
            xx = int(pad) - int(track_height)
            while xx < int(pad + usable_w):
                painter.drawLine(xx, int(track_y + track_height), xx + int(track_height), int(track_y))
                xx += step
            painter.restore()
            return

        if self.duration_ms <= 0: return
        
        fill_x_end = self._x_for_time(self.visual_ms)
        painter.fillRect(QRectF(pad, track_y, fill_x_end - pad, track_height), accent_qcolor(self.fill_color))
        
        if self.is_trim_mode:
            self._paint_trim_segments(painter, track_y, track_height)

        # --- Gamemode: Shading non-game segments (menu / lobby / loading) ---
        for seg_start, seg_end, seg_mode in getattr(self, 'mode_segments', []):
            if seg_mode in (0, 1): 
                continue
            sx = self._x_for_time(seg_start)
            ex = self._x_for_time(min(seg_end, self.duration_ms))
            if ex - sx <= 0:
                continue
            seg_rect = QRectF(sx, track_y, ex - sx, track_height)
            painter.fillRect(seg_rect, QColor(0, 0, 0, 55))     # slight dim, keeps the bar visible
            painter.save()
            painter.setClipRect(seg_rect)
            painter.setPen(QPen(QColor(255, 255, 255, 150), 2))
            step = 7
            xx = (int(sx) // step) * step - int(track_height)
            while xx < int(ex):
                painter.drawLine(xx, int(track_y + track_height), xx + int(track_height), int(track_y))
                xx += step
            painter.restore()

        # --- Featured clips: yellow dotted line under the stripe ---
        if getattr(self, 'clip_ranges', None):
            painter.setPen(QPen(QColor(240, 200, 60), 2, Qt.DashLine))
            dash_y = int(track_y + track_height + 1)
            for a, b in self.clip_ranges:
                ax = self._x_for_time(a)
                bx = self._x_for_time(min(b, self.duration_ms))
                if bx - ax > 0:
                    painter.drawLine(int(ax), dash_y, int(bx), dash_y)

        for marker in self._markers_in_duration():
            if marker['is_round']:
                m_x = self._x_for_time(marker['time_ms'])
                # Draw a 2px-wide tick mark over the purple background,
                # but BEFORE the white playhead bar is drawn at the end of the function!
                painter.fillRect(QRectF(m_x - 1.0, track_y, 2.0, track_height), QColor(255, 255, 255, 140))

        pixels_per_sec = usable_w / (self.duration_ms / 1000.0)  # usable_w, not full width
        
        # SMART SCALING — ruler ticks stay visible during trim drag.
        if pixels_per_sec < 0.1: step = 900       # 15-minute step (for very long durations)
        elif pixels_per_sec < 0.25: step = 600    # 10-minute step
        elif pixels_per_sec < 0.5: step = 300     # 5-minute step
        elif pixels_per_sec < 2: step = 60        # 1-minute step
        elif pixels_per_sec < 10: step = 10       # 10-second step
        elif pixels_per_sec < 50: step = 5        # 5-second step
        elif pixels_per_sec < 150: step = 1       # 1-second step
        else: step = 0.5                          # 0.5-second step (maximum zoom)

        rect = event.rect()
        start_sec = max(0, int(self.x_to_ms(rect.left()) / 1000))
        end_sec = min(int(self.duration_ms / 1000), int(self.x_to_ms(rect.right()) / 1000) + 1)
        start_sec -= start_sec % int(max(1, step)) 

        painter.setPen(QPen(QColor(255, 255, 255, 180), float(self._TICK_PEN_W)))
        painter.setFont(self._ruler_font)
        fm = QFontMetrics(self._ruler_font)

        ruler_y = track_y + track_height + self._RULER_GAP

        # Major = labeled. Old `step>=60 → every minute` flooded long clips with
        # overlapping "1:10:00" strings; keep majors on a sparse cadence, then
        # still skip a label if it would collide with the previous one.
        if step >= 1:
            major_every = max(int(round(step * 5)), int(round(step)))
        else:
            major_every = max(step * 5.0, step)

        last_label_right = -10**9
        label_gap = 10

        current_sec = float(start_sec)
        while current_sec <= end_sec + 1e-6:
            x = self._x_for_time(current_sec * 1000.0)
            x_pix = round(x)
            if step >= 1:
                is_major = int(round(current_sec)) % int(major_every) == 0
            else:
                # Half-second (etc.) grid: label on major_every boundaries.
                is_major = abs(round(current_sec / major_every) * major_every - current_sec) < 1e-6

            if is_major:
                tick_bot = int(ruler_y + self._MAJOR_TICK_H)
                painter.drawLine(x_pix, int(ruler_y), x_pix, tick_bot)

                sec_i = int(round(current_sec))
                h = sec_i // 3600
                m = (sec_i % 3600) // 60
                s = sec_i % 60

                if h > 0:
                    time_str = f"{h}:{m:02d}:{s:02d}"
                else:
                    time_str = f"{m}:{s:02d}"

                label_x = x_pix + 3
                text_w = int(fm.horizontalAdvance(time_str))
                if label_x >= last_label_right + label_gap:
                    painter.drawText(label_x, tick_bot, time_str)
                    last_label_right = label_x + text_w
            else:
                painter.drawLine(x_pix, int(ruler_y), x_pix, int(ruler_y + self._MINOR_TICK_H))

            current_sec += step

        # Drawing icons and tooltips

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        conn_pen = QPen(QColor(255, 255, 255, 150), 1)
        conn_pen.setCapStyle(Qt.PenCapStyle.RoundCap)

        def draw_marker(marker, is_hovered):
            m_x = self._x_for_time(marker["time_ms"])
            pix = self.get_icon_pixmap(marker)
            if not pix:
                return

            # Logical size from DPR metadata (≥2× buffer painted crisply on HD).
            dpr = max(float(pix.devicePixelRatio() or 1.0), 1.0)
            base_w = pix.width() / dpr
            base_h = pix.height() / dpr

            on_strip = self._markers_on_strip()
            if on_strip:
                # v20-style: sit icons on the groove (no connector stem).
                base_icon_y = track_y + (track_height - base_h) / 2.0
            else:
                base_icon_y = 2.0
                base_bottom = base_icon_y + base_h
            draw_x = m_x - base_w / 2.0

            if not on_strip and not marker["is_round"]:
                if is_hovered:
                    painter.setPen(
                        QPen(
                            QColor(255, 255, 255, 255),
                            2,
                            Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap,
                        )
                    )
                else:
                    painter.setPen(conn_pen)
                painter.drawLine(QPointF(m_x, base_bottom), QPointF(m_x, track_y))

            _paint_timeline_marker_pixmap(
                painter,
                pix,
                draw_x,
                base_icon_y,
                scale=1.2 if is_hovered else 1.0,
            )

        # 1. BACKGROUND LAYER: Draw ALL standard icons 
        hovered_m = getattr(self, 'hovered_marker', None)
        last_drawn_x = -9999
        from steempeg.ui.marker_icons import TIMELINE_MARKER_LOGICAL

        # Occlusion fade spacing tracks pin size (was hard-coded 16 for 18px pins).
        marker_width = float(TIMELINE_MARKER_LOGICAL)

        # Sort the markers by time to ensure rendering proceeds strictly from left to right!
        sorted_markers = sorted(self._markers_in_duration(), key=lambda m: m['time_ms'])
        pin_a = max(0.0, min(1.0, float(getattr(self, "_marker_pin_opacity", 1.0) or 1.0)))
        
        for marker in sorted_markers:
            if marker != hovered_m:
                m_x = self._x_for_time(marker['time_ms'])
                
                # If the distance to the previous marker is less than one pin, fade it
                if (m_x - last_drawn_x) < marker_width:
                    painter.setOpacity(0.5 * pin_a)
                else:
                    painter.setOpacity(1.0 * pin_a)
                    last_drawn_x = m_x
                    
                draw_marker(marker, False)
                painter.setOpacity(1.0) # Make sure to reset it for the next one!
                
        # 2. TOP LAYER: Draw the hovered icon (Always 100% visible on top!)
        if hovered_m and hovered_m in sorted_markers:
            painter.setOpacity(pin_a)
            draw_marker(hovered_m, True)
            painter.setOpacity(1.0)

        # Hover ghost: semi-transparent playhead needle (not the ancient fade strip).
        if getattr(self, 'is_hovering', False) and not getattr(self, 'is_hovering_trim_handle', False) and self.drag_state == 'none' and not getattr(self, 'hovered_marker', None):
            if getattr(self, 'has_custom_scroller', False):
                ghost_w = float(getattr(self, 'master_scroller_w', self.master_scroller_img.width()))
                ghost_x = max(pad, min(self.hover_x / scale - (ghost_w / 2.0), width - pad - ghost_w))
                ghost_y = track_y - self.master_head_h
                painter.save()
                painter.setRenderHint(QPainter.Antialiasing, True)
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
                painter.setOpacity(0.38)
                painter.drawImage(QPointF(ghost_x, ghost_y), self.master_scroller_img)
                painter.restore()
            else:
                ghost_w = 4.0
                ghost_x = max(pad, min(self.hover_x / scale - (ghost_w / 2.0), width - pad - ghost_w))
                painter.fillRect(QRectF(ghost_x, track_y - 4.0, ghost_w, track_height + 8.0), QColor(255, 255, 255, 80))

        #  ULTRA SCROLLER ASSEMBLY 
        if not getattr(self, 'has_custom_scroller', False):
            # Old white strip (if no images)
            handle_w = 4.0
            # Centering a standard white stick
            handle_x = fill_x_end - (handle_w / 2.0) 
            color = QColor("#ffe680") if self.is_repeat_active else self.handle_color
            painter.fillRect(QRectF(handle_x, track_y - 4.0, handle_w, track_height + 8.0), color)
        else:
            
            handle_w = float(getattr(self, 'master_scroller_w', 10.0))
            
            # Center the scroller image so the needle points at the time.
            handle_x = fill_x_end - (handle_w / 2.0) 
            handle_y = track_y - self.master_head_h
            
            painter.save() 
            painter.setRenderHint(QPainter.Antialiasing, True)
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            
            painter.translate(handle_x, handle_y)
        
            painter.scale(1.001, 1.001) 
            
            image = self._repeat_scroller_img if self.is_repeat_active else self.master_scroller_img
            painter.drawImage(QPointF(0.0, 0.0), image)
            
            painter.restore()

    def _markers_in_duration(self):
        """Keep events from outside this clip off its timeline and hit targets."""
        return (marker for marker in self.markers
                if 0 <= marker["time_ms"] <= self.duration_ms)

    def ms_to_x(self, ms):
        return self._x_for_time(ms) * self.interface_scale.factor

    def _x_for_time(self, ms):
        """Map time to the unscaled coordinates used by the painter."""
        pad = self._TRACK_PAD
        usable_w = self.width() / self.interface_scale.factor - (pad * 2)
        if self.duration_ms <= 0 or usable_w <= 0:
            return pad
        return pad + max(0.0, min(ms / self.duration_ms, 1.0)) * usable_w

    def x_to_ms(self, x):
        pad = self._TRACK_PAD * self.interface_scale.factor
        usable_w = float(self.width()) - (pad * 2)
        if usable_w <= 0: return 0
        relative_x = max(0.0, min(x - pad, usable_w))
        return (relative_x / usable_w) * self.duration_ms

    def mousePressEvent(self, event):
        if self.duration_ms <= 0: return
        x, y = event.position().x(), event.position().y()
        ms = self.x_to_ms(x)

        # Express: a screenshot pin opens that shot, and the marker menu stays away.
        if getattr(self, "light_screenshot_marks", False):
            marker = self._marker_at(x, y)
            if event.button() == Qt.LeftButton and marker is not None and marker.get("icon_key") == "screenshot":
                self.screenshot_preview_requested.emit(marker)
                return
        # CHECK ICON CLICK
        if event.button() == Qt.RightButton:
            # Hit-test at press — do not rely on hover alone. Opening a QMenu
            # (or HUD hide) can Leave-clear hovered_marker while the cursor
            # never moved, which previously blocked re-RMB until leave/re-enter.
            marker = self._marker_at(x, y)
            if marker is None:
                marker = getattr(self, 'hovered_marker', None)
            if marker and not getattr(self, "light_screenshot_marks", False):
                self.hovered_marker = marker
                self.show_marker_context_menu(event.globalPosition().toPoint(), marker)
            else:
                self.show_track_context_menu(event.globalPosition().toPoint(), ms)
            return

        # --- LMB on a marker ---
        # Custom pins: press arms; small move → drag time_ms; release without
        # move → same jump/scrub as before. Stock pins stay click-only.
        if event.button() == Qt.LeftButton:
            marker = self._marker_at(x, y)
            if marker is None:
                marker = getattr(self, "hovered_marker", None)
            if marker is not None:
                on_strip = self._markers_on_strip()
                mods = event.modifiers()
                jump_ok = (not on_strip) or bool(
                    mods
                    & (
                        Qt.KeyboardModifier.ControlModifier
                        | Qt.KeyboardModifier.MetaModifier
                    )
                )
                is_user = marker.get("icon_key") == "usermarker"
                if is_user:
                    self.hovered_marker = marker
                    self._marker_press = {
                        "marker": marker,
                        "x": float(x),
                        "y": float(y),
                        "jump_ok": jump_ok,
                        "on_strip": on_strip,
                        "orig_ms": int(marker.get("time_ms") or 0),
                    }
                    self.drag_state = "marker_arm"
                    if hasattr(self, "text_tooltip"):
                        self.text_tooltip.hide()
                    self._hide_hover_preview()
                    self.update()
                    return
                if jump_ok:
                    jump_time = max(
                        0, int(marker.get("time_ms") or 0) - self._marker_jump_offset_ms()
                    )
                    self.force_jump(jump_time)
                    return

        # Disable the other buttons if we are not on the icon.
        if event.button() != Qt.LeftButton:
            return

        handle_hit = self._trim_handle_hit(x, y)
        if handle_hit is not None:
            seg_id, side = handle_hit
            if seg_id:
                self.trim_controller.set_active_segment(seg_id)
            self._drag_trim_segment_id = seg_id or self.trim_controller.active_segment_id
            drag_seg = self.trim_controller.model.get_segment(self._drag_trim_segment_id)
            self._drag_trim_last_bounds = (
                (self.ms_to_x(drag_seg.start_ms), self.ms_to_x(drag_seg.end_ms))
                if drag_seg is not None
                else None
            )
            self.drag_state = side
            self.trim_controller.begin_edit()
            return

        clicked_seg = self.segment_at_pos(x, y)
        if clicked_seg is not None:
            self.trim_controller.set_active_segment(clicked_seg.id)

        self._clear_seek_hold()
        self.drag_state = 'playhead'
        self.pause_requested.emit()
        self.update_playhead(x)

    def _marker_at(self, x, y):
        """Return the marker under canvas coords (x, y), or None."""
        from steempeg.ui.marker_icons import TIMELINE_MARKER_LOGICAL

        scale = self.interface_scale.factor
        x, y = x / scale, y / scale
        on_strip = self._markers_on_strip()
        track_y = float(self._TRACK_Y)
        track_h = float(self._TRACK_H)
        # Above-row: hit the pin band. Overlay: narrow icon footprint on the groove
        # so scrubbing the rest of the seekbar stays easy.
        if on_strip:
            x_pad = 2.0
        else:
            hit_top = max(28.0, float(TIMELINE_MARKER_LOGICAL) + 10.0)
            hit_bot = 0.0
            x_pad = 8.0

        # Close pins overlap. The first one in the list used to keep the tip,
        # so the neighbour showed that text and then the card clipped it.
        best = None
        best_dx = None
        for marker in self._markers_in_duration():
            m_x = self._x_for_time(marker["time_ms"])
            pix = self.get_icon_pixmap(marker)
            if pix:
                dpr = max(float(pix.devicePixelRatio() or 1.0), 1.0)
                pw = pix.width() / dpr
                ph = pix.height() / dpr
            else:
                pw = float(TIMELINE_MARKER_LOGICAL)
                ph = float(TIMELINE_MARKER_LOGICAL)

            dx = abs(x - m_x)
            if dx > (pw / 2.0) + x_pad:
                continue
            if on_strip:
                icon_cy = track_y + track_h / 2.0
                if abs(y - icon_cy) > max(ph, track_h) / 2.0 + 2.0:
                    continue
            elif not (hit_bot <= y <= hit_top):
                continue
            if best is None or dx < best_dx:
                best = marker
                best_dx = dx
        return best

    def _prepare_immersive_safe_menu(self, menu: QMenu) -> None:
        """Keep timeline QMenus painted above immersive video / floating HUD.

        Fullscreen promotes the footer to a ``Qt.Tool`` + ``WindowStaysOnTopHint``
        HUD. A plain ``QMenu`` popup lacks stays-on-top, so the native mpv surface
        (or the HUD restack) can bury the menu visually while Qt's popup grab still
        delivers clicks — invisible but clickable. Add stays-on-top only; keep
        native ``Qt.Popup`` flags so focus-loss dismiss still works.
        """
        win = self.window()
        if win is None:
            return
        flags = win.windowFlags()
        if not (
            flags & Qt.WindowType.Tool
            and flags & Qt.WindowType.WindowStaysOnTopHint
        ):
            return
        menu.setWindowFlags(
            menu.windowFlags() | Qt.WindowType.WindowStaysOnTopHint
        )

    def show_marker_context_menu(self, pos, marker):
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.asset_menu import AssetMenu

        menu = AssetMenu(self)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())
        self._prepare_immersive_safe_menu(menu)
        
        # Declare variables in advance so the code doesn't crash if the buttons are missing
        action_edit = None
        action_delete = None
        action_duplicate = None
        action_goto_settings = None
        
        # Check whether the marker is custom or system-defined
        is_user_marker = marker.get('icon_key') == 'usermarker'
        is_screenshot_marker = marker.get('icon_key') == 'screenshot'
        
        if is_user_marker:
            action_edit = menu.addAction("✏️ Edit Marker")
            action_duplicate = menu.addAction("📋 Duplicate")
            action_delete = menu.addAction("🗑️ Delete Marker")
            menu.addSeparator() 

        action_open_screenshot = None
        action_open_screenshot_folder = None
        if is_screenshot_marker:
            action_open_screenshot = menu.addAction("🖼 Open Screenshot")
            action_open_screenshot_folder = menu.addAction("📂 Open Screenshot folder")
            menu.addSeparator()

        # Stock + custom + screenshots — jump into Marker Settings on the same pin.
        if not marker.get("is_round"):
            action_goto_settings = menu.addAction("➡️ Go to Marker Settings")
            menu.addSeparator()
            
        action_trim = menu.addAction("✂️ Set Trim Start Here")
        action_new_trim = None
        if self.multi_trim_enabled and not getattr(self, "light_screenshot_marks", False):
            from steempeg.ui.icon_assets import tinted_pixmap

            marker_ms = float(marker.get("time_ms") or 0)
            can_add = self.trim_controller.can_add_segment_at(marker_ms)
            action_new_trim = menu.addAction(self._new_trim_menu_label(can_add=can_add))
            icon_pm = tinted_pixmap(
                "trim_icon.png", self.trim_controller.next_segment_color(), 16
            )
            if not icon_pm.isNull():
                action_new_trim.setIcon(QIcon(icon_pm))
                action_new_trim.setIconVisibleInMenu(True)
            action_new_trim.setEnabled(can_add)
        
        # NEW SCREENSHOT BUTTON
        action_screenshot = menu.addAction("📸 Take Screenshot Here")
        action_repeat_map = self._add_repeat_actions(menu, float(marker.get("time_ms") or 0))
        for item in menu.actions():
            emoji, separator, label = item.text().partition(" ")
            if separator:
                item.setProperty("inlineEmoji", emoji)
                item.setText(label)

        self._context_menu_open = True
        self.hovered_marker = marker
        self.update()
        try:
            action = menu.exec(pos)
        finally:
            self._context_menu_open = False
            self._resync_hover_after_menu()
        
        # Handle clicks
        if self._handle_repeat_menu_action(action, action_repeat_map):
            pass
        elif action_edit and action == action_edit:
            self.edit_user_marker(marker)
        elif action_duplicate and action == action_duplicate:
            self.duplicate_marker_requested.emit(marker)
        elif action_delete and action == action_delete:
            self.delete_user_marker(marker)
        elif action_open_screenshot and action == action_open_screenshot:
            self.open_steam_screenshot_requested.emit(marker)
        elif action_open_screenshot_folder and action == action_open_screenshot_folder:
            self.open_steam_screenshot_folder_requested.emit(marker)
        elif action_goto_settings and action == action_goto_settings:
            self.open_marker_settings_requested.emit(marker)
        elif action == action_trim:
            self.set_trim_start_from_marker(marker)
        elif action_new_trim and action == action_new_trim:
            self.add_trim_at(float(marker.get("time_ms") or 0))
        elif action == action_screenshot: # Sending the order to take a screenshot
            self.screenshot_requested.emit(float(marker.get('time_ms', 0)))

    def add_trim_at(self, time_ms: float):
        """Insert a Multi-Trim segment starting at *time_ms* minus configured lead-in."""
        if not self.multi_trim_enabled or self.duration_ms <= 0:
            return None
        self._clear_legacy_trim_staging()
        gap = self.trim_controller.model.free_gap_at(time_ms)
        if gap is None:
            return None
        start_ms = max(float(gap[0]), float(time_ms) - self._trim_lead_in_ms())
        return self.trim_controller.add_segment(
            start_ms,
            None,
            centered=False,
            activate=True,
            record_undo=True,
        )

    def split_trim_at(self, segment_id: str | None, time_ms: float):
        """Split a Multi-Trim segment at *time_ms* when both halves are valid."""
        if not self.multi_trim_enabled or self.duration_ms <= 0:
            return None
        self._clear_legacy_trim_staging()
        return self.trim_controller.split_segment(
            segment_id,
            time_ms,
            activate_right=True,
            record_undo=True,
        )

    def remove_trim_segment(self, segment_id: str) -> bool:
        """Delete a Multi-Trim segment by persistent ID."""
        if not self.multi_trim_enabled:
            return False
        self._clear_legacy_trim_staging()
        return self.trim_controller.remove_segment(segment_id, record_undo=True)

    def build_track_context_menu(self, time_ms: float):
        """Build the right-click timeline menu and action map for *time_ms*."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.asset_menu import AssetMenu
        from steempeg.ui.icon_assets import tinted_pixmap

        menu = AssetMenu(self)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())
        self._prepare_immersive_safe_menu(menu)

        express = getattr(self, "light_screenshot_marks", False)
        action_map: dict[str, object] = {}
        if not express:
            action_add_marker = menu.addAction(
                QIcon(get_resource_path("pointuser.png")), "Add Marker Here"
            )
            action_screenshot = menu.addAction(
                QIcon(get_resource_path("camera.png")), "Take Screenshot Here"
            )
            action_map["add_marker"] = action_add_marker
            action_map["screenshot"] = action_screenshot

        if self.multi_trim_enabled and not express:
            if menu.actions():
                menu.addSeparator()
            hit_seg = (
                self.trim_controller.model.segment_at(time_ms)
                if self.is_trim_mode
                else None
            )
            if hit_seg is None:
                can_add = self.trim_controller.can_add_segment_at(time_ms)
                label = self._new_trim_menu_label(can_add=can_add)
                action_new_trim = menu.addAction(label)
                icon_pm = tinted_pixmap(
                    "trim_icon.png", self.trim_controller.next_segment_color(), 16
                )
                if not icon_pm.isNull():
                    action_new_trim.setIcon(QIcon(icon_pm))
                    action_new_trim.setIconVisibleInMenu(True)
                action_new_trim.setEnabled(can_add)
                action_map["new_trim"] = action_new_trim
            else:
                can_split = self.trim_controller.can_split_at(time_ms, hit_seg.id)
                action_split = menu.addAction("Split here")
                split_pm = tinted_pixmap("trim_icon.png", hit_seg.color, 16)
                if not split_pm.isNull():
                    action_split.setIcon(QIcon(split_pm))
                    action_split.setIconVisibleInMenu(True)
                action_split.setEnabled(can_split)
                action_map["split_trim"] = (action_split, hit_seg.id)

                action_remove = menu.addAction("Remove Trim")
                remove_pm = tinted_pixmap("cancel.png", "#fb7185", 16)
                if not remove_pm.isNull():
                    action_remove.setIcon(QIcon(remove_pm))
                    action_remove.setIconVisibleInMenu(True)
                action_map["remove_trim"] = (action_remove, hit_seg.id)

        action_repeat_map = self._add_repeat_actions(menu, time_ms)
        action_map.update(action_repeat_map)
        return menu, action_map

    def show_track_context_menu(self, pos, time_ms):
        menu, action_map = self.build_track_context_menu(time_ms)
        if not menu.actions():
            return

        self._context_menu_open = True
        try:
            action = menu.exec(pos)
        finally:
            self._context_menu_open = False
            self._resync_hover_after_menu()

        if action is None:
            return
        if self._handle_repeat_menu_action(action, action_map):
            return
        if action == action_map.get("add_marker"):
            self.add_marker_requested.emit(float(time_ms))
        elif action == action_map.get("screenshot"):
            self.screenshot_requested.emit(float(time_ms))
        elif action == action_map.get("new_trim"):
            self.add_trim_at(float(time_ms))
        else:
            split_entry = action_map.get("split_trim")
            remove_entry = action_map.get("remove_trim")
            if split_entry and action == split_entry[0]:
                self.split_trim_at(split_entry[1], float(time_ms))
            elif remove_entry and action == remove_entry[0]:
                self.remove_trim_segment(remove_entry[1])

    def _add_repeat_actions(self, menu, time_ms) -> dict:
        from steempeg.ui.icon_assets import tinted_pixmap

        out: dict = {}
        hit_seg = None
        in_segment = False
        if self.is_trim_mode:
            if self.trim_controller.segments:
                hit_seg = self.trim_controller.model.segment_at(time_ms)
                in_segment = hit_seg is not None
            else:
                in_segment = self.trim_start_ms <= time_ms <= self.trim_end_ms

        is_multi = self.trim_controller.is_multi_trim
        if is_multi:
            if self.repeat_enabled:
                stop_act = menu.addAction("Stop repeating")
                stop_act.setIcon(QIcon(tinted_pixmap("clipcutback.png", "#ffe680", 16)))
                stop_act.setIconVisibleInMenu(True)
                out["repeat_stop"] = stop_act
                out["repeat"] = stop_act
            if hit_seg is not None:
                if not (self.repeat_enabled and self.repeat_segment_id is None):
                    all_act = menu.addAction("Always Repeat (All Trims)")
                    all_act.setIcon(QIcon(tinted_pixmap("clipcutback.png", "#ffe680", 16)))
                    all_act.setIconVisibleInMenu(True)
                    out["repeat_all"] = all_act
                    if not self.repeat_enabled:
                        out["repeat"] = all_act
                if not (self.repeat_enabled and self.repeat_segment_id == hit_seg.id):
                    seg_idx = self.trim_controller.index_of(hit_seg.id)
                    seg_num = seg_idx + 1 if seg_idx >= 0 else 1
                    seg_act = menu.addAction(f"Always Repeat This Trim (#{seg_num})")
                    seg_act.setIcon(QIcon(tinted_pixmap("clipcutback.png", hit_seg.color, 16)))
                    seg_act.setIconVisibleInMenu(True)
                    out["repeat_seg"] = (seg_act, hit_seg.id)
            return out

        if self.repeat_enabled or in_segment:
            action = menu.addAction("Stop repeating" if self.repeat_enabled else "Always Repeat")
            action.setIcon(QIcon(tinted_pixmap("clipcutback.png", "#ffe680", 16)))
            action.setIconVisibleInMenu(True)
            out["repeat"] = action
        return out

    def _handle_repeat_menu_action(self, action, action_map: dict) -> bool:
        if action is None:
            return False
        if action == action_map.get("repeat_stop"):
            self.set_repeat_enabled(False)
            return True
        if action == action_map.get("repeat_all"):
            self.set_repeat_enabled(True, segment_id=None)
            return True
        seg_entry = action_map.get("repeat_seg")
        if seg_entry and action == seg_entry[0]:
            self.set_repeat_enabled(True, segment_id=seg_entry[1])
            return True
        if action == action_map.get("repeat"):
            self.set_repeat_enabled(not self.repeat_enabled)
            return True
        return False

    def _add_repeat_action(self, menu, time_ms):
        """Legacy helper returning the primary repeat action (or None)."""
        actions = self._add_repeat_actions(menu, time_ms)
        return actions.get("repeat") or actions.get("repeat_stop") or actions.get("repeat_all")

    def _resync_hover_after_menu(self) -> None:
        """Re-hit-test under the cursor after a popup Leave/grab cycle."""
        local = self.mapFromGlobal(QCursor.pos())
        if self.duration_ms <= 0 or not self.visibleRegion().contains(local):
            self.dismiss_hover_tools()
            return
        x, y = float(local.x()), float(local.y())
        self.hover_x = x
        self.is_hovering = True
        found = self._marker_at(x, y) if self.drag_state == "none" else None
        if found != getattr(self, "hovered_marker", None):
            self.hovered_marker = found
            if found:
                self._hide_hover_preview()
            elif hasattr(self, "text_tooltip"):
                self.text_tooltip.hide()
            self.update()
        else:
            self.update()

    def set_trim_start_from_marker(self, marker):
        """Snap trim start to the marker, optionally with a Settings lead-in."""
        marker_ms = float(marker.get('time_ms', 0))
        try:
            from steempeg.ui.settings_prefs import current_marker_trim_offset_ms

            lead_ms = max(0, int(current_marker_trim_offset_ms()))
        except Exception:
            lead_ms = 0
        marker_ms = max(0.0, marker_ms - lead_ms)
        
        # 1. If trim mode is OFF - emulate a click on the real Trim button!
        if not self.is_trim_mode:
            # Find the actual button in the main window and click it to sync the UI
            for btn in self.window().findChildren(qtw.QPushButton):
                if "Trim" in btn.text():
                    btn.click() 
                    break
                    
        # 2. UNO Reverse Magic: Move the active trim bar to the marker (teleport across gaps)
        self._clear_legacy_trim_staging()
        self.trim_controller.set_active_start_to(
            marker_ms, uno_reverse=True, allow_teleport=True
        )
        self.update()

    def edit_user_marker(self, marker):
        """Opens the editing window; Steempeg markers persist in app cache only."""
        from steempeg.services import marker_prefs as mprefs

        marker_key = mprefs.user_instance_prefs_key(
            marker.get("id"),
            time_ms=marker.get("time_ms"),
        )
        dialog = EditSteamMarkerDialog(
            marker.get('title', ''),
            marker.get('desc', ''),
            self,
            marker_key=marker_key,
            app_id=getattr(self, "current_app_id", None),
        )
        if dialog.exec():
            marker['title'] = dialog.title_text
            marker['desc'] = dialog.description_text
            self.invalidate_marker_prefs_cache()
            if hasattr(self, 'text_tooltip'):
                self.text_tooltip.hide()
            self.update()
            self.persist_user_marker_fields(marker)
            self._sync_open_marker_settings()

    def persist_user_marker_fields(self, marker) -> None:
        """Save edited marker fields using the active media storage."""
        from steempeg.core.clip_markers_cache import update_user_marker_fields

        rendered_path = getattr(self, "rendered_media_path", None)
        if rendered_path and os.path.isfile(rendered_path):
            cache_dir = getattr(self, "_markers_cache_dir", None)
            if cache_dir:
                from steempeg.core.rendered_media import (
                    canvas_markers_to_sidecar,
                    save_markers_sidecar,
                )
                save_markers_sidecar(
                    cache_dir,
                    rendered_path,
                    canvas_markers_to_sidecar(
                        [
                            m
                            for m in getattr(self, "markers", [])
                            if m.get("icon_key") == "usermarker"
                        ]
                    ),
                )
            return

        update_user_marker_fields(
            getattr(self, "_markers_cache_dir", None),
            marker,
            clip_path=getattr(self, "current_clip_path", None),
            json_path=getattr(self, "current_json_path", None),
        )
        from steempeg.core.clip_markers_cache import (
            is_steempeg_timeline_json,
            sync_user_markers_to_steempeg_timeline,
        )

        json_path = getattr(self, "current_json_path", None)
        if is_steempeg_timeline_json(json_path):
            sync_user_markers_to_steempeg_timeline(
                json_path,
                getattr(self, "markers", []),
                offset_ms=int(getattr(self, "current_offset_ms", 0) or 0),
            )

    def delete_user_marker(self, marker):
        """Remove a user marker from the timeline and Steempeg cache (not Steam JSON)."""
        from steempeg.core.clip_markers_cache import delete_user_marker as cache_delete

        if marker in getattr(self, 'markers', []):
            self.markers.remove(marker)
            self.hovered_marker = None
            if hasattr(self, 'text_tooltip'): self.text_tooltip.hide()
            self.notify_markers_changed()

        rendered_path = getattr(self, "rendered_media_path", None)
        if rendered_path and os.path.isfile(rendered_path):
            cache_dir = getattr(self, "_markers_cache_dir", None)
            if cache_dir:
                from steempeg.core.rendered_media import (
                    canvas_markers_to_sidecar,
                    save_markers_sidecar,
                )
                save_markers_sidecar(
                    cache_dir,
                    rendered_path,
                    canvas_markers_to_sidecar(
                        [
                            m
                            for m in getattr(self, "markers", [])
                            if m.get("icon_key") == "usermarker"
                        ]
                    ),
                )
            return

        cache_delete(
            getattr(self, "_markers_cache_dir", None),
            marker,
            clip_path=getattr(self, "current_clip_path", None),
            json_path=getattr(self, "current_json_path", None),
        )
        from steempeg.core.clip_markers_cache import (
            is_steempeg_timeline_json,
            sync_user_markers_to_steempeg_timeline,
        )

        json_path = getattr(self, "current_json_path", None)
        if is_steempeg_timeline_json(json_path):
            sync_user_markers_to_steempeg_timeline(
                json_path,
                getattr(self, "markers", []),
                offset_ms=int(getattr(self, "current_offset_ms", 0) or 0),
            )

    def mouseMoveEvent(self, event):
        if self.duration_ms <= 0: return
        
        x, y = event.position().x(), event.position().y()
        ms = self.x_to_ms(x)

        prev_hover_x = float(getattr(self, "hover_x", -1.0))
        prev_hovered_handle = getattr(self, "_hovered_trim_handle", None)
        marker_changed = False
        self.hover_x = float(x)
        self.is_hovering = True
        self.is_hovering_trim_handle = False
        # Came back onto the strip — cancel pending leave-warm and any background run.
        if hasattr(self, "_sniper_leave_timer"):
            self._sniper_leave_timer.stop()
        if hasattr(self, "sniper") and self.sniper and getattr(self.sniper, "_background_active", False):
            self.sniper._cancel_background_warm()

        found_marker = None
        # Skip marker hover while actively scrubbing / dragging trim / dragging pin.
        if self.drag_state == "none":
            found_marker = self._marker_at(x, y)
        elif self.drag_state in ("marker_arm", "marker") and self._marker_press:
            found_marker = self._marker_press.get("marker")

        # Updating the UI when the icon focus changes.
        if found_marker != getattr(self, 'hovered_marker', None):
            marker_changed = True
            self.hovered_marker = found_marker
            if found_marker:
                self._hide_hover_preview()
            
            # Logic for a Pop-up Tooltip Beneath the Scrollbar
            if hasattr(self, 'text_tooltip'):
                if found_marker:
                    title = found_marker.get('title', '') or ''
                    desc = found_marker.get('desc', '') or ''
                    try:
                        from steempeg.services import marker_prefs as mprefs

                        keys = mprefs.marker_resolve_keys(found_marker)
                        if keys:
                            key = keys[0]
                            title = mprefs.resolve_display_label(
                                key, fallback=title
                            )
                            ov = mprefs.marker_override(key)
                            ov_desc = str(ov.get("description") or "").strip()
                            if ov_desc:
                                desc = ov_desc
                    except Exception:
                        pass

                    # Title + description only (no drag/jump chrome).
                    if (
                        found_marker.get("icon_key") == "usermarker"
                        or (
                            isinstance(title, str)
                            and title.startswith("user_")
                        )
                    ):
                        if not title or (
                            isinstance(title, str) and title.startswith("user_")
                        ):
                            title = "User Marker"
                        
                    pix = self.get_icon_pixmap(found_marker)
                    tip_x = self.ms_to_x(found_marker["time_ms"])
                    scroll_area = self.parentWidget().parentWidget() if self.parentWidget() else self
                    global_y = scroll_area.mapToGlobal(QPoint(0, scroll_area.height() + 2)).y()
                    global_x = self.mapToGlobal(QPoint(int(tip_x), 0)).x()
                    self.text_tooltip.show_marker(
                        str(title or ""), str(desc or "").strip(), pix, global_x, global_y
                    )
                else:
                    self.text_tooltip.hide()
        
        # Change the cursor to the default (arrow) when hovering over an icon.
        hover_handle = None
        if found_marker:
            current_cursor = Qt.ArrowCursor
        else:
            current_cursor = Qt.PointingHandCursor

        if self.drag_state == 'none' and not found_marker:
            hover_handle = self._trim_handle_hit(x, y)
            if hover_handle is not None:
                current_cursor, self.is_hovering_trim_handle = Qt.SizeHorCursor, True
        handle_changed = hover_handle != prev_hovered_handle
        self._hovered_trim_handle = hover_handle

        if self.drag_state in ['trim_l', 'trim_r']:
            current_cursor, self.is_hovering_trim_handle = Qt.SizeHorCursor, True
        elif self.drag_state in ("marker_arm", "marker"):
            current_cursor = Qt.SizeHorCursor

        self.setCursor(current_cursor)

        if hasattr(self, 'preview_widget'):
            if getattr(self, 'hovered_marker', None) or self.drag_state in (
                "marker_arm",
                "marker",
            ):
                if self.preview_widget.isVisible():
                    self._hide_hover_preview()
            else:
                hover_ms = max(0.0, min(ms, float(self.duration_ms)))
                sec = int(hover_ms // 1000)
                h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
                time_str = f"{h:02d}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"

                if not self.is_trim_mode:
                    is_in_trim = False
                elif self.trim_controller.segments:
                    is_in_trim = self.trim_controller.model.segment_at(hover_ms) is not None
                else:
                    is_in_trim = self.trim_start_ms <= hover_ms <= self.trim_end_ms
                bucket_sec = preview_bucket_sec(hover_ms, self.duration_ms)
                self.preview_widget.update_time_display(time_str, is_in_trim)
                if bucket_sec != self._hover_preview_bucket:
                    self._hover_preview_bucket = self.pending_sec = bucket_sec
                    # The worker coalesces requests. Never wait for the mouse to stop.
                    cached = self.trigger_sniper() if self.current_video_path else None
                    if cached is not None:
                        self.preview_widget.set_preview_pixmap(cached)
                        self.preview_widget.set_sniper_sensor("ram")
                    else:
                        self.preview_widget.start_loading()
                        self.preview_widget.set_sniper_sensor("gen")

                self._place_hover_preview(event.globalPosition().x())
        
        if self.drag_state == 'none':
            if marker_changed or handle_changed or prev_hover_x < 0:
                self.update()
            else:
                self._update_x_band(prev_hover_x, x, pad=28.0)
            return

        # Custom-pin drag: arm → drag after a few pixels so click still jumps.
        if self.drag_state == "marker_arm" and self._marker_press:
            press = self._marker_press
            dx = float(x) - float(press["x"])
            dy = float(y) - float(press["y"])
            if (dx * dx + dy * dy) ** 0.5 >= self._MARKER_DRAG_THRESHOLD_PX * self.interface_scale.factor:
                self.drag_state = "marker"
                self.pause_requested.emit()
                if hasattr(self, "text_tooltip"):
                    self.text_tooltip.hide()

        if self.drag_state == "marker" and self._marker_press:
            marker = self._marker_press.get("marker")
            if marker is not None:
                new_ms = int(max(0.0, min(self.x_to_ms(x), float(self.duration_ms))))
                marker["time_ms"] = new_ms
                offset = int(getattr(self, "current_offset_ms", 0) or 0)
                marker["raw_time_ms"] = new_ms + offset
                self.hovered_marker = marker
                self.update()
            return
            
        if self.drag_state == 'playhead':
            self.update_playhead(x, immediate_seek=False)
        elif self.drag_state == 'trim_l':
            seg_id = self._drag_trim_segment_id or self.trim_controller.active_segment_id
            if seg_id:
                self.trim_controller.update_segment(
                    seg_id, start_ms=ms, clamp=True, record_undo=False
                )
            else:
                self.trim_start_ms = max(0.0, min(ms, self.trim_end_ms - 1000))
                self.update()
        elif self.drag_state == 'trim_r':
            seg_id = self._drag_trim_segment_id or self.trim_controller.active_segment_id
            if seg_id:
                self.trim_controller.update_segment(
                    seg_id, end_ms=ms, clamp=True, record_undo=False
                )
            else:
                self.trim_end_ms = min(
                    float(self.duration_ms), max(ms, self.trim_start_ms + 1000)
                )
                self.update()
        elif self.drag_state == "marker_arm":
            # Still under threshold — wait for release (click) or more move.
            self.update()
    
    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton: return
        if self.drag_state == 'playhead':
            self.user_seek_lock_time = time.time() + 0.15
            release_ms = self._clamp_playhead(self.x_to_ms(event.position().x()))
            if (
                self._drag_seek_timer.isActive()
                or self._last_emitted_seek_ms is None
                or abs(release_ms - self._last_emitted_seek_ms) >= 1.0
            ):
                self.update_playhead(event.position().x())
            else:
                self._drag_seek_timer.stop()
            self._begin_seek_hold(self.visual_ms)
            self.resume_requested.emit()
        elif self.drag_state in ['trim_l', 'trim_r']:
            committed = self.trim_controller.commit_edit(emit_legacy=True)
            if not committed and not self.trim_controller.segments:
                self.trim_changed.emit(int(self.trim_start_ms), int(self.trim_end_ms))
            self._drag_trim_segment_id = None
            self._drag_trim_last_bounds = None
            self.update()
        elif self.drag_state == "marker":
            press = self._marker_press or {}
            marker = press.get("marker")
            if marker is not None:
                self._finalize_marker_drag(marker)
            self.resume_requested.emit()
        elif self.drag_state == "marker_arm":
            # Click without drag — keep prior jump / strip seek behavior.
            press = self._marker_press or {}
            marker = press.get("marker")
            if marker is not None and press.get("jump_ok"):
                jump_time = max(
                    0, int(marker.get("time_ms") or 0) - self._marker_jump_offset_ms()
                )
                self.force_jump(jump_time)
            elif press.get("on_strip"):
                self.pause_requested.emit()
                self.update_playhead(press.get("x", event.position().x()))
                self.resume_requested.emit()
        self.drag_state = 'none'
        self._marker_press = None
        self.interaction_finished.emit()

    def _finalize_marker_drag(self, marker: dict) -> None:
        """Clamp, de-dupe exact ms, persist, refresh open Marker Settings."""
        try:
            ms = int(marker.get("time_ms") or 0)
        except (TypeError, ValueError):
            ms = 0
        ms = max(0, min(ms, max(0, int(self.duration_ms) - 1)))
        occupied = {
            int(m.get("time_ms") or 0)
            for m in getattr(self, "markers", []) or []
            if m is not marker
        }
        while ms in occupied and ms < int(self.duration_ms):
            ms += 1
        marker["time_ms"] = ms
        offset = int(getattr(self, "current_offset_ms", 0) or 0)
        marker["raw_time_ms"] = ms + offset

        markers = getattr(self, "markers", None)
        if isinstance(markers, list):
            markers.sort(key=lambda m: int(m.get("time_ms") or 0))

        self._persist_user_marker_position(marker)
        if hasattr(self, "notify_markers_changed"):
            self.notify_markers_changed(animate=False)
        else:
            self.update()

    def _persist_user_marker_position(self, marker: dict) -> None:
        """Write moved custom pin time into sidecar / steempeg timeline / cache."""
        rendered_path = getattr(self, "rendered_media_path", None)
        if rendered_path and os.path.isfile(rendered_path):
            cache_dir = getattr(self, "_markers_cache_dir", None)
            if cache_dir:
                from steempeg.core.rendered_media import (
                    canvas_markers_to_sidecar,
                    save_markers_sidecar,
                )

                save_markers_sidecar(
                    cache_dir,
                    rendered_path,
                    canvas_markers_to_sidecar(
                        [
                            m
                            for m in getattr(self, "markers", []) or []
                            if m.get("icon_key") == "usermarker"
                        ]
                    ),
                )
            return

        from steempeg.core.clip_markers_cache import (
            is_steempeg_timeline_json,
            sync_user_markers_to_steempeg_timeline,
            upsert_user_marker,
        )

        json_path = getattr(self, "current_json_path", None)
        if is_steempeg_timeline_json(json_path):
            sync_user_markers_to_steempeg_timeline(
                json_path,
                getattr(self, "markers", []) or [],
                offset_ms=int(getattr(self, "current_offset_ms", 0) or 0),
            )
            return

        upsert_user_marker(
            getattr(self, "_markers_cache_dir", None),
            marker,
            clip_path=getattr(self, "current_clip_path", None),
            json_path=json_path,
        )

    def _sync_open_marker_settings(self) -> None:
        try:
            from steempeg.ui.marker_settings_dialog import MarkerSettingsDialog

            for w in qtw.QApplication.topLevelWidgets():
                if isinstance(w, MarkerSettingsDialog) and w.isVisible() and w._canvas() is self:
                    w._sync_clip_markers_from_canvas()
        except Exception:
            pass

    def _flush_drag_seek(self):
        """Emit a throttled playhead seek to MPV and timestamp it."""
        self._last_drag_seek_at = time.perf_counter()
        self._request_playhead_seek()

    def update_playhead(self, mouse_x, *, immediate_seek: bool = True):
        # Use the SAME padded mapping as x_to_ms/ms_to_x, otherwise the playhead is
        # drawn off from where the cursor clicked (up to ±pad px, worst at the edges).
        now = time.perf_counter()
        self._eof_gliding = False
        self.visual_ms = self._clamp_playhead(self.x_to_ms(mouse_x))
        self.target_ms = self.visual_ms
        self.vlc_last_update_time = now
        self.playhead_time_changed.emit(int(self.visual_ms))
        self.update()
        self._refresh_overview_playhead_marker()
        if immediate_seek:
            self._drag_seek_timer.stop()
            self._flush_drag_seek()
        elif now - self._last_drag_seek_at >= 0.04:
            self._drag_seek_timer.stop()
            self._flush_drag_seek()
        elif not self._drag_seek_timer.isActive():
            self._drag_seek_timer.start(40)
        
    def force_jump(self, new_position_ms, *, seek=True):
        if self.duration_ms <= 0: return
        self._eof_gliding = False
        self.visual_ms = self._clamp_playhead(new_position_ms)
        self.target_ms = self.visual_ms
        self.vlc_last_update_time = time.perf_counter()
        self.user_seek_lock_time = time.time() + 0.15
        self.playhead_time_changed.emit(int(self.visual_ms))
        if seek:
            self._begin_seek_hold(self.visual_ms)
            self._request_playhead_seek()
        else:
            self._clear_seek_hold()
        self.update()
        self._refresh_overview_playhead_marker()

    def _request_playhead_seek(self):
        bounds = self.repeat_bounds
        target = self.visual_ms
        if bounds:
            start, end = bounds
            # B itself is the loop trigger. Seeking there can hit EOF directly.
            target = min(target, max(start, end - 1.0))
        elif (
            self.repeat_enabled
            and self.is_trim_mode
            and self.trim_controller.is_multi_trim
            and self.trim_controller.segments
        ):
            last_seg = self.trim_controller.segments[-1]
            if target >= last_seg.end_ms:
                target = max(float(last_seg.start_ms), float(last_seg.end_ms) - 1.0)
        target_int = int(target)
        self._last_emitted_seek_ms = float(target_int)
        self.seek_requested.emit(target_int)
    def leaveEvent(self, event):
        # Popup grab (context menu) synthesizes Leave even while the cursor is
        # still over this canvas — keep marker hover so selection/RMB stay alive.
        if getattr(self, "_context_menu_open", False):
            super().leaveEvent(event)
            return
        # Floating Tools (preview / tip) stack above modeless dialogs — always
        # dismiss them on Leave. Keeping them for "still on strip" left a stuck
        # thumb over Marker Settings after a synthetic Leave + real move.
        self._hide_hover_preview()
        if hasattr(self, "text_tooltip"):
            self.text_tooltip.hide()
        # Native mpv / floating Tool chrome can synthesize Leave while the cursor
        # is still on the strip (common in Portable theatre). Only keep hover if
        # our own window is still active and topmost at the cursor (Start menu /
        # another window overlapping the strip must dismiss the ghost playhead).
        global_pos = QCursor.pos()
        win = self.window()
        win_active = win is not None and win.isActiveWindow()
        top = QApplication.topLevelAt(global_pos)
        same_top = top is None or top is win or (win is not None and win.isAncestorOf(top))
        if win_active and same_top and self.rect().contains(self.mapFromGlobal(global_pos)):
            super().leaveEvent(event)
            return
        self.is_hovering = False
        self.hover_x = -1.0
        self.hovered_marker = None
        # Debounced: after a real leave, sniper warms ±15s for ~15s wall time, then idles.
        if hasattr(self, "_sniper_leave_timer"):
            self._sniper_leave_timer.start(280)
        elif hasattr(self, 'sniper') and self.sniper:
            self.sniper.pause_hover()
        self.setCursor(Qt.ArrowCursor) 
        self.update() 
        super().leaveEvent(event)

    # Explicitly intercept the wheel directly on the canvas so Qt doesn't eat up the scroll
    def wheelEvent(self, event):
        # If Alt or Ctrl is pressed, we forcefully break the event out
        if (event.modifiers() & Qt.AltModifier) or (event.modifiers() & Qt.ControlModifier):
            parent = self.parentWidget()
            while parent:
                if isinstance(parent, QScrollArea):
                    parent.handle_zoom(event)
                    event.accept()
                    return
                parent = parent.parentWidget()
        event.ignore()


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

    def _scroll_fraction(self) -> float:
        gmin, gmax = int(self.minimum()), int(self.maximum())
        span = gmax - gmin
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (int(self.value()) - gmin) / float(span)))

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
    

# --- TIMELINE HOVER PREVIEW SPINNER ---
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


# --- FLOATING TIMELINE PREVIEW WIDGET ---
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
        if not sniper_sensor_enabled():
            self._sniper_sensor.set_state("idle")
            if (state or "").strip().lower() in ("ok", "pyav", "ffmpeg", "ram", "miss", "err", "error", "disk"):
                self._loading_overlay.stop()
            return
        self._sniper_sensor.set_state(state, elapsed_ms)
        if (state or "").strip().lower() in ("ok", "pyav", "ffmpeg", "ram", "miss", "err", "error", "disk"):
            self._loading_overlay.stop()
        self._sniper_sensor.raise_()
