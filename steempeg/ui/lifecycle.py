"""Application lifecycle and chrome, mixed into the main application.

These methods cover the status bar, the global event filter, window close and
exit cleanup, the About dialog, opening the logs, path elision and resetting
per-clip state. They run on the application instance and reach its widgets and
state through self.
"""
import logging
import os
import sys
import time
from functools import lru_cache

import psutil

from PySide6.QtCore import QEvent, QRectF, QSize, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from steempeg.infra import logging as log_util
from steempeg.infra import paths
from steempeg.infra.paths import get_resource_path
from steempeg.ui.pro_appearance import themed_asset_path
from steempeg.version import APP_VERSION_STR
from steempeg.ui.message_dialog import steempeg_information, steempeg_question, steempeg_warning


@lru_cache(maxsize=16)
def _crisp_icon(path, size, dpr=2.0):
    """Smoothly-scaled, HiDPI-aware icon so embedded logos aren't pixelated."""
    pix = QPixmap(path)
    if pix.isNull():
        return pix
    scaled = pix.scaled(
        int(size * dpr),
        int(size * dpr),
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    scaled.setDevicePixelRatio(dpr)
    return scaled


def _color_rgba(color: QColor | None) -> tuple[int, int, int, int] | None:
    if color is None or not color.isValid():
        return None
    return (color.red(), color.green(), color.blue(), color.alpha())


@lru_cache(maxsize=32)
def _round_pixmap_cached(
    path: str,
    size: int,
    plate_rgba: tuple[int, int, int, int] | None,
    ring_rgba: tuple[int, int, int, int] | None,
    ring_pair_rgba: tuple[tuple[int, int, int, int], tuple[int, int, int, int]] | None,
    ring_split_deg: float,
    ring_width: float,
    content_scale: float,
) -> QPixmap:
    """Cached circular badge renderer for About developer / powered-by artwork."""
    raw = QPixmap(path)
    if raw.isNull():
        return QPixmap()
    square = raw.scaled(
        size,
        size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    if square.width() > size or square.height() > size:
        x = max(0, (square.width() - size) // 2)
        y = max(0, (square.height() - size) // 2)
        square = square.copy(x, y, size, size)
    scale = max(0.2, min(1.0, float(content_scale)))
    if scale < 1.0:
        mark_size = max(1, int(round(size * scale)))
        square = square.scaled(
            mark_size,
            mark_size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    out = QPixmap(size, size)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path_clip = QPainterPath()
    path_clip.addEllipse(0.0, 0.0, float(size), float(size))
    if plate_rgba is not None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(*plate_rgba))
        painter.drawEllipse(0, 0, size, size)
    painter.setClipPath(path_clip)
    ox = (size - square.width()) // 2
    oy = (size - square.height()) // 2
    painter.drawPixmap(ox, oy, square)
    if ring_width > 0 and (ring_pair_rgba is not None or ring_rgba is not None):
        # Stroke after the mark so the rim stays visible on top.
        painter.setClipping(False)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        inset = float(ring_width) / 2.0
        rim = QRectF(
            inset,
            inset,
            float(size) - float(ring_width),
            float(size) - float(ring_width),
        )
        if ring_pair_rgba is not None:
            # Two flat-cap semicircles → hard split on the logo diagonal.
            start = float(ring_split_deg)
            for rgba, arc_start in (
                (ring_pair_rgba[0], start),
                (ring_pair_rgba[1], start + 180.0),
            ):
                pen = QPen(QColor(*rgba))
                pen.setWidthF(float(ring_width))
                pen.setCosmetic(False)
                pen.setCapStyle(Qt.PenCapStyle.FlatCap)
                painter.setPen(pen)
                painter.drawArc(rim, int(round(arc_start * 16)), 180 * 16)
        elif ring_rgba is not None:
            pen = QPen(QColor(*ring_rgba))
            pen.setWidthF(float(ring_width))
            pen.setCosmetic(False)
            painter.setPen(pen)
            painter.drawEllipse(rim)
    painter.end()
    return out


def _round_pixmap(
    path: str,
    size: int,
    *,
    plate: QColor | None = None,
    ring: QColor | None = None,
    ring_pair: tuple[QColor, QColor] | None = None,
    ring_split_deg: float = 45.0,
    ring_width: float = 2.5,
    content_scale: float = 1.0,
) -> QPixmap:
    """Circular crop for About developer / powered-by badges.

    Optional ``plate`` fills the disc; ``ring`` strokes a solid rim
    (FFmpeg: dark plate + green rim). ``ring_pair`` draws a hard two-tone
    rim split along a diameter (PyAV blue/yellow along the logo slant).
    ``ring_split_deg`` is the Qt arc start for the first colour (0° = 3
    o'clock, CCW); 45° puts the split on the PyAV top-right→bottom-left
    diagonal with colour[0] on the NW half.
    ``content_scale`` < 1 insets the mark inside the disc.
    """
    pair_rgba = None
    if ring_pair is not None:
        c0 = _color_rgba(ring_pair[0]) or (0, 0, 0, 0)
        c1 = _color_rgba(ring_pair[1]) or (0, 0, 0, 0)
        pair_rgba = (c0, c1)
    cached = _round_pixmap_cached(
        os.path.normpath(path) if path else "",
        int(size),
        _color_rgba(plate),
        _color_rgba(ring),
        pair_rgba,
        float(ring_split_deg),
        float(ring_width),
        float(content_scale),
    )
    return QPixmap(cached) if not cached.isNull() else QPixmap()


def warmup_about_assets() -> None:
    """Pre-decode About logos, circular badges, and Fredoka font after startup."""
    try:
        t0 = time.perf_counter()
        from steempeg.infra.client_info import client_platform
        from steempeg.ui.icon_assets import info_icon, load_icon, load_pixmap
        from steempeg.ui.icon_utils import app_logo_pixmap
        from steempeg.ui.kofi_dialog import kofi_cup_pixmap, register_bundled_fredoka

        plat = client_platform()
        _crisp_icon(themed_asset_path("logo.png"), 110, dpr=1.0)
        _crisp_icon(get_resource_path("phibechipeegg.png"), 110, dpr=1.0)
        _round_pixmap(get_resource_path("applejuicy23.png"), 48)
        _round_pixmap(
            get_resource_path("ffmpeg.png"),
            68,
            plate=QColor("#121317"),
            ring=QColor("#2f9a35"),
            ring_width=1.25,
            content_scale=0.72,
        )
        _round_pixmap(
            get_resource_path("pyav.png"),
            68,
            plate=QColor("#121317"),
            ring_pair=(QColor("#4A84C4"), QColor("#E4B53A")),
            ring_split_deg=45.0,
            ring_width=1.25,
            content_scale=0.72,
        )
        _round_pixmap(
            get_resource_path("mpv.png"),
            68,
            plate=QColor("#121317"),
            ring=QColor("#8B3DB8"),
            ring_width=1.25,
            content_scale=0.72,
        )
        _crisp_icon(get_resource_path("github.jpg"), 18)
        _crisp_icon(get_resource_path("steam.png"), 18)
        info_icon(14)
        app_logo_pixmap(14)
        if plat.icon_asset:
            load_pixmap(plat.icon_asset, 14)
        register_bundled_fredoka()
        kofi_cup_pixmap(16)
        logging.info("About warmup: done in %.1f ms", (time.perf_counter() - t0) * 1000.0)
    except Exception:
        logging.debug("About asset warmup failed; lazy loading remains active", exc_info=True)


class _AboutLinkLabel(QLabel):
    """Clickable label that opens an external URL."""

    def __init__(self, url: str, parent=None):
        super().__init__(parent)
        self._url = url
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._url:
            from PySide6.QtGui import QDesktopServices

            QDesktopServices.openUrl(QUrl(self._url))
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _AboutThanksHeart(QLabel):
    """Unicode ♥ next to Powered by — hover/click shows the special-thanks note."""

    _THANKS = (
        "Special thanks to these projects — without them Steempeg "
        "simply wouldn't exist."
    )

    def __init__(self, parent=None):
        super().__init__("♥", parent)
        self.setObjectName("AboutThanksHeart")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(self._THANKS)
        self.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            from PySide6.QtGui import QCursor
            from PySide6.QtWidgets import QToolTip

            QToolTip.showText(QCursor.pos(), self._THANKS, self)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _AboutEggLogo(QLabel):
    """About logo that quietly toggles logo ↔ Phibe Chupe on left click.

    A real subclass (not an instance monkey-patch) so Qt virtual dispatch
    always delivers mouse presses. The hit target stays opaque for mouse
    purposes so clicks cannot fall through a translucent About shell.
    """

    def __init__(self, normal: QPixmap, egg: QPixmap, parent=None):
        super().__init__(parent)
        self._normal = normal
        self._egg = egg
        self._egg_on = False
        if not normal.isNull():
            self.setPixmap(normal)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(128, 128)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # Transparent look is fine; do not let clicks pierce the dialog.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self._egg.isNull() and self._normal.isNull():
                event.accept()
                return
            self._egg_on = not self._egg_on
            pix = self._egg if self._egg_on and not self._egg.isNull() else self._normal
            if not pix.isNull():
                self.setPixmap(pix)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        event.accept()


class LifecycleMixin:
    def eventFilter(self, source, event):
        if getattr(self, '_is_closing', False):
            return False

        # Esc clears Clips/Rendered multi-select before anything else closes.
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride):
            if event.key() == Qt.Key.Key_Escape:
                if getattr(self, "is_fullscreen", False):
                    return False
                # Portable Choose-a-Clip sheet owns Esc (clear, then close).
                if getattr(self, "_portable_clip_picker_open", False):
                    return False
                if self._escape_targets_library(source) and hasattr(
                    self, "clear_library_item_selection"
                ):
                    if self.clear_library_item_selection():
                        if event.type() == QEvent.Type.ShortcutOverride:
                            event.accept()
                        return True

        # --- FLOATING PANEL RESIZE LOGIC ---
        if source == self.ui and event.type() == QEvent.Type.Resize:
            if getattr(self, 'is_fullscreen', False):
                if hasattr(self, '_position_immersive_esc_hint'):
                    self._position_immersive_esc_hint()
                if hasattr(self, 'align_fullscreen_hud'):
                    self.align_fullscreen_hud()
            return False

        if hasattr(self, 'video_wrapper') and source == self.video_wrapper and event.type() == QEvent.Type.Resize:
            if getattr(self, 'is_fullscreen', False) and hasattr(self, 'player_footer_frame'):
                self.align_fullscreen_hud()
            return False

        if hasattr(self, 'mpv_wrapper') and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Move,
        ):
            tracked = (
                getattr(self.ui, 'right_panel', None),
                getattr(self, 'video_wrapper', None),
                getattr(self, 'aspect_frame', None),
                getattr(self.ui, 'video_container', None),
            )
            if source in tracked:
                self.mpv_wrapper.update_geometry()
            return False

        # 1. Table (List) — Ctrl/Alt/Shift+LMB multi-select; RMB opens context menu only
        if hasattr(self.ui, 'table_clips') and source == self.ui.table_clips.viewport():
            if event.type() == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.RightButton:
                    self.show_clip_context_menu(event.position().toPoint())
                    return True
                if event.button() == Qt.LeftButton:
                    mods = event.modifiers()
                    if mods & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier):
                        if hasattr(self, "_table_apply_click_modifiers"):
                            self._table_apply_click_modifiers(
                                self.ui.table_clips, event.position().toPoint(), mods
                            )
                            return True
                    
        # 2. Grid — RMB opens menu; LMB multi-select is handled on cards / empty viewport
        if hasattr(self, "grid_clips") and source in (
            self.grid_clips,
            self.grid_clips.viewport(),
        ):
            if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                if getattr(self, "_clips_progressive_active", False) and hasattr(
                    self, "_schedule_clips_viewport_refresh"
                ):
                    delay = 0 if event.type() == QEvent.Type.Show else 50
                    self._schedule_clips_viewport_refresh(delay)
                return False
            if source != self.grid_clips.viewport():
                return False
            if event.type() == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.RightButton:
                    self.show_grid_context_menu(event.position().toPoint())
                    return True
                if event.button() == Qt.LeftButton and hasattr(self, '_handle_grid_viewport_press'):
                    return self._handle_grid_viewport_press(event)
            if event.type() == QEvent.Type.MouseMove and event.buttons() & Qt.LeftButton:
                return True

        if hasattr(self, 'table_rendered') and source == self.table_rendered.viewport():
            if event.type() == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.RightButton:
                    if hasattr(self, 'show_rendered_table_context_menu'):
                        self.show_rendered_table_context_menu(event.position().toPoint())
                    return True
                if event.button() == Qt.LeftButton:
                    mods = event.modifiers()
                    if mods & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier):
                        if hasattr(self, "_table_apply_click_modifiers"):
                            self._table_apply_click_modifiers(
                                self.table_rendered, event.position().toPoint(), mods
                            )
                            return True

        if hasattr(self, 'grid_rendered') and source == self.grid_rendered.viewport():
            if event.type() == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.RightButton:
                    if hasattr(self, 'show_rendered_grid_context_menu'):
                        self.show_rendered_grid_context_menu(event.position().toPoint())
                    return True
                if event.button() == Qt.LeftButton and hasattr(self, '_handle_rendered_grid_viewport_press'):
                    return self._handle_rendered_grid_viewport_press(event)
            if event.type() == QEvent.Type.MouseMove and event.buttons() & Qt.LeftButton:
                return True

        # Screenshots — photo tiles own click/open; kill IconMode rubber-band ghost.
        # Placeholders (no ScreenshotPhoto yet) need click handling here.
        if hasattr(self, "grid_screenshots") and source in (
            self.grid_screenshots,
            self.grid_screenshots.viewport(),
        ):
            if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                if hasattr(self, "_schedule_screenshots_grid_reflow"):
                    # Widen: reflow ASAP so 3→4 columns land. Narrow/show: debounce
                    # past intermediate chrome widths (avoids sticky 2-col gap).
                    delay = 0 if event.type() == QEvent.Type.Show else 80
                    if event.type() == QEvent.Type.Resize:
                        vp = self.grid_screenshots.viewport()
                        w = int(vp.width()) if vp is not None else 0
                        prev = int(getattr(self, "_screenshots_last_reflow_w", 0) or 0)
                        self._screenshots_last_reflow_w = w
                        if w > prev:
                            delay = 0
                    self._schedule_screenshots_grid_reflow(delay)
                    if event.type() == QEvent.Type.Show:
                        self._schedule_screenshots_grid_reflow(50)
                elif hasattr(self, "_schedule_screenshots_viewport_refresh"):
                    self._schedule_screenshots_viewport_refresh(50)
                return False
            if source != self.grid_screenshots.viewport():
                return False
            if event.type() == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.RightButton:
                    item = self.grid_screenshots.itemAt(event.position().toPoint())
                    if item is not None and self.grid_screenshots.itemWidget(item) is None:
                        if hasattr(self, "_materialize_screenshot_item"):
                            self._materialize_screenshot_item(item)
                    if hasattr(self, "show_screenshots_grid_context_menu"):
                        self.show_screenshots_grid_context_menu(event.position().toPoint())
                    return True
                if event.button() == Qt.LeftButton:
                    item = self.grid_screenshots.itemAt(event.position().toPoint())
                    if item is None:
                        if hasattr(self, "_clear_screenshots_selection_visual"):
                            self._clear_screenshots_selection_visual()
                        return True
                    if self.grid_screenshots.itemWidget(item) is None:
                        # Materialize without selecting; the photo commits only
                        # when the left button is released inside its bounds.
                        if hasattr(self, "_materialize_screenshot_item"):
                            self._materialize_screenshot_item(item)
                        photo = self.grid_screenshots.itemWidget(item)
                        if photo is not None and hasattr(photo, "begin_external_press"):
                            photo.begin_external_press(
                                event.globalPosition().toPoint(), event.modifiers()
                            )
                        return True
            if event.type() == QEvent.Type.MouseMove and event.buttons() & Qt.LeftButton:
                return True

        return super().eventFilter(source, event)

    def _escape_targets_library(self, source) -> bool:
        """True when Esc should clear Clips Manager / Rendered selection."""
        libs = []
        for name in ("grid_clips", "grid_rendered", "table_rendered", "grid_screenshots", "table_screenshots"):
            w = getattr(self, name, None)
            if w is not None:
                libs.append(w)
                vp = getattr(w, "viewport", None)
                if callable(vp):
                    try:
                        libs.append(vp())
                    except Exception:
                        pass
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is not None:
            libs.append(table)
            try:
                libs.append(table.viewport())
            except Exception:
                pass
        left = getattr(getattr(self, "ui", None), "left_panel", None)
        if left is not None:
            libs.append(left)

        node = source
        while node is not None:
            if node in libs:
                return True
            try:
                node = node.parentWidget() if hasattr(node, "parentWidget") else None
            except RuntimeError:
                break
        # Focus may sit on a card child while the event source is the window.
        try:
            focus = QApplication.focusWidget() if QApplication.instance() else None
        except Exception:
            focus = None
        node = focus
        while node is not None:
            if node in libs:
                return True
            try:
                node = node.parentWidget() if hasattr(node, "parentWidget") else None
            except RuntimeError:
                break
        return False

    def _sync_mpv_surface_geometry(self, *args):
        """Re-pin the native mpv child after splitter / panel layout changes."""
        wrapper = getattr(self, "mpv_wrapper", None)
        if wrapper is not None:
            if hasattr(wrapper, "force_geometry_refresh"):
                wrapper.force_geometry_refresh()
            else:
                wrapper.update_geometry()

    def _install_mpv_geometry_hooks(self):
        # Windows formula: hook both splitters so the embed stays clipped while
        # the player panel moves. update_geometry early-outs on unchanged rects.
        for splitter in (
            getattr(self.ui, "main_splitter", None),
            getattr(self, "right_h_splitter", None),
        ):
            if splitter is not None:
                splitter.splitterMoved.connect(self._sync_mpv_surface_geometry)

    def set_status(self, text):
        """Updates the render status row (delegates to update_status_indicator when available)."""
        if hasattr(self, 'update_status_indicator'):
            text = str(text or "")
            # Screenshots load/count belongs in library chrome (Shots count), not the
            # Render Settings status strip — opening the tab was spamming the dash.
            if text.startswith("Screenshots:") or text.startswith("Refreshing Screenshots"):
                if hasattr(self, "_update_library_count_label"):
                    self._update_library_count_label()
                return
            # Steam meta / library refresh summaries — purple, never idle-green,
            # then snap back to Ready.
            if text.startswith("Refreshed ") and " from Steam" in text:
                self.update_status_indicator(text, "accent")
                if hasattr(self, "_schedule_transient_status_clear"):
                    self._schedule_transient_status_clear(1800)
                return
            if text.startswith("Refreshing game ") and " from Steam" in text:
                self.update_status_indicator(text, "busy")
                return
            state = "ready"
            if text == "Error!":
                state = "error"
            elif text == "Success":
                state = "success"
            elif text == "Cancelled":
                state = "cancelled"
            elif "%" in text:
                state = "rendering"
            elif text.endswith("..."):
                state = "busy"
            elif text.endswith(".."):
                state = "busy"
            elif text.endswith("…"):
                state = "busy"
            self.update_status_indicator(text, state)

    def install_tray(self, *, background_launch: bool = False) -> None:
        """Creates the tray icon and applies the «Keep Steempeg running in the tray» setting.

        A fresh install with the installer's autostart box ticked has no saved
        tray setting yet; it is switched on so Settings shows what really happens.
        """
        from steempeg.infra.autostart import read_autostart_enabled
        from steempeg.ui.settings_prefs import (
            KEY_KEEP_RUNNING_IN_TRAY,
            load_keep_running_in_tray,
        )
        from steempeg.ui.tray import SteempegTray

        self._tray = SteempegTray(self, background_launch=background_launch)
        try:
            settings = self.load_user_settings() or {}
        except Exception:
            settings = {}
        keep_running = load_keep_running_in_tray(settings)
        if KEY_KEEP_RUNNING_IN_TRAY not in settings and read_autostart_enabled():
            keep_running = True
            try:
                self.save_user_settings(KEY_KEEP_RUNNING_IN_TRAY, True)
            except Exception:
                logging.debug("Tray: could not save the autostart-implied setting", exc_info=True)
        self._tray.apply_keep_running(keep_running)

    def apply_keep_running_in_tray(self, enabled: bool) -> None:
        """Turns tray mode on / off live after Settings → Save."""
        tray = getattr(self, "_tray", None)
        if tray is not None:
            tray.apply_keep_running(enabled)

    def closeEvent(self, event):
        """ Triggered automatically when the window's red 'X' button is clicked """
        # Must run before the ffmpeg kill below, or hiding to tray would abort renders.
        tray = getattr(self, "_tray", None)
        if tray is not None and tray.keeps_running_on_close():
            event.ignore()
            tray.hide_main_window()
            return
        self._force_pause = True
        self._is_closing = True
        workspace = getattr(self, "_workspace_session", None)
        if workspace is not None:
            workspace.close()

        # A real close quits the app; an Express player left open would keep the
        # process (and the new-clip watcher) alive after the ffmpeg kill below.
        for express_player in list((getattr(self, "_express_players", None) or {}).values()):
            try:
                express_player.close()
            except RuntimeError:
                pass

        # Tear down the floating buffering window so it can't linger as a ghost.
        overlay = getattr(self, '_buffering_overlay', None)
        if overlay is not None:
            overlay.hide_loading()
            overlay.deleteLater()
            self._buffering_overlay = None
        pulse = getattr(self, "_play_pause_pulse", None)
        if pulse is not None:
            try:
                pulse.cancel()
            except Exception:
                pass
            pulse.deleteLater()
            self._play_pause_pulse = None

        # 1. Kill the player if it is active.
        if hasattr(self, 'player') and self.player:
            try:
                self.player.pause = True
            except Exception:
                pass
            try:
                self.player.command('stop')
            except Exception:
                pass
            try:
                # Tear down libmpv so close doesn't race a dead core.
                self.player.terminate()
            except Exception:
                pass
            self.player = None

        if hasattr(self, '_stop_timeline_thumb_batch'):
            self._stop_timeline_thumb_batch()
        if hasattr(self, '_stop_library_scan'):
            self._stop_library_scan()
        if hasattr(self, '_stop_rendered_scan'):
            self._stop_rendered_scan()
        if hasattr(self, '_stop_clip_poster_backfill'):
            self._stop_clip_poster_backfill()
        if hasattr(self, '_stop_screenshots_cache_prefetch'):
            self._stop_screenshots_cache_prefetch()
        if hasattr(self, '_stop_rendered_poster_backfill'):
            self._stop_rendered_poster_backfill()
        if hasattr(self, 'custom_timeline') and hasattr(self.custom_timeline, 'canvas'):
            sniper = getattr(self.custom_timeline.canvas, 'sniper', None)
            if sniper:
                sniper.kill_worker()
        card_hover_preview = getattr(self, '_card_hover_preview', None)
        if card_hover_preview is not None:
            card_hover_preview.shutdown()
            self._card_hover_preview = None
                
        # 2. Killing the frozen FFmpeg
        try:

            current_process = psutil.Process()
            # We are looking for all child processes launched by our program.
            children = current_process.children(recursive=True)
            for child in children:
                # If the process is named ffmpeg or ffprobe, terminate it.
                if "ffmpeg" in child.name().lower() or "ffprobe" in child.name().lower():
                    try:
                        from steempeg.infra.process import kill_process_tree

                        kill_process_tree(child.pid, label=child.name())
                        print(f"Zombie proccess killed: {child.name()}")
                    except Exception:
                        pass
        except Exception as e:
            print(f"⚠️ Error with killing zombie pcorsalfgn: {e}")

        if hasattr(self, "_persist_render_queue"):
            self._persist_render_queue()

        # Shared panel snapshot so Desktop ↔ Portable see the same Export state.
        try:
            from steempeg.ui.portable.sheets import persist_render_settings

            persist_render_settings(self)
        except Exception:
            pass

        if hasattr(self, "_library_ui_persist_ready"):
            self._library_ui_persist_ready = True
        if hasattr(self, "_persist_library_ui_state"):
            self._persist_library_ui_state()
        if hasattr(self, "_flush_live_interface_scale_save"):
            self._flush_live_interface_scale_save()

        if hasattr(self.ui, "main_splitter"):
            self.save_layout_setting("main_splitter_sizes", self.ui.main_splitter.sizes())
        if hasattr(self, "right_h_splitter"):
            open_w = 0
            if hasattr(self, "_queue_pane_width"):
                open_w = int(self._queue_pane_width())
            else:
                sizes = self.right_h_splitter.sizes()
                if len(sizes) >= 2:
                    open_w = int(sizes[1])
            if open_w > 48:
                self.save_layout_setting("queue_panel_width", open_w)
            self.save_layout_setting("queue_panel_open", open_w > 48)
        # Desktop player↔settings dock — never write Like a Portable glue heights.
        if hasattr(self, "main_v_splitter"):
            portable_like = False
            if hasattr(self, "_desktop_render_layout_is_portable_like"):
                try:
                    portable_like = bool(self._desktop_render_layout_is_portable_like())
                except Exception:
                    portable_like = False
            if portable_like:
                pre = getattr(self, "_pre_portable_like_v_sizes", None)
                if pre and len(pre) >= 2 and int(pre[1]) > 80:
                    self.save_layout_setting(
                        "main_v_splitter_sizes", [int(pre[0]), int(pre[1])]
                    )
            elif hasattr(self, "_persist_desktop_main_v_splitter_sizes"):
                self._persist_desktop_main_v_splitter_sizes()

        event.accept()

    
    
    def on_app_exit(self):
        """ Global Intercept: Triggers when the entire program closes. """
        self._is_closing = True
        workspace = getattr(self, "_workspace_session", None)
        if workspace is not None:
            workspace.close()
        if hasattr(self, "_library_ui_persist_ready"):
            self._library_ui_persist_ready = True
        if hasattr(self, "_persist_library_ui_state"):
            self._persist_library_ui_state()
        if hasattr(self, "_flush_live_interface_scale_save"):
            self._flush_live_interface_scale_save()
        print("CLEANING BEFORE CLOSING...")
        if hasattr(self, '_stop_timeline_thumb_batch'):
            self._stop_timeline_thumb_batch()
        # Switching clips cancels batches asynchronously. At aboutToQuit Qt
        # can destroy even the threads retained from earlier switches. Join
        # them here, including the one already cancelled by closeEvent.
        for thread in tuple(getattr(self, "_dying_thumb_threads", ())):
            thread.wait()
        if hasattr(self, 'custom_timeline') and hasattr(self.custom_timeline, 'canvas'):
            sniper = getattr(self.custom_timeline.canvas, 'sniper', None)
            if sniper:
                sniper.kill_worker()
        card_hover_preview = getattr(self, '_card_hover_preview', None)
        if card_hover_preview is not None:
            card_hover_preview.shutdown()
            self._card_hover_preview = None
        if hasattr(self, 'player') and self.player:
            try:
                self.player.command('stop')
                self.player.terminate()
            except: pass
            
        # Killing all zombie FFmpeg child processes
        try:

            current_process = psutil.Process()
            children = current_process.children(recursive=True)
            for child in children:
                if "ffmpeg" in child.name().lower() or "ffprobe" in child.name().lower():
                    try:
                        from steempeg.infra.process import kill_process_tree

                        kill_process_tree(child.pid, label=child.name())
                        print(f"Killed FFmpeg after exit: {child.name()}")
                    except Exception:
                        pass
        except: pass
    
    def _about_icon_row(self, icon_file, html_text):
        """A crisp icon + clickable rich-text label, laid out in one row."""
        row = QHBoxLayout()
        row.setSpacing(8)
        row.setContentsMargins(0, 0, 0, 0)

        icon = QLabel()
        pix = _crisp_icon(get_resource_path(icon_file), 18)
        if not pix.isNull():
            icon.setPixmap(pix)
        icon.setFixedWidth(20)
        icon.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(icon)

        text = QLabel(html_text)
        text.setObjectName("AboutText")
        text.setOpenExternalLinks(True)
        text.setTextInteractionFlags(Qt.TextBrowserInteraction)
        row.addWidget(text, 1)
        return row

    def _about_powered_badge(
        self,
        icon_file: str,
        name: str,
        url: str,
        *,
        size: int = 64,
        plate: QColor | None = None,
        ring: QColor | None = None,
        ring_pair: tuple[QColor, QColor] | None = None,
        ring_split_deg: float = 45.0,
        ring_width: float = 2.5,
        content_scale: float = 1.0,
    ) -> QWidget:
        """Circular project logo + caption under it (clickable)."""
        from PySide6.QtGui import QFont, QFontMetrics
        from PySide6.QtWidgets import QSizePolicy

        cell = QWidget()
        cell.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # Clip so a QSS-undersized caption cannot paint into the disc / hairline.
        cell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QVBoxLayout(cell)
        # Top-align icon+caption so Linux HBox VCenter cannot squash them together.
        lay.setContentsMargins(4, 0, 4, 0)
        lay.setSpacing(0)
        lay.setAlignment(
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
        )

        icon = _AboutLinkLabel(url)
        pix = _round_pixmap(
            get_resource_path(icon_file),
            int(size),
            plate=plate,
            ring=ring,
            ring_pair=ring_pair,
            ring_split_deg=ring_split_deg,
            ring_width=ring_width,
            content_scale=content_scale,
        )
        if not pix.isNull():
            icon.setPixmap(pix)
        icon.setFixedSize(int(size), int(size))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setToolTip(url)
        icon.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        caption = _AboutLinkLabel(url)
        caption.setObjectName("AboutPoweredName")
        caption.setText(name)
        caption.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        # Pin metrics in code — Linux QSS font-size alone under-sizes the widget
        # and paints the name into the disc (Windows is fine without this).
        cap_font = QFont(caption.font())
        cap_font.setPixelSize(11)
        cap_font.setBold(True)
        caption.setFont(cap_font)
        fm = QFontMetrics(cap_font)
        # Linux needs a real gap under the disc; Windows stays tighter.
        gap = 12 if sys.platform != "win32" else 8
        cap_h = max(fm.height() + (10 if sys.platform != "win32" else 4), 20)
        caption.setFixedHeight(cap_h)
        caption.setMinimumWidth(max(int(size), fm.horizontalAdvance(name) + 12))

        lay.addWidget(icon, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(gap)
        lay.addWidget(caption, 0, Qt.AlignmentFlag.AlignHCenter)
        cell_h = int(size) + gap + cap_h + 4
        cell.setFixedHeight(cell_h)
        cell.setMinimumWidth(max(int(size) + 8, caption.minimumWidth()))
        return cell

    @staticmethod
    def _about_powered_amp(*, icon_size: int = 68) -> QWidget:
        """``&`` centered on the disc row only (not the caption band)."""
        wrap = QWidget()
        wrap.setFixedHeight(int(icon_size))
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addStretch(1)
        amp = QLabel("&")
        amp.setObjectName("AboutAmp")
        amp.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(amp, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(1)
        return wrap

    @staticmethod
    def _about_hairline() -> QFrame:
        line = QFrame()
        line.setObjectName("AboutHairline")
        line.setFrameShape(QFrame.Shape.NoFrame)
        line.setFixedHeight(1)
        return line

    def show_settings_dialog(self):
        """App-wide Settings (library footer) — updates, shell, notify, hints, performance."""
        from steempeg.ui.settings_dialog import show_settings_dialog

        show_settings_dialog(self)
        # In case settings changed while dialog was open, re-evaluate Dev button gate.
        if hasattr(self, "_refresh_dev_button_visibility"):
            self._refresh_dev_button_visibility()

    def show_dev_dialog(self):
        """Developer Tools dialog (hidden unless dev_mode is enabled)."""
        from steempeg.ui.dev_mode_dialog import DevModeDialog

        dlg = DevModeDialog(self.cache_dir, parent=getattr(self, "ui", None))
        dlg.exec()

    def _sync_title_bar_kofi(self, hidden: bool) -> None:
        title_bar = getattr(self.ui, "title_bar", None)
        button = getattr(title_bar, "btn_title_kofi", None)
        if button is not None:
            button.setVisible(not hidden)
            title_bar.clear_shell_tool_hover()

    def show_kofi_dialog(self):
        """Title-bar tip jar — Donate Me card with Ko-fi link."""
        from steempeg.ui.kofi_dialog import show_kofi_dialog
        from steempeg.ui.settings_prefs import load_hide_kofi

        if load_hide_kofi(self.load_user_settings()):
            return
        try:
            show_kofi_dialog(parent=getattr(self, "ui", None))
        finally:
            tb = getattr(getattr(self, "ui", None), "title_bar", None)
            if tb is not None and hasattr(tb, "clear_shell_tool_hover"):
                tb.clear_shell_tool_hover()

    def open_kofi_link(self):
        """Open the Ko-fi URL directly in the default browser (used by About)."""
        import webbrowser

        from steempeg.services.kofi_remote import resolve_kofi_url
        from steempeg.ui.settings_prefs import load_hide_kofi

        if load_hide_kofi(self.load_user_settings()):
            return
        webbrowser.open(resolve_kofi_url())

    def open_github_issues_link(self):
        """Open GitHub Issues in the default browser (used by About)."""
        import webbrowser

        from steempeg.infra.reports import GITHUB_ISSUES_URL

        webbrowser.open(GITHUB_ISSUES_URL)

    def show_marker_settings(self):
        """Marker classes / CS2 pack / per-ID icon overrides."""
        from steempeg.ui.marker_settings_dialog import show_marker_settings_dialog

        show_marker_settings_dialog(self)

    def show_trim_advanced(self):
        """Open the non-modal Trim Advanced Multi-Trim manager."""
        from steempeg.ui.trim_advanced_dialog import show_trim_advanced_dialog

        show_trim_advanced_dialog(self)

    @staticmethod
    def _seal_linux_about_dialog(dialog) -> None:
        """Size About labels to the stylesheet font, then fit the dialog to that.

        On Linux, QSS ``font-size`` paints taller than the layout box. A short
        fixed dialog then drops the logo onto the title and the hairline onto
        FFmpeg / PyAV / MPV. Pin each single-line label, then lock the window
        to the real size hint so nothing is compressed.
        """
        if sys.platform == "win32":
            return
        from PySide6.QtGui import QFontMetrics
        from PySide6.QtWidgets import QLabel

        dialog.ensurePolished()
        single = {
            "AboutTitle",
            "AboutDim",
            "AboutPoweredName",
            "AboutSectionLabel",
            "AboutThanksHeart",
            "AboutAmp",
        }
        for label in dialog.findChildren(QLabel):
            name = label.objectName()
            if name == "AboutDisclaimer":
                label.ensurePolished()
                fm = QFontMetrics(label.font())
                label.setMinimumHeight(fm.lineSpacing() * 2 + 10)
                continue
            if name not in single:
                continue
            label.ensurePolished()
            fm = QFontMetrics(label.font())
            extra = 12 if name == "AboutTitle" else 8
            label.setFixedHeight(fm.height() + extra)

        for caption in dialog.findChildren(QLabel, "AboutPoweredName"):
            cell = caption.parentWidget()
            lay = cell.layout() if cell is not None else None
            if lay is None:
                continue
            cell.setMinimumHeight(0)
            cell.setMaximumHeight(16777215)
            lay.invalidate()
            lay.activate()
            cell.setFixedHeight(max(lay.sizeHint().height(), caption.height() + 68))

        root = dialog.layout()
        if root is not None:
            root.activate()
        hint = dialog.sizeHint()
        dialog.setFixedSize(max(dialog.width(), hint.width()), hint.height())

    def show_about_dialog(self):
        """Frameless About dialog — centered logo + developer / powered-by layout."""
        if getattr(self, '_about_is_open', False):
            return  # Block if already open
        self._about_is_open = True
        opened_at = time.perf_counter()

        from steempeg.ui import ui_theme as ut
        from steempeg.ui.settings_prefs import load_hide_kofi, resolve_steempeg_pro

        settings = {}
        if hasattr(self, "load_user_settings"):
            try:
                settings = self.load_user_settings() or {}
            except Exception:
                settings = {}
        about_pro = bool(resolve_steempeg_pro(settings))

        link = ut.about_dialog_link_style(pro=about_pro)
        muted = ut.about_dialog_muted_span_color()

        dialog = QDialog(self.ui)
        dialog.setObjectName("SteempegAboutDialog")
        dialog.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        # Make the window itself transparent so only the stylesheet's rounded rect is
        # painted; otherwise the square window background pokes out past the 8px radius.
        dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        from steempeg.ui.ui_density import scaled_dialog_size

        # Share the Windows layout and density on all desktop platforms.
        if getattr(self, "_portable_shell", False):
            shell_w = int(self.ui.width() or 0)
            if shell_w <= 1600:
                about_w, about_h = 560, 640
            else:
                about_w, about_h = scaled_dialog_size(540, 620, parent=self.ui)
        else:
            about_w, about_h = scaled_dialog_size(520, 600, parent=self.ui)
        dialog.setFixedSize(about_w, about_h)
        dialog.setStyleSheet(ut.about_dialog_stylesheet(pro=about_pro))

        shell_layout = QVBoxLayout(dialog)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        card = QWidget(dialog)
        card.setObjectName("AboutCard")
        # Required on WA_TranslucentBackground shells — without this the card
        # may not paint / hit-test, so clicks fall through to the main window
        # (stuck press cursor, Phibe egg never toggles).
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        shell_layout.addWidget(card)

        content = QVBoxLayout(card)
        content.setContentsMargins(28, 28, 28, 22)
        content.setSpacing(10)
        t_shell = time.perf_counter()

        # --- Centered brand ---
        logo_row = QHBoxLayout()
        logo_row.addStretch(1)
        logo_normal = _crisp_icon(themed_asset_path("logo.png"), 110, dpr=1.0)
        logo_egg = _crisp_icon(get_resource_path("phibechipeegg.png"), 110, dpr=1.0)
        logo_label = _AboutEggLogo(logo_normal, logo_egg)
        logo_row.addWidget(logo_label)
        logo_row.addStretch(1)
        content.addLayout(logo_row)

        # Title + optional PRO chip (same placement as the window title bar).
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addStretch(1)
        title = QLabel("Steempeg")
        title.setObjectName("AboutTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        title_row.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        if about_pro:
            from steempeg.ui.widgets.pro_badge import ProBadge

            about_pro_badge = ProBadge(size="splash", parent=card)
            title_row.addWidget(about_pro_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch(1)
        content.addLayout(title_row)

        from steempeg.infra.client_info import client_platform
        from steempeg.ui.client_info_dialog import show_client_info_dialog
        from steempeg.ui.icon_assets import info_icon, load_icon, load_pixmap
        from steempeg.ui.icon_utils import app_logo_pixmap, apply_square_icon

        plat = client_platform()
        build_row = QHBoxLayout()
        build_row.setSpacing(5)
        build_row.addStretch(1)

        build_prefix = QLabel("Build:")
        build_prefix.setObjectName("AboutDim")
        build_row.addWidget(build_prefix, 0, Qt.AlignmentFlag.AlignVCenter)

        brand_pix = app_logo_pixmap(14, dpr=dialog.devicePixelRatioF())
        if brand_pix is not None and not brand_pix.isNull():
            brand_lbl = QLabel()
            brand_lbl.setScaledContents(False)
            brand_lbl.setFixedSize(16, 16)
            brand_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            brand_lbl.setPixmap(brand_pix)
            brand_lbl.setStyleSheet("background: transparent; border: none;")
            build_row.addWidget(brand_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        build_ver = QLabel(f"v{APP_VERSION_STR} on")
        build_ver.setObjectName("AboutDim")
        build_row.addWidget(build_ver, 0, Qt.AlignmentFlag.AlignVCenter)

        if plat.icon_asset:
            plat_pix = load_pixmap(plat.icon_asset, 14)
            if not plat_pix.isNull():
                plat_lbl = QLabel()
                apply_square_icon(plat_lbl, plat_pix, 14)
                plat_lbl.setToolTip(plat.label)
                plat_lbl.setStyleSheet("background: transparent; border: none;")
                build_row.addWidget(plat_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        plat_name = QLabel(plat.label)
        plat_name.setObjectName("AboutDim")
        build_row.addWidget(plat_name, 0, Qt.AlignmentFlag.AlignVCenter)

        btn_client_info = QPushButton()
        btn_client_info.setIcon(info_icon(14))
        btn_client_info.setIconSize(QSize(14, 14))
        btn_client_info.setFixedSize(20, 20)
        btn_client_info.setFlat(True)
        btn_client_info.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn_client_info.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_client_info.setToolTip("Client Information")
        btn_client_info.setStyleSheet(
            "QPushButton { background: transparent; border: none; "
            "border-radius: 10px; padding: 0; } "
            "QPushButton:hover { background: rgba(255, 255, 255, 28); }"
        )
        btn_client_info.clicked.connect(
            lambda: show_client_info_dialog(dialog, mpv_version=self._client_info_mpv_version())
        )
        build_row.addWidget(btn_client_info, 0, Qt.AlignmentFlag.AlignVCenter)
        build_row.addStretch(1)
        content.addLayout(build_row)

        desc = QLabel(
            "A smart, elegant, and fast hardware-accelerated video renderer "
            "for Steam Clips."
        )
        desc.setObjectName("AboutText")
        desc.setWordWrap(True)
        desc.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        content.addWidget(desc)

        content.addSpacing(10)
        t_header = time.perf_counter()

        # --- Developer + links: match description column width ---
        mid_wrap = QWidget()
        mid_wrap_lay = QHBoxLayout(mid_wrap)
        mid_wrap_lay.setContentsMargins(18, 0, 18, 0)
        mid_wrap_lay.setSpacing(0)

        mid = QHBoxLayout()
        mid.setSpacing(12)

        dev_col = QVBoxLayout()
        dev_col.setSpacing(8)
        dev_head = QLabel("Developer")
        dev_head.setObjectName("AboutSectionLabel")
        dev_col.addWidget(dev_head)

        class _ClickableProfileWidget(QWidget):
            def __init__(self, url: str, parent: QWidget | None = None) -> None:
                super().__init__(parent)
                self._url = url
                self.setObjectName("AboutDevProfile")
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                self.setToolTip(url)
                self.setStyleSheet("QWidget#AboutDevProfile { background: transparent; }")

            def mouseReleaseEvent(self, event) -> None:  # noqa: N802
                if (
                    event.button() == Qt.MouseButton.LeftButton
                    and self.rect().contains(event.position().toPoint())
                ):
                    import webbrowser

                    webbrowser.open(self._url)
                    event.accept()
                    return
                super().mouseReleaseEvent(event)

        dev_profile = _ClickableProfileWidget("https://github.com/applejuicy23")
        dev_row = QHBoxLayout(dev_profile)
        dev_row.setContentsMargins(0, 0, 0, 0)
        dev_row.setSpacing(10)
        avatar = QLabel()
        av_pix = _round_pixmap(get_resource_path("applejuicy23.png"), 48)
        if not av_pix.isNull():
            avatar.setPixmap(av_pix)
        avatar.setFixedSize(48, 48)
        avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        avatar.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        dev_row.addWidget(avatar)

        dev = QLabel(
            f'<b>Emily</b> 🎀<br>'
            f'<span style="color:{muted};">@applejuicy23</span>'
        )
        dev.setObjectName("AboutText")
        dev.setTextFormat(Qt.TextFormat.RichText)
        dev.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        dev_row.addWidget(dev, 1)
        dev_col.addWidget(dev_profile)
        mid.addLayout(dev_col, 1)

        links_col = QVBoxLayout()
        links_col.setSpacing(8)
        links_head = QLabel("Links")
        links_head.setObjectName("AboutSectionLabel")
        links_col.addWidget(links_head)
        links_col.addLayout(self._about_icon_row(
            "github.jpg",
            f'<b>GitHub:</b> <a href="https://github.com/applejuicy23/steempeg" '
            f'style="{link}">applejuicy23/steempeg</a>',
        ))
        links_col.addLayout(self._about_icon_row(
            "steam.png",
            f'<b>Steam:</b> <a href="https://steamcommunity.com/id/applejuicy23/" '
            f'style="{link}">applejuicy23</a>',
        ))
        links_col.addStretch(1)
        mid.addLayout(links_col, 1)
        mid_wrap_lay.addLayout(mid)
        content.addWidget(mid_wrap)

        content.addSpacing(8)

        # --- Powered by ♥ (thanks lives on the heart tooltip/click) ---
        powered_head_row = QHBoxLayout()
        powered_head_row.setSpacing(6)
        powered_head_row.addStretch(1)
        powered_head = QLabel("Powered by")
        powered_head.setObjectName("AboutSectionLabel")
        powered_head_row.addWidget(powered_head)
        powered_heart = _AboutThanksHeart()
        powered_head_row.addWidget(powered_heart)
        powered_head_row.addStretch(1)
        content.addLayout(powered_head_row)

        powered_row = QHBoxLayout()
        powered_row.setSpacing(6)
        powered_row.setAlignment(Qt.AlignmentFlag.AlignTop)
        powered_row.addStretch(1)
        powered_row.addWidget(self._about_powered_badge(
            "ffmpeg.png",
            "FFmpeg",
            "https://github.com/FFmpeg/FFmpeg",
            size=68,
            # Dark disc like PyAV; thin green rim; mark slightly inset.
            plate=QColor("#121317"),
            ring=QColor("#2f9a35"),
            ring_width=1.25,
            content_scale=0.72,
        ))
        powered_row.addWidget(self._about_powered_amp(icon_size=68))
        powered_row.addWidget(self._about_powered_badge(
            "pyav.png",
            "PyAV",
            "https://github.com/PyAV-Org/PyAV",
            size=68,
            plate=QColor("#121317"),
            # Blue NW / yellow SE — split along the logo's \ diagonal (~45°).
            ring_pair=(QColor("#4A84C4"), QColor("#E4B53A")),
            ring_split_deg=45.0,
            ring_width=1.25,
            content_scale=0.72,
        ))
        powered_row.addWidget(self._about_powered_amp(icon_size=68))
        powered_row.addWidget(self._about_powered_badge(
            "mpv.png",
            "MPV",
            "https://github.com/mpv-player/mpv",
            size=68,
            plate=QColor("#121317"),
            ring=QColor("#8B3DB8"),
            ring_width=1.25,
            content_scale=0.72,
        ))
        powered_row.addStretch(1)
        content.addLayout(powered_row)

        # Hairline under the three logos + captions (not through the names).
        hair_wrap = QHBoxLayout()
        hair_wrap.setContentsMargins(36, 8, 36, 2)
        hair_wrap.addWidget(self._about_hairline())
        content.addLayout(hair_wrap)

        # Keep the old "Special thanks…" band as empty air (text lives on ♥).
        content.addSpacing(36)
        content.addStretch(1)

        # Buttons above the Valve disclaimer (cleaner hierarchy).
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.addStretch(1)
        btn_issues = QPushButton(" GitHub Issues")
        btn_issues.setObjectName("AboutGithubIssuesBtn")
        btn_issues.setIcon(load_icon("github.jpg", 16))
        btn_issues.setIconSize(QSize(16, 16))
        btn_issues.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_issues.setToolTip("Open GitHub Issues to report a bug or request a feature")
        btn_issues.clicked.connect(self.open_github_issues_link)

        btn_close = QPushButton("Close")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(dialog.accept)
        btn_row.addWidget(btn_issues)
        if not load_hide_kofi(settings):
            from steempeg.ui.kofi_dialog import KofiSupportButton

            btn_kofi = KofiSupportButton("Support", 16)
            btn_kofi.setObjectName("AboutKofiBtn")
            btn_kofi.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_kofi.clicked.connect(self.open_kofi_link)
            btn_row.addWidget(btn_kofi)
        btn_row.addWidget(btn_close)
        btn_row.addStretch(1)
        content.addLayout(btn_row)

        content.addSpacing(8)

        disclaimer = QLabel(
            "Steempeg is an unofficial, community-created tool.\n"
            "Not affiliated with, associated with, authorized, or endorsed by "
            "Valve Corporation or Steam."
        )
        disclaimer.setObjectName("AboutDisclaimer")
        disclaimer.setWordWrap(True)
        disclaimer.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        content.addWidget(disclaimer)

        def apply_ui_theme_chrome() -> None:
            """Live-retint if Settings switches theme while About is open."""
            try:
                live_pro = bool(
                    resolve_steempeg_pro(
                        self.load_user_settings()
                        if hasattr(self, "load_user_settings")
                        else None
                    )
                )
            except Exception:
                live_pro = about_pro
            dialog.setStyleSheet(ut.about_dialog_stylesheet(pro=live_pro))
            new_muted = ut.about_dialog_muted_span_color()
            new_link = ut.about_dialog_link_style(pro=live_pro)
            dev.setText(
                f'<b>Emily</b> 🎀<br>'
                f'<span style="color:{new_muted};">@applejuicy23</span>'
            )
            # Rebuild link rows so accent color matches the active theme.
            while links_col.count():
                item = links_col.takeAt(0)
                if item.layout() is not None:
                    nested = item.layout()
                    while nested.count():
                        child = nested.takeAt(0)
                        w = child.widget()
                        if w is not None:
                            w.deleteLater()
                w = item.widget()
                if w is not None:
                    w.deleteLater()
            links_head = QLabel("Links")
            links_head.setObjectName("AboutSectionLabel")
            links_col.addWidget(links_head)
            links_col.addLayout(self._about_icon_row(
                "github.jpg",
                f'<b>GitHub:</b> <a href="https://github.com/applejuicy23/steempeg" '
                f'style="{new_link}">applejuicy23/steempeg</a>',
            ))
            links_col.addLayout(self._about_icon_row(
                "steam.png",
                f'<b>Steam:</b> <a href="https://steamcommunity.com/id/applejuicy23/" '
                f'style="{new_link}">applejuicy23</a>',
            ))
            links_col.addStretch(1)
            dialog.ensurePolished()

        dialog.apply_ui_theme_chrome = apply_ui_theme_chrome  # type: ignore[attr-defined]
        t_body = time.perf_counter()
        dialog.ensurePolished()
        # Font metrics differ between rasterizers. Keep the shared layout, but
        # never compress its labels below their actual minimum height.
        dialog.layout().activate()
        dialog.setFixedHeight(max(about_h, dialog.minimumSizeHint().height()))
        t_polish = time.perf_counter()
        dialog._live_scale_keep_centered = True
        from steempeg.ui.widgets.dialog_chrome import center_dialog_on_host

        center_dialog_on_host(dialog, self.ui)
        t_center = time.perf_counter()
        build_ms = (t_center - opened_at) * 1000.0
        logging.info(
            "About opening: build_ms=%.1f "
            "(shell=%.1f header=%.1f body=%.1f polish=%.1f center=%.1f)",
            build_ms,
            (t_shell - opened_at) * 1000.0,
            (t_header - t_shell) * 1000.0,
            (t_body - t_header) * 1000.0,
            (t_polish - t_body) * 1000.0,
            (t_center - t_polish) * 1000.0,
        )
        QTimer.singleShot(
            0,
            dialog,
            lambda t0=opened_at: logging.info(
                "About ready: first_ui_turn_ms=%.1f",
                (time.perf_counter() - t0) * 1000.0,
            ),
        )

        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
            self._about_is_open = False  # Release the lock when closed
            tb = getattr(getattr(self, "ui", None), "title_bar", None)
            if tb is not None and hasattr(tb, "clear_shell_tool_hover"):
                tb.clear_shell_tool_hover()
            else:
                # Desktop footer About path may have no title-bar shell tools.
                app = QApplication.instance()
                if app is not None:
                    while app.overrideCursor() is not None:
                        app.restoreOverrideCursor()
                    try:
                        app.setOverrideCursor(Qt.CursorShape.ArrowCursor)
                        app.restoreOverrideCursor()
                    except RuntimeError:
                        pass
                ui = getattr(self, "ui", None)
                if ui is not None:
                    try:
                        ui.unsetCursor()
                    except RuntimeError:
                        pass
                    from PySide6.QtGui import QCursor

                    try:
                        QCursor.setPos(QCursor.pos())
                    except RuntimeError:
                        pass

    def _client_info_mpv_version(self) -> str:
        """Read loaded libmpv version string cleanly for Client Information."""
        try:
            player = getattr(self, "player", None)
            return str(getattr(player, "mpv_version", "") or "")
        except Exception:
            return ""


    def setup_logs_menu(self):
        """Attach a styled Logs dropdown to btn_logs."""
        if not hasattr(self.ui, 'btn_logs'):
            return
        from steempeg.ui import ui_theme as ut

        menu = QMenu(self.ui)
        menu.setStyleSheet(ut.logs_menu_stylesheet())

        action_app = menu.addAction("📄  App + FFmpeg logs")
        action_mpv = menu.addAction("🎬  MPV + PyAV log")
        action_folder = menu.addAction("📂  Open logs folder")
        menu.addSeparator()
        action_clear_logs = menu.addAction("🧹  Clear old logs…")
        action_clear_cache = menu.addAction("🗑️  Clear cache…")

        action_app.triggered.connect(self.open_current_log)
        action_mpv.triggered.connect(self.open_mpv_log)
        action_folder.triggered.connect(self.open_logs_folder)
        action_clear_logs.triggered.connect(self.confirm_clear_logs)
        action_clear_cache.triggered.connect(self.confirm_clear_cache)

        self.ui.btn_logs.setMenu(menu)
        self._logs_menu = menu

    def refresh_logs_menu_chrome(self) -> None:
        """Re-tint Logs ▾ popup when UI theme switches."""
        from steempeg.ui import ui_theme as ut

        menu = getattr(self, "_logs_menu", None)
        if menu is None and hasattr(self.ui, "btn_logs"):
            menu = self.ui.btn_logs.menu()
        if menu is not None:
            menu.setStyleSheet(ut.logs_menu_stylesheet())
            self._logs_menu = menu

    def show_report_dialog(self):
        from steempeg.ui.report_dialog import show_report_dialog
        show_report_dialog(self)

    def open_logs_folder(self):
        if hasattr(self, 'logs_dir'):
            paths.open_in_file_manager(self.logs_dir)

    def open_current_log(self):
        path = getattr(self, 'current_log_file', None)
        if path and os.path.exists(path):
            paths.open_in_file_manager(path)
            logging.info("Opened app log: %s", path)
        else:
            steempeg_warning(self.ui, "Logs", "App log file not found for this session.")

    def open_mpv_log(self):
        path = getattr(self, 'current_mpv_log_file', None)
        if path and os.path.exists(path):
            paths.open_in_file_manager(path)
            logging.info("Opened MPV + PyAV log: %s", path)
        else:
            steempeg_warning(self.ui, "Logs", "MPV + PyAV log file not found for this session.")

    def confirm_clear_logs(self):
        logs_dir = getattr(self, 'logs_dir', None)
        if not logs_dir or not os.path.isdir(logs_dir):
            return
        count, size = log_util.logs_folder_stats(logs_dir)
        if count == 0:
            steempeg_information(self.ui, "Clear logs", "The logs folder is already empty.")
            return
        if not steempeg_question(
            self.ui,
            "Clear old logs",
            f"Delete old log files in:\n{logs_dir}\n\n"
            f"Currently {count} file(s), {log_util.format_bytes(size)}.\n\n"
            "Logs from this session will be kept.",
        ):
            return
        keep = [
            getattr(self, 'current_log_file', None),
            getattr(self, 'current_mpv_log_file', None),
        ]
        removed, freed = log_util.clear_log_files(logs_dir, keep_paths=keep)
        logging.info("User cleared logs: removed %d file(s), freed %s", removed, log_util.format_bytes(freed))
        steempeg_information(
            self.ui,
            "Clear logs",
            f"Removed {removed} log file(s) ({log_util.format_bytes(freed)} freed).",
        )

    def confirm_clear_cache(self):
        cache_dir = getattr(self, 'cache_dir', None)
        if not cache_dir or not os.path.isdir(cache_dir):
            return
        count, size = log_util.cache_folder_stats(cache_dir)
        if count == 0:
            steempeg_information(self.ui, "Clear cache", "The cache folder is already empty.")
            return
        if not steempeg_question(
            self.ui,
            "Clear cache",
            f"Delete everything in:\n{cache_dir}\n\n"
            f"{count} item(s), {log_util.format_bytes(size)}.\n\n"
            "Game icons, settings, and the saved render queue will be removed. "
            "They will be rebuilt on the next library scan.",
        ):
            return
        removed, freed = log_util.clear_directory_contents(cache_dir)
        os.makedirs(cache_dir, exist_ok=True)
        if hasattr(self, 'game_names_cache'):
            self.game_names_cache = {}
        if hasattr(self, 'game_icons_cache'):
            self.game_icons_cache = {}
        logging.info("User cleared cache: removed %d item(s), freed %s", removed, log_util.format_bytes(freed))
        steempeg_information(
            self.ui,
            "Clear cache",
            f"Removed {removed} item(s) ({log_util.format_bytes(freed)} freed).",
        )
