"""Background thumbnail generation for Screenshots library cards."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import math
import os
import threading

from PySide6.QtCore import QRect, QSize, Qt, QThread, Signal
from PySide6.QtGui import QImage, QImageReader

from steempeg.library.screenshots_library_cache import (
    THUMB_DIR,
    THUMB_JPEG_QUALITY,
    THUMB_MAX_H,
    THUMB_MAX_W,
    screenshot_thumb_path_nostat,
)


def _make_screenshot_thumb(source: QImage) -> QImage:
    """Cover-scale + center-crop to the cache size (sharp on HiDPI cards)."""
    if source.isNull():
        return QImage()
    # Prefer a high-quality format before the expensive scale.
    img = source
    if img.format() not in (
        QImage.Format.Format_RGB32,
        QImage.Format.Format_ARGB32,
        QImage.Format.Format_ARGB32_Premultiplied,
    ):
        img = img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)

    if img.width() == THUMB_MAX_W and img.height() == THUMB_MAX_H:
        return img
    if img.width() >= THUMB_MAX_W and img.height() >= THUMB_MAX_H and (
        img.width() - THUMB_MAX_W <= 4 and img.height() - THUMB_MAX_H <= 4
    ):
        # QImageReader already prescaled to target aspect — avoid second full resample.
        scaled = img
    else:
        scaled = img.scaled(
            THUMB_MAX_W,
            THUMB_MAX_H,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
    if scaled.isNull():
        return QImage()
    if scaled.width() == THUMB_MAX_W and scaled.height() == THUMB_MAX_H:
        return scaled
    x = max(0, (scaled.width() - THUMB_MAX_W) // 2)
    y = max(0, (scaled.height() - THUMB_MAX_H) // 2)
    return scaled.copy(QRect(x, y, THUMB_MAX_W, THUMB_MAX_H))


def _generate_screenshot_thumb(cache_dir: str, file_path: str, mtime: float) -> str | None:
    """Read, fast-prescale, crop, and atomically write one JPEG thumbnail."""
    out = screenshot_thumb_path_nostat(cache_dir, file_path, mtime)
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out

    reader = QImageReader(file_path)
    reader.setAutoTransform(True)
    orig = reader.size()
    if orig.isValid() and orig.width() > 0 and orig.height() > 0:
        scale = max(THUMB_MAX_W / orig.width(), THUMB_MAX_H / orig.height())
        if scale < 1.0:
            sw = max(THUMB_MAX_W, int(math.ceil(orig.width() * scale)))
            sh = max(THUMB_MAX_H, int(math.ceil(orig.height() * scale)))
            reader.setScaledSize(QSize(sw, sh))

    img = reader.read()
    if img.isNull():
        img = QImage(file_path)
    if img.isNull():
        return None
    scaled = _make_screenshot_thumb(img)
    if scaled.isNull():
        return None

    tmp = f"{out}.{threading.get_ident()}.tmp.jpg"
    try:
        if not scaled.save(tmp, "JPG", THUMB_JPEG_QUALITY):
            return None
        os.replace(tmp, out)
        return out
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


class ScreenshotThumbBackfillWorker(QThread):
    """Generate missing screenshot thumbs in parallel."""

    thumb_ready = Signal(str, str)  # file_path, thumb_path
    finished_batch = Signal()

    def __init__(
        self,
        entries: list[tuple[str, float]],
        cache_dir: str,
        parent=None,
    ):
        super().__init__(parent)
        self._entries = list(entries)
        self._cache_dir = cache_dir

    def run(self) -> None:
        if not self._entries or not self._cache_dir:
            self.finished_batch.emit()
            return
        os.makedirs(os.path.join(self._cache_dir, THUMB_DIR), exist_ok=True)
        workers = min(4, max(1, len(self._entries)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            for file_path, mtime in self._entries:
                if self.isInterruptionRequested():
                    break
                fut = pool.submit(self._run_one, file_path, mtime)
                futures[fut] = file_path
            for fut in as_completed(futures):
                if self.isInterruptionRequested():
                    for pending_fut in futures:
                        pending_fut.cancel()
                    break
                file_path = futures[fut]
                try:
                    out = fut.result()
                except Exception:
                    out = None
                if out:
                    self.thumb_ready.emit(file_path, out)
        self.finished_batch.emit()

    def _run_one(self, file_path: str, mtime: float) -> str | None:
        if self.isInterruptionRequested():
            return None
        return _generate_screenshot_thumb(self._cache_dir, file_path, mtime)
