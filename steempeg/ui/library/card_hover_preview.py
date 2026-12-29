"""Qt coordinator for Steam-style hover-to-play previews inside ClipCards."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from steempeg.core.card_preview_decoder import CardPreviewProcess
from steempeg.ui.settings_prefs import (
    get_clip_card_hover_preview,
    get_clip_card_hover_preview_delay_ms,
)

HOVER_PREVIEW_DELAY_MS = 1000
_PREWARM_DELAY_MS = 350
HOVER_PREVIEW_FPS = 18.0
_MAX_DECODE_W, _MAX_DECODE_H = 320, 180


def _decode_dimensions(card) -> tuple[int, int]:
    tw = int(getattr(card, "_tw", 254) or 254)
    th = int(getattr(card, "_th", 144) or 144)
    w = max(64, min(_MAX_DECODE_W, tw))
    h = max(36, min(_MAX_DECODE_H, th))
    if w % 2:
        w -= 1
    if h % 2:
        h -= 1
    return w, h


def _window_is_active(card) -> bool:
    try:
        win = card.window()
    except RuntimeError:
        return False
    if win is None:
        return True
    try:
        return bool(win.isActiveWindow())
    except RuntimeError:
        return False


def _card_can_preview(card) -> bool:
    if card is None:
        return False
    try:
        if not card.isVisible():
            return False
    except RuntimeError:
        return False
    if not getattr(card, "_hovered", False):
        return False
    if getattr(card, "_pressed", False) or getattr(card, "_dim_dead", False):
        return False
    if hasattr(card, "is_loading") and card.is_loading():
        return False
    if QApplication.activePopupWidget() is not None:
        return False
    return _window_is_active(card)


class CardHoverPreviewController(QObject):
    """Owns one shared PyAV preview worker and feeds frames to the hovered ClipCard."""

    frame_ready = Signal(int, QImage)

    def __init__(
        self,
        parent: Optional[QObject] = None,
        *,
        delay_ms: Optional[int] = None,
        fps: float = HOVER_PREVIEW_FPS,
    ) -> None:
        super().__init__(parent)
        self._fixed_delay_ms = max(0, int(delay_ms)) if delay_ms is not None else None
        self._fps = float(fps)
        self._gen = 0
        self._active_gen = 0
        self._armed_card = None
        self._armed_path = ""
        self._active_card = None
        self._shut_down = False

        self._process = CardPreviewProcess(self._on_worker_frame)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(self._effective_delay_ms() or HOVER_PREVIEW_DELAY_MS)
        self._timer.timeout.connect(self._on_dwell_timeout)
        self._prewarm_timer = QTimer(self)
        self._prewarm_timer.setSingleShot(True)
        self._prewarm_timer.setInterval(_PREWARM_DELAY_MS)
        self._prewarm_timer.timeout.connect(self._on_prewarm_timeout)
        self.frame_ready.connect(self._deliver_frame)

    def _effective_delay_ms(self) -> int:
        if self._fixed_delay_ms is not None:
            return self._fixed_delay_ms
        return get_clip_card_hover_preview_delay_ms()

    def _on_prewarm_timeout(self) -> None:
        if self._shut_down or not get_clip_card_hover_preview():
            return
        if not _card_can_preview(self._armed_card):
            return
        warm = getattr(self._process, "warm_up", None)
        if warm is not None:
            warm()

    def on_card_enter(self, card, media_path: str) -> None:
        """Arm the dwell timer when the cursor enters a previewable ClipCard."""
        active_delay = self._effective_delay_ms()
        if (
            self._shut_down
            or not media_path
            or not get_clip_card_hover_preview()
            or active_delay <= 0
        ):
            return
        if not _card_can_preview(card):
            return
        if self._active_card is not None and self._active_card is not card:
            self.stop_all()
        if self._armed_card is card and self._armed_path == media_path and self._timer.isActive():
            return
        self._armed_card = card
        self._armed_path = str(media_path)
        self._timer.start(active_delay)
        if active_delay > 300:
            prewarm_ms = min(500, max(150, active_delay // 3))
            self._prewarm_timer.start(prewarm_ms)
        else:
            self._prewarm_timer.stop()

    def on_card_leave(self, card) -> None:
        """Cancel pending dwell or stop active playback when leaving *card*."""
        if card is self._armed_card:
            self._timer.stop()
            self._prewarm_timer.stop()
            self._armed_card = None
            self._armed_path = ""
        if card is self._active_card:
            self.stop_all()

    def _on_dwell_timeout(self) -> None:
        card = self._armed_card
        media_path = self._armed_path
        self._armed_card = None
        self._armed_path = ""
        if self._shut_down or not media_path or not get_clip_card_hover_preview():
            return
        if not _card_can_preview(card):
            return
        self.stop_all()
        self._gen += 1
        gen = self._gen
        self._active_gen = gen
        self._active_card = card
        width, height = _decode_dimensions(card)
        self._process.start_stream(gen, media_path, width, height, self._fps)

    def _on_worker_frame(self, gen: int, width: int, height: int, rgb_bytes: bytes) -> None:
        if self._shut_down or gen != self._active_gen:
            return
        if width <= 0 or height <= 0 or not rgb_bytes:
            return
        image = QImage(
            rgb_bytes, width, height, width * 3, QImage.Format.Format_RGB888
        ).copy()
        if not image.isNull():
            self.frame_ready.emit(gen, image)

    def _deliver_frame(self, gen: int, image: QImage) -> None:
        if self._shut_down or gen != self._active_gen:
            return
        card = self._active_card
        if not get_clip_card_hover_preview() or not _card_can_preview(card):
            self.stop_all()
            return
        try:
            card.set_hover_preview_frame(image)
        except RuntimeError:
            self.stop_all()

    def stop_all(self) -> None:
        """Immediately stop any armed timer and active card video playback."""
        self._timer.stop()
        self._prewarm_timer.stop()
        self._armed_card = None
        self._armed_path = ""
        old_gen = self._active_gen
        card = self._active_card
        self._active_gen = 0
        self._active_card = None
        if old_gen:
            self._process.stop_stream(old_gen)
        if card is not None:
            try:
                card.stop_hover_preview()
            except RuntimeError:
                pass

    def shutdown(self) -> None:
        """Stop playback and terminate the background decoder process."""
        self._shut_down = True
        self.stop_all()
        self._process.shutdown()
