"""The video surface that libmpv renders into.

MPVWrapper owns the child window the mpv player attaches to, draws an optional
highlight border and keeps the video centered at 16:9.

Geometry follows the Windows formula: synchronous update_geometry on resize /
move / show and on splitterMoved, with an early-out when the video rect is
unchanged.

Trim border:
  * Windows — drawn by mpv itself (``ui/player/mpv_osd.py``); anything Qt
    puts next to the embed HWND lags behind it while a splitter is dragged.
  * Linux — painted in ``paintEvent`` on this (non-native) wrapper. Sibling
    QWidgets next to a wid= X11 surface bring back the splitter tear.

On Linux, native embed is opt-in via ``prepare_native_embed()`` (called right
before ``winId()``) so startup does not create X11 children under NVIDIA.
"""
from __future__ import annotations

import logging
import os
import sys
import time
from contextlib import contextmanager

from PySide6.QtCore import QPoint, QRect, Qt, QEvent, QObject, QTimer
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QWidget

_FS_TRACE = os.environ.get("STEEMPEG_FS_TRACE") == "1"


class _EmbedVisibilityTrace(QObject):
    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.Show, QEvent.Type.Hide,
                            QEvent.Type.ParentChange, QEvent.Type.WinIdChange):
            import traceback

            logging.debug("[embed-visibility] Qt surface event=%s visible=%s hidden=%s "
                          "geometry=%s caller=%s", event.type().name,
                          obj.isVisible(), obj.isHidden(), obj.geometry().getRect(),
                          " | ".join(line.strip() for line in traceback.format_stack(limit=9)))
        return False


class MPVWrapper(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.aspect_frame = self

        self._is_border_active = False
        self._border_ring = None  # (x, y, total_w, total_h, b, video_h) for Linux paint
        self._transition_frozen = False
        self._live_scale_frame: QImage | None = None
        self._live_scale_frame_rect: QRect | None = None
        self._surface_hidden_for_transition: bool = False
        self._transition_frame_gen: int = 0
        # Windows: native child from the start. Linux: plain Qt until embed.
        self._native_embed = sys.platform == "win32"

        self.mpv_screen = QWidget(self)
        if sys.platform != "win32":
            self._visibility_trace = _EmbedVisibilityTrace(self)
            self.mpv_screen.installEventFilter(self._visibility_trace)
        if self._native_embed:
            self._apply_native_attrs(self.mpv_screen, for_video=True)
        else:
            # Placeholder until prepare_native_embed() / external mpv window.
            self.mpv_screen.setStyleSheet("background-color: #0a0a0a;")

        self.setStyleSheet("background-color: transparent;")

    @staticmethod
    def _apply_native_attrs(widget: QWidget, *, for_video: bool) -> None:
        # WA_NativeWindow can create the handle immediately on a shown widget.
        # Block Qt from creating native ancestors before that happens.
        widget.setAttribute(Qt.WA_DontCreateNativeAncestors)
        widget.setAttribute(Qt.WA_NativeWindow)
        if for_video:
            widget.setAttribute(Qt.WA_OpaquePaintEvent)
            widget.setAttribute(Qt.WA_NoSystemBackground)

    def prepare_native_embed(self) -> None:
        """Enable a wid=-safe native video child on Linux right before creating libmpv."""
        if self._native_embed:
            return
        self._native_embed = True
        self.mpv_screen.setStyleSheet("")
        self._apply_native_attrs(self.mpv_screen, for_video=True)

    def setStyleSheet(self, style):
        if sys.platform == "win32":
            super().setStyleSheet("background-color: transparent;")
            return
        if "#ffcc00" in style:
            self.set_border_active(True)
        elif "transparent" in style or "none" in style:
            self.set_border_active(False)
        super().setStyleSheet("background-color: transparent;")

    def paintEvent(self, event):
        super().paintEvent(event)
        frame = self._live_scale_frame
        if frame is not None and not frame.isNull():
            target = (
                self._live_scale_frame_rect
                if (
                    self._live_scale_frame_rect is not None
                    and not self._live_scale_frame_rect.isEmpty()
                )
                else self.mpv_screen.geometry()
            )
            if not target.isEmpty():
                painter = QPainter(self)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawImage(target, frame)
                painter.end()
        if sys.platform == "win32":
            return
        if not self._is_border_active or self._transition_frozen:
            return
        ring = getattr(self, "_border_ring", None)
        if not ring:
            return
        x, y, total_w, total_h, b, video_h = ring
        painter = QPainter(self)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#ffcc00"))
        painter.drawRect(x, y, total_w, b)
        painter.drawRect(x, y + total_h - b, total_w, b)
        painter.drawRect(x, y + b, b, video_h)
        painter.drawRect(x + total_w - b, y + b, b, video_h)

    def _park_mpv_screen(self):
        """Hide the native embed so it cannot punch through stacked siblings.

        QStackedLayout only toggles Qt visibility; a WA_NativeWindow child that
        is shown() during a resize (e.g. entering immersive mode on the idle
        placeholder) can still paint an empty gray GPU surface on top.
        """
        self.mpv_screen.setGeometry(0, 0, 0, 0)
        self.mpv_screen.hide()
        self._border_ring = None
        if getattr(self, "hud_reference", None) and self.hud_reference.parent() == self:
            self.hud_reference.hide()
        self._last_video_rect = (0, 0, 0, 0)
        self._last_screen_origin = None
        self.update()

    def begin_transition(self, *, player=None, hide_surface: bool = False) -> None:
        """Stop tracking geometry until :meth:`end_transition`.

        When ``hide_surface`` is True, captures the live video frame into a
        ``QImage``, hides the native child surface so it cannot race or smear
        over Qt chrome during layout changes, and paints that exact frame in
        :meth:`paintEvent` at the settled target rect until ``end_transition``.
        """
        self._transition_frozen = True
        if not hide_surface:
            self.update()
            return
        self._transition_frame_gen += 1
        frame: QImage | None = None
        surface = self.mpv_screen
        handle = surface.windowHandle()
        if (
            player is not None
            and self.isVisible()
            and surface.isVisible()
            and not surface.size().isEmpty()
            and handle is not None
        ):
            try:
                embedded_id = player["wid"]
            except Exception:
                embedded_id = None
            if embedded_id == int(handle.winId()):
                try:
                    captured = self._capture_live_scale_frame(player)
                    if captured is not None and not captured.isNull():
                        frame = captured
                except Exception:
                    logging.debug("Could not capture video frame for transition", exc_info=True)
        if frame is not None:
            self._live_scale_frame = frame
            self._live_scale_frame_rect = QRect(surface.geometry())
        else:
            self._live_scale_frame = None
            self._live_scale_frame_rect = None
        self._surface_hidden_for_transition = bool(surface.isVisible())
        if self._surface_hidden_for_transition:
            surface.hide()
            if self._live_scale_frame is not None and not self._live_scale_frame.isNull():
                self.repaint()

    def _compute_video_layout(
        self, w: int, h: int
    ) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int, int, int] | None]:
        b = 3 if getattr(self, "_is_border_active", False) else 0
        avail_w = w - (b * 2)
        avail_h = h - (b * 2)
        if avail_w * 9 > avail_h * 16:
            video_h = avail_h
            video_w = int(avail_h * 16 / 9)
        else:
            video_w = avail_w
            video_h = int(avail_w * 9 / 16)
        total_w = video_w + (b * 2)
        total_h = video_h + (b * 2)
        x = (w - total_w) // 2
        y = (h - total_h) // 2
        video_rect = (x + b, y + b, video_w, video_h)
        border_ring = (
            (x, y, total_w, total_h, b, video_h)
            if getattr(self, "_is_border_active", False) and b > 0
            else None
        )
        return video_rect, border_ring

    def sync_transition_geometry(self) -> None:
        """Compute and stage the settled 16:9 rect while keeping the embed hidden."""
        w = self.width()
        h = self.height()
        if w < 5 or h < 5 or not self.isVisible():
            self._live_scale_frame_rect = None
            self._park_mpv_screen()
            return
        video_rect, border_ring = self._compute_video_layout(w, h)
        rect = QRect(*video_rect)
        self._live_scale_frame_rect = rect
        self._border_ring = border_ring
        self.mpv_screen.setGeometry(rect)
        if self._native_embed:
            self._align_native_surface(rect)
        # Ensure end_transition confirms alignment against the final screen origin.
        self._last_video_rect = None
        self._last_screen_origin = None

    def _clear_transition_frame_if(self, gen: int) -> None:
        if self._transition_frame_gen != gen or self._transition_frozen:
            return
        self._live_scale_frame = None
        self._live_scale_frame_rect = None
        self.update()

    def end_transition(self) -> None:
        """Apply the settled geometry once and reveal the native surface."""
        if not self._transition_frozen:
            return
        self._transition_frozen = False
        was_hidden = self._surface_hidden_for_transition
        self._surface_hidden_for_transition = False
        # Defeat the dedupe: the frozen passes already recorded intermediate rects.
        self.force_geometry_refresh()
        if was_hidden:
            if (
                self.isVisible()
                and self.width() >= 5
                and self.height() >= 5
                and not self.mpv_screen.size().isEmpty()
            ):
                self.mpv_screen.show()
                if self._native_embed:
                    self._align_native_surface(self.mpv_screen.geometry())
            if self._live_scale_frame is not None:
                self._transition_frame_gen += 1
                gen = self._transition_frame_gen
                QTimer.singleShot(60, self, lambda g=gen: self._clear_transition_frame_if(g))

    @staticmethod
    def _capture_live_scale_frame(player) -> QImage:
        raw = player.command("screenshot-raw", "window")
        if raw["format"] != "bgr0":
            raise ValueError(f"Unsupported MPV screenshot format: {raw['format']}")
        width, height = int(raw["w"]), int(raw["h"])
        stride = int(raw["stride"])
        if sys.byteorder == "little":
            # Little-endian bgr0 memory layout matches Qt Format_RGB32 (0xFFRRGGBB).
            return QImage(
                raw["data"], width, height, stride, QImage.Format.Format_RGB32
            ).copy()
        from PIL import Image

        # MPV pads scanlines. The stride locates each row, but the padding
        # past the actual width must never be shown as part of the frame.
        rgb = Image.frombytes("RGB", (width, height), raw["data"], "raw", "BGRX", stride)
        return QImage(
            rgb.tobytes(), width, height, width * 3, QImage.Format.Format_RGB888,
        ).copy()

    @contextmanager
    def hold_frame_for_live_scale(self, player):
        """Keep the X11 video child unmapped until Qt has painted the new layout."""
        surface = self.mpv_screen
        handle = surface.windowHandle()
        if (player is None or handle is None or not surface.isVisible()
                or self._transition_frozen):
            yield
            return
        try:
            embedded_id = player["wid"]
        except Exception:
            embedded_id = None
        if embedded_id != int(handle.winId()):
            yield
            return
        frame = QImage()
        try:
            frame = self._capture_live_scale_frame(player)
        except Exception:
            logging.debug("Could not capture video frame for Qt Live", exc_info=True)

        self._live_scale_frame = frame
        self.begin_transition()
        try:
            surface.hide()
            self.repaint()
            yield
        finally:
            try:
                self.end_transition()
                self.window().repaint()
                if self.isVisible() and not surface.size().isEmpty():
                    surface.show()
                    self._align_x11_surface(surface.geometry())
            finally:
                self._live_scale_frame = None
                self.update()

    def force_geometry_refresh(self) -> None:
        """Re-pin mpv + trim ring even when the relative video rect is unchanged.

        After fullscreen / splitter moves the wrapper's screen origin changes while
        the centered 16:9 rect inside it can stay identical — the early-out would
        skip ``setGeometry`` and leave the native mpv HWND stranded.
        """
        self._last_video_rect = None
        self._last_screen_origin = None
        self.update_geometry()

    def update_geometry(self):
        if self._transition_frozen:
            return
        w = self.width()
        h = self.height()

        # Hidden in the video stack (placeholder / blank): never show the native
        # surface — fullscreen resize used to call show() here and cover the UI.
        if w < 5 or h < 5 or not self.isVisible():
            self._park_mpv_screen()
            return

        if self.mpv_screen.isHidden() and self._live_scale_frame is None:
            self.mpv_screen.show()
            if getattr(self, "hud_reference", None) and self.hud_reference.parent() == self:
                self.hud_reference.show()

        video_rect, border_ring = self._compute_video_layout(w, h)
        try:
            origin = self.mapToGlobal(QPoint(0, 0))
            screen_origin = (int(origin.x()), int(origin.y()))
        except RuntimeError:
            screen_origin = None
        # Skip redundant ConfigureWindow when nothing changed (multi-caller paths).
        # Must include screen origin: parent can move with an identical relative rect
        # (FS exit, splitter kiss) and the native embed would otherwise drift.
        prev_rect = getattr(self, "_last_video_rect", None)
        if (
            prev_rect == video_rect
            and getattr(self, "_border_ring", None) == border_ring
            and getattr(self, "_last_screen_origin", None) == screen_origin
        ):
            return
        if (
            prev_rect is not None
            and prev_rect != video_rect
            and not self._transition_frozen
            and self._live_scale_frame is not None
            and not self.mpv_screen.isHidden()
        ):
            self._live_scale_frame = None
            self._live_scale_frame_rect = None
        self._last_video_rect = video_rect
        self._border_ring = border_ring
        self._last_screen_origin = screen_origin

        if _FS_TRACE:
            logging.info("[fstrace] %.3f mpv geom -> %s", time.perf_counter(), video_rect)

        rect = QRect(*video_rect)
        self.mpv_screen.setGeometry(rect)
        if self._native_embed:
            self._align_native_surface(rect)
        self.update()

        if getattr(self, "hud_reference", None) and self.hud_reference.parent() == self:
            hud = self.hud_reference
            hud_h = max(55, hud.sizeHint().height())
            hud_w = min(800, w - 40)
            hud.setGeometry((w - hud_w) // 2, h - hud_h - 30, hud_w, hud_h)
            hud.raise_()

    def _align_native_surface(self, rect: QRect) -> None:
        window = self.mpv_screen.windowHandle()
        native_parent = self.mpv_screen.nativeParentWidget()
        if window is None or native_parent is None:
            return
        # Non-native ancestors between wrapper and HWND can offset the child even
        # when the widget-local rectangle appears unchanged.
        native_rect = QRect(self.mapTo(native_parent, rect.topLeft()), rect.size())
        if window.geometry() != native_rect:
            window.setGeometry(native_rect)

    _align_x11_surface = _align_native_surface

    def resizeEvent(self, event):
        self.update_geometry()
        super().resizeEvent(event)

    def moveEvent(self, event):
        # Native embed + trim ring do not always track parent moves during
        # splitter / immersive layout — invalidate dedupe so HWNDs re-pin.
        self._last_screen_origin = None
        self.update_geometry()
        super().moveEvent(event)

    def showEvent(self, event):
        self.force_geometry_refresh()
        super().showEvent(event)

    def set_border_active(self, active):
        if active == getattr(self, "_is_border_active", None):
            # Still re-pin: FS exit can leave the ring active but HWND-stale.
            if active:
                self.force_geometry_refresh()
            return

        self._is_border_active = active
        self._last_video_rect = None
        self._last_screen_origin = None
        self.update_geometry()
        self.update()
