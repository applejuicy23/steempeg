"""Background ffmpeg poster generation for clips missing folder thumbnails."""
from __future__ import annotations

import os
from collections import OrderedDict
from threading import Event, Semaphore

from PySide6.QtCore import (
    QObject, QRect, QRunnable, QSize, Qt, QThread, QThreadPool, QTimer, Signal, Slot,
)
from PySide6.QtGui import QImage, QImageReader

from steempeg.core.clip_thumbnails import (
    clip_poster_cache_path,
    extract_clip_poster_frame,
    find_clip_thumbnail,
    probe_clip_poster_cache,
)
from steempeg.ui.library.card_sizes import CARD_SIZE_BIG, CARD_SIZE_SMALL, card_size_spec


def read_progressive_poster(path: str, dpr: float = 1.0) -> QImage:
    """Decode once at a size that covers all three ClipCard crops."""
    if not path:
        return QImage()
    big = card_size_spec(CARD_SIZE_BIG)
    small = card_size_spec(CARD_SIZE_SMALL)
    height = (big.thumb_w * small.thumb_h + small.thumb_w - 1) // small.thumb_w
    bounds = QSize(round(big.thumb_w * dpr), round(height * dpr))
    reader = QImageReader(path)
    source = reader.size()
    if source.isValid() and not source.isEmpty():
        scaled = source.scaled(bounds, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
        if scaled.width() < source.width():
            reader.setScaledSize(scaled)
    image = reader.read()
    if image.isNull():
        return image
    # Preserve the centre shared by the differently shaped card thumbnails.
    crop = QRect(0, 0, min(image.width(), bounds.width()), min(image.height(), bounds.height()))
    crop.moveCenter(image.rect().center())
    if crop.size() != image.size():
        image = image.copy(crop)
    return image


_FFMPEG_POSTER_SEM = Semaphore(1)
_MAX_VISIBLE_WORKERS = 4
_MAX_NEARBY_WORKERS = 2


class _ReadProgressivePoster(QRunnable):
    def __init__(self, owner, generation: int, path: str, cancelled: Event):
        super().__init__()
        self._owner = owner
        self._generation = generation
        self._path = path
        self._cancelled = cancelled

    def run(self) -> None:
        owner = self._owner
        path = self._path
        image = QImage()
        try:
            if not self._cancelled.is_set():
                thumb = (
                    find_clip_thumbnail(path)
                    or probe_clip_poster_cache(owner.cache_dir, path)
                )
                if not thumb:
                    while not self._cancelled.is_set():
                        if _FFMPEG_POSTER_SEM.acquire(timeout=0.05):
                            try:
                                if not self._cancelled.is_set():
                                    thumb = extract_clip_poster_frame(
                                        path,
                                        owner.cache_dir,
                                        cancelled=self._cancelled,
                                    )
                            finally:
                                _FFMPEG_POSTER_SEM.release()
                            break
                if not self._cancelled.is_set():
                    image = read_progressive_poster(thumb, owner.dpr)
        except OSError:
            pass
        # The application may have shut down while FFmpeg was running.
        try:
            owner.completed.emit(self._generation, path, image)
        except RuntimeError:
            pass


class ProgressivePosters(QObject):
    """Prioritize current cards, then prepare traversed images during idle time."""

    ready = Signal(str, QImage)
    completed = Signal(int, str, QImage)
    _CACHE_BYTES = 64 * 1024 * 1024

    def __init__(self, cache_dir: str, parent=None):
        super().__init__(parent)
        self.cache_dir = cache_dir
        self.dpr = parent.devicePixelRatioF() if parent is not None else 1.0
        self._generation = 0
        self._images: OrderedDict[str, QImage] = OrderedDict()
        self._image_bytes = 0
        self._failed: set[str] = set()
        self._visible: dict[str, None] = {}
        self._current_visible: set[str] = set()
        self._nearby: dict[str, None] = {}
        self._visited: dict[str, None] = {}
        self._running: dict[str, Event] = {}
        self._idle = QTimer(self, singleShot=True, interval=100)
        self._idle.timeout.connect(self._pump)
        self.completed.connect(self._complete, Qt.ConnectionType.QueuedConnection)

    def image(self, path: str) -> QImage | None:
        image = self._images.get(path)
        if image is not None:
            self._images.move_to_end(path)
        return image

    def remember(self, path: str, image: QImage) -> None:
        if image.isNull():
            return
        old = self._images.pop(path, None)
        if old is not None:
            self._image_bytes -= old.sizeInBytes()
        self._images[path] = image
        self._image_bytes += image.sizeInBytes()
        while self._image_bytes > self._CACHE_BYTES:
            _, removed = self._images.popitem(last=False)
            self._image_bytes -= removed.sizeInBytes()

    def postpone_visited(self) -> None:
        self._idle.start()

    def set_view(self, visible: list[str], nearby: list[str]) -> None:
        self._current_visible = set(visible)
        self._visible = dict.fromkeys(visible)
        self._nearby = dict.fromkeys(nearby)
        if (
            len(self._running) >= _MAX_VISIBLE_WORKERS
            and self._current_visible.isdisjoint(self._running)
            and any(self._needs_image(path) for path in visible)
        ):
            # Both slots now belong to an older view. Free the oldest one
            # promptly, including if its FFmpeg process is still running.
            path = next(iter(self._running))
            self._running[path].set()
            self._visited.setdefault(path, None)
        self._pump()

    def visit(self, paths: list[str]) -> None:
        for path in paths:
            if self._needs_image(path):
                self._visited.pop(path, None)
                self._visited[path] = None
        self._pump()

    def retain_paths(self, paths: set[str]) -> None:
        self._current_visible.intersection_update(paths)
        for queue in (self._visible, self._nearby, self._visited):
            for path in queue.keys() - paths:
                del queue[path]
        for path in self._running.keys() - paths:
            self._running[path].set()

    def clear_failed(self) -> None:
        self._failed.clear()

    def reset(self) -> None:
        self._generation += 1
        self._images.clear()
        self._image_bytes = 0
        self._failed.clear()
        self._visible.clear()
        self._current_visible.clear()
        self._nearby.clear()
        self._visited.clear()
        self._idle.stop()
        for cancelled in self._running.values():
            cancelled.set()

    def _needs_image(self, path: str) -> bool:
        return path not in self._images and path not in self._failed

    def _pump(self) -> None:
        while True:
            for queue in (self._visible, self._nearby, self._visited):
                if queue is self._visible:
                    limit = _MAX_VISIBLE_WORKERS
                elif queue is self._nearby:
                    if self._visible or len(self._running) >= _MAX_NEARBY_WORKERS:
                        continue
                    limit = _MAX_NEARBY_WORKERS
                else:
                    if (
                        self._visible
                        or self._nearby
                        or self._idle.isActive()
                        or self._running
                    ):
                        return
                    limit = 1
                if len(self._running) >= limit:
                    return
                while queue:
                    path = (
                        next(reversed(queue))
                        if queue is self._visited
                        else next(iter(queue))
                    )
                    del queue[path]
                    if not self._needs_image(path) or path in self._running:
                        continue
                    cancelled = self._running[path] = Event()
                    QThreadPool.globalInstance().start(
                        _ReadProgressivePoster(
                            self, self._generation, path, cancelled
                        )
                    )
                    break
                else:
                    continue
                break
            else:
                return

    @Slot(int, str, QImage)
    def _complete(self, generation: int, path: str, image: QImage) -> None:
        cancelled = self._running.pop(path)
        if generation == self._generation:
            if cancelled.is_set():
                if path in self._current_visible:
                    self._visible[path] = None
            elif image.isNull():
                self._failed.add(path)
            else:
                self.remember(path, image)
                self.ready.emit(path, image)
        elif path in self._current_visible:
            self._visible[path] = None
        self._pump()


class ClipPosterBackfillWorker(QThread):
    """Generate missing clip posters one at a time (ffmpeg is heavy)."""

    poster_ready = Signal(str, str)  # clip_path, thumb_path

    def __init__(self, clip_paths: list[str], cache_dir: str, parent=None):
        super().__init__(parent)
        self._clip_paths = list(clip_paths)
        self._cache_dir = cache_dir

    def run(self) -> None:
        import time

        for clip_path in self._clip_paths:
            if self.isInterruptionRequested():
                break
            # Steam folder thumbs must be emitted — a bare ``continue`` left Skip
            # cards black forever even when thumbnail.jpg was right there.
            steam_thumb = find_clip_thumbnail(clip_path)
            if steam_thumb:
                self.poster_ready.emit(clip_path, steam_thumb)
                time.sleep(0.025)
                continue
            cached = clip_poster_cache_path(self._cache_dir, clip_path)
            if os.path.isfile(cached) and os.path.getsize(cached) > 0:
                self.poster_ready.emit(clip_path, cached)
                time.sleep(0.025)
                continue
            thumb = extract_clip_poster_frame(clip_path, self._cache_dir)
            if thumb:
                self.poster_ready.emit(clip_path, thumb)
            # Yield so Clips Manager marquees / scroll stay usable on big libraries.
            if self.isInterruptionRequested():
                break
            time.sleep(0.05)
