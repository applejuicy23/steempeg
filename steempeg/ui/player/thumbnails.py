"""Timeline previews: RAM first, then batch/persistent JPEGs, then live decode."""
import glob
import hashlib
import io
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QImage, QPixmap

from steempeg.core.preview_decoder import (
    HEIGHT as _SNIPER_H, WIDTH as _SNIPER_W, frame_rgb, preview_process,
)
from steempeg.core.rendered_media import resolve_ffmpeg_exe
from steempeg.infra.logging import ffmpeg_cli_loglevel, get_media_logger
from steempeg.infra import timeline_preview_cache as tpc

_log = logging.getLogger(__name__)
_media_log = get_media_logger()

_SNIPER_CACHE_MAX = 160
# Full-strip batch thumbs are only worth generating for the first N seconds of a clip.
# Longer clips rely on on-demand sniper hover frames instead of a multi-hour ffmpeg job.
MAX_BATCH_SEC = 600
# Only warm ±3s neighbors after the cursor parks on a bucket (fast scrub skips this).
_NEIGHBOR_STABLE_SEC = 0.18
# After the cursor leaves the strip: keep warming L/R for this wall-clock budget,
# then fully idle and leave the strip to batch thumbs (from the start).
_BACKGROUND_WARM_WINDOW_SEC = 15.0
_BACKGROUND_WALL_BUDGET_SEC = 15.0
_STEAM_CHUNK_SEC = 3.0
_STEAM_VIDEO_INIT = "init-stream0.m4s"
_STEAM_VIDEO_CHUNK_TMPL = "chunk-stream0-$Number%05d$.m4s"


def preview_bucket_sec(hover_ms: float, duration_ms: float = 0, *, interval: int = 3) -> int:
    """Map a hover position to the start of its DASH chunk bucket (floor, never round up)."""
    sec = max(0, int(hover_ms // 1000))
    bucket = (sec // interval) * interval
    if duration_ms > 0:
        last_sec = max(0.0, (float(duration_ms) / 1000.0) - 0.001)
        last_bucket = int(last_sec // interval) * interval
        bucket = min(bucket, last_bucket)
    return bucket


def _kill_process_tree(proc, *, label: str = "ffmpeg") -> None:
    """Reap subprocesses off the UI thread; workers may wait for cleanup."""
    from steempeg.infra.process import kill_process_tree

    def reap():
        # A completed process may already have been reaped before this runs.
        if proc is not None and proc.poll() is None:
            kill_process_tree(proc, label=label)

    if threading.current_thread() is threading.main_thread():
        threading.Thread(target=reap, name=f"stop-{label}", daemon=True).start()
    else:
        reap()


def _ensure_thumb_dir(path: str) -> None:
    """Create a batch thumbnail folder; recover if a same-named file exists (WinError 183)."""
    if os.path.isdir(path):
        return
    if os.path.isfile(path) or os.path.islink(path):
        try:
            os.remove(path)
        except OSError:
            shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)


def _sniper_pixmap_from_qimage(qimg: QImage) -> QPixmap | None:
    if qimg is None or qimg.isNull():
        return None
    if qimg.width() != _SNIPER_W or qimg.height() != _SNIPER_H:
        qimg = qimg.scaled(
            _SNIPER_W,
            _SNIPER_H,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    pm = QPixmap.fromImage(qimg)
    return pm if not pm.isNull() else None


def _sniper_pixmap_from_jpeg_bytes(data: bytes) -> QPixmap | None:
    if not data:
        return None
    qimg = QImage.fromData(data, "JPEG")
    return _sniper_pixmap_from_qimage(qimg)


def _sniper_pixmap_from_rgb(data: bytes) -> QPixmap:
    image = QImage(data, _SNIPER_W, _SNIPER_H, _SNIPER_W * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(image)


class PreviewSniperWorker(QThread):
    preview_ready = Signal(int, QPixmap)
    # Cursor-bucket decode lifecycle for the hover tip sensor:
    # sec, state ("gen"|"pyav"|"ffmpeg"|"disk"|"miss"), elapsed_ms
    preview_status = Signal(int, str, float)

    def __init__(self):
        super().__init__()
        self.video_path = ""
        self.target_sec = -1
        self.cache = {}
        self.interval = 3

        self._is_killed = False
        self._in_flight_sec = -1
        self._fail_until: dict[int, float] = {}
        self._decode_gen = 0
        self._wake = threading.Event()
        self.finished.connect(self._restart_if_requested)
        self._decoder = "pyav"
        self.duration_ms = 0
        self.batch_dir = None
        self._ffmpeg_proc = None
        # -1 = left, +1 = right — neighbor prefill prefers scrub direction.
        self._prefer_dir = 0
        self._stable_since = 0.0
        # Buckets below this already have batch disk thumbs — skip sniper prefill there.
        self.disk_cover_until_sec = 0
        # After hover leave, warm L/R around the leave point for a wall-clock budget.
        self._last_hover_bucket_sec = -1
        self._background_active = False
        self._background_end_time = 0.0
        self._background_queue: list[int] = []

        # --- Manifest variables ---
        self.base_dir = ""
        self.init_filename = ""
        self.chunk_template = ""
        self.chunk_duration_sec = 3.0
        self.start_number = 1
        self.max_chunk_number = 1
        self.rep_id = "1"

        # --- In-RAM init-segment cache ---
        # Maps abs init-path → bytes.  Populated on first read, cleared on clip
        # switch (_decode_gen bump).  A DASH init segment is typically 1–4 KB, so
        # the whole-session memory cost is negligible even for many clips.
        self._init_bytes_cache: dict[str, bytes] = {}
        # App cache/ dir — tip JPEGs under timeline_previews/ (written after emit).
        self.cache_dir: str | None = None

    def _restart_if_requested(self):
        # A clip switch can retarget us while the previous run is returning.
        if not self._is_killed and self.target_sec >= 0 and not self.isRunning():
            self.start()

    def _kill_ffmpeg_subprocess(self) -> None:
        proc = self._ffmpeg_proc
        self._ffmpeg_proc = None
        if proc is not None:
            # This is a single FFmpeg child. Signal it immediately and let the
            # worker drain its pipes and reap it without waiting in Qt.
            try:
                proc.kill()
            except OSError:
                _log.debug("Could not stop sniper FFmpeg", exc_info=True)

    def kill_worker(self):
        if self.cache or self._in_flight_sec >= 0:
            _log.info(
                "Sniper stopped (%s): cache=%d entries",
                os.path.basename(self.video_path or ""),
                len(self.cache),
            )
        self._is_killed = True
        self._decode_gen += 1
        self._wake.set()
        self._kill_ffmpeg_subprocess()
        self.cache = {}
        self._fail_until.clear()
        self.target_sec = -1
        self._last_hover_bucket_sec = -1
        self._in_flight_sec = -1
        self._prefer_dir = 0
        self._stable_since = 0.0
        self.disk_cover_until_sec = 0
        self._cancel_background_warm()
        self.batch_dir = None
        self.base_dir = ""
        self.init_filename = ""
        self.chunk_template = ""
        self._init_bytes_cache.clear()
        # Do not wait/terminate on the UI thread during clip switches — ffmpeg
        # was already killed above; the worker exits on its next loop check.


    def pause_hover(self, background_window_sec: float = _BACKGROUND_WARM_WINDOW_SEC) -> None:
        """Leave the strip: keep warming ±window for a wall-clock budget, then idle.

        After the budget, sniper stops and batch thumbs own the strip again.
        """
        center = self._last_hover_bucket_sec
        self.target_sec = -1
        self._stable_since = 0.0
        self._kill_ffmpeg_subprocess()

        if center < 0:
            self._cancel_background_warm()
            return

        self._background_queue = self._neighbor_buckets(center, background_window_sec)
        self._background_end_time = time.monotonic() + _BACKGROUND_WALL_BUDGET_SEC
        self._background_active = bool(self._background_queue)
        self._wake.set()

    def _cancel_background_warm(self) -> None:
        self._background_active = False
        self._background_queue = []

    def _bucket_allowed_for_warm(self, n: int) -> bool:
        if n < 0 or (self.duration_ms > 0 and n * 1000 >= self.duration_ms):
            return False
        step = max(1, int(self.interval))
        disk_until = max(0, int(self.disk_cover_until_sec or 0))
        if disk_until > 0 and n < disk_until:
            return False
        if self.base_dir and self.chunk_template and self.max_chunk_number > 0:
            chunk = int(n // step) + int(self.start_number or 0)
            if chunk > self.max_chunk_number:
                return False
        return True

    def _infer_chunk_number_bounds(self, stream_idx: int = 0) -> tuple[int, int]:
        # DirEntry already has the file size on Windows. Avoid a stat per
        # fragment on the very first hover in a long recording.
        pattern = re.compile(rf"chunk-stream{stream_idx}-(\d+)\.m4s", re.IGNORECASE)
        nums = []
        with os.scandir(self.base_dir) as entries:
            for entry in entries:
                m = pattern.fullmatch(entry.name)
                if m and entry.stat().st_size > 0:
                    nums.append(int(m.group(1)))
        if not nums:
            return 1, 1
        return min(nums), max(nums)

    def _apply_steam_dash_defaults(self) -> bool:
        """Fallback when MPD XML parsing misses SegmentTemplate (common on session_fixed.mpd)."""
        if not self.base_dir or not os.path.isdir(self.base_dir):
            return False
        init_path = os.path.join(self.base_dir, _STEAM_VIDEO_INIT)
        if not self._is_usable_media_file(init_path):
            return False
        if not glob.glob(os.path.join(self.base_dir, "chunk-stream0-*.m4s")):
            return False
        self.init_filename = _STEAM_VIDEO_INIT
        self.chunk_template = _STEAM_VIDEO_CHUNK_TMPL
        self.chunk_duration_sec = _STEAM_CHUNK_SEC
        self.start_number, self.max_chunk_number = self._infer_chunk_number_bounds(0)
        self.rep_id = "0"
        return True

    def _ensure_dash_manifest(self, mpd_path: str) -> bool:
        if self._dash_manifest_ready() and self.base_dir == os.path.dirname(mpd_path):
            return True
        if mpd_path and self._is_dash_manifest(mpd_path):
            self.init_filename = self.chunk_template = ""
            self.base_dir = os.path.dirname(mpd_path)
            self.parse_mpd(mpd_path)
        if self._dash_manifest_ready():
            return True
        return self._apply_steam_dash_defaults()

    def _dash_manifest_ready(self) -> bool:
        return bool(
            self.base_dir
            and self.init_filename
            and self.chunk_template
            and os.path.isdir(self.base_dir)
        )

    @staticmethod
    def _is_usable_media_file(path: str) -> bool:
        if not path:
            return False
        norm = os.path.normpath(path)
        if norm in (".", ".."):
            return False
        return os.path.isfile(norm)

    @staticmethod
    def _norm_media_path(path: str) -> str:
        if not path:
            return ""
        return os.path.normcase(os.path.normpath(path)).replace("\\", "/")

    def _is_dash_manifest(self, path: str) -> bool:
        return path.lower().endswith(".mpd")

    def _remember_cache(self, sec: int, pixmap: QPixmap) -> None:
        cache = self.cache
        if sec not in cache and len(cache) >= _SNIPER_CACHE_MAX:
            cache.pop(next(iter(cache)))
        cache[sec] = pixmap

    def _load_disk_preview(self, sec: int) -> QPixmap | None:
        """Check the batch strip and persistent cache away from the GUI thread."""
        folder = self.batch_dir
        if folder and sec < MAX_BATCH_SEC:
            path = os.path.join(folder, f"thumb_{sec // self.interval + 1:04d}.jpg")
            image = QImage(path)
            if not image.isNull():
                return _sniper_pixmap_from_qimage(image)
        if not self.cache_dir:
            return None
        data = tpc.load_preview_bytes(self.cache_dir, self.video_path, sec)
        if not data:
            return None
        return _sniper_pixmap_from_jpeg_bytes(data)

    def _store_disk_preview_pixmap(self, sec: int, pixmap: QPixmap, *, path=None) -> None:
        """Persist tip JPEG after the tip is shown — never on the decode clock."""
        path = path or self.video_path
        if not self.cache_dir or not path:
            return
        if pixmap is None or pixmap.isNull():
            return
        tpc.save_preview_qimage(self.cache_dir, path, sec, pixmap.toImage())

    def _decode_frame_ffmpeg(self, media_path: str, sec: int):
        """Single-frame extract for plain media files (rendered mp4, etc.)."""
        if not media_path or not os.path.isfile(media_path):
            _log.debug("Sniper ffmpeg skip sec=%s: missing file %s", sec, media_path)
            return None
        if self._is_dash_manifest(media_path):
            # Seeking into a DASH manifest is extremely slow and often times out.
            _log.debug("Sniper skip ffmpeg on DASH manifest sec=%s", sec)
            return None
        if self._is_killed:
            return None
        return self._run_sniper_ffmpeg(
            ["-ss", str(max(0, sec)), "-i", media_path],
            media_path, sec, self._decode_gen,
        )

    def _run_sniper_ffmpeg(self, input_args, media_path, sec, gen, *, data=None):
        if self._is_killed or gen != self._decode_gen:
            return None
        self._decoder = "ffmpeg"
        cmd = [
            resolve_ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", ffmpeg_cli_loglevel(),
            "-threads", "2" if data is not None else "0", *input_args,
            "-frames:v", "1",
            "-vf", f"scale={_SNIPER_W}:{_SNIPER_H}",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-",
        ]
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        t0 = time.perf_counter()
        self._kill_ffmpeg_subprocess()
        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=creationflags,
            )
            self._ffmpeg_proc = proc
            deadline = time.monotonic() + 8.0
            pending_input = data
            while True:
                if self._is_killed or gen != self._decode_gen:
                    return None
                if time.monotonic() > deadline:
                    _log.info("Sniper ffmpeg timeout sec=%s file=%s", sec, os.path.basename(media_path))
                    return None
                try:
                    stdout, _ = proc.communicate(input=pending_input, timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    pending_input = None  # communicate resumes draining the same pipes
            if self._is_killed or gen != self._decode_gen:
                return None
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if proc.returncode != 0 or not stdout:
                _log.info(
                    "Sniper ffmpeg miss sec=%s (%.0fms) file=%s rc=%s",
                    sec, elapsed_ms, os.path.basename(media_path), proc.returncode,
                )
                return None
            qimg = QImage.fromData(stdout)
            if qimg.isNull():
                _log.info("Sniper ffmpeg miss sec=%s (%.0fms): empty image", sec, elapsed_ms)
                return None
            _log.info(
                "Sniper ffmpeg ok sec=%s (%.0fms) file=%s",
                sec, elapsed_ms, os.path.basename(media_path),
            )
            return QPixmap.fromImage(qimg)
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            _log.info(
                "Sniper ffmpeg error sec=%s (%.0fms) file=%s: %s",
                sec, elapsed_ms, os.path.basename(media_path), exc,
            )
            return None
        finally:
            if proc is not None and self._ffmpeg_proc is proc:
                self._ffmpeg_proc = None
            if proc is not None:
                try:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    _log.debug("Could not reap sniper FFmpeg", exc_info=True)
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()

    def parse_mpd(self, mpd_path):
        self.base_dir = os.path.dirname(mpd_path)
        try:
            tree = ET.parse(mpd_path)
            root = tree.getroot()

            for adapt_set in root.iter():
                if 'AdaptationSet' in adapt_set.tag:
                    is_video = False
                    if 'video' in adapt_set.attrib.get('mimeType', ''):
                        is_video = True
                    else:
                        for rep in adapt_set.iter():
                            if 'Representation' in rep.tag and 'video' in rep.attrib.get('mimeType', ''):
                                is_video = True
                                break

                    if is_video:
                        for elem in adapt_set.iter():
                            if 'Representation' in elem.tag:
                                self.rep_id = elem.attrib.get('id', '1')
                            if 'SegmentTemplate' in elem.tag:
                                self.init_filename = elem.attrib.get('initialization', 'init.mp4')
                                self.chunk_template = elem.attrib.get('media', 'chunk_$Number$.m4s')
                                timescale = float(elem.attrib.get('timescale', 1000))
                                duration = float(elem.attrib.get('duration', 3000))
                                self.chunk_duration_sec = duration / timescale
                                self.start_number = int(elem.attrib.get('startNumber', 1))
                        break
            _log.debug(
                "Sniper parsed MPD chunk=%.2fs start=%s rep=%s dir=%s",
                self.chunk_duration_sec, self.start_number, self.rep_id, self.base_dir,
            )
        except Exception as exc:
            _log.warning("Sniper MPD parse failed for %s: %s", mpd_path, exc)
        if not self.init_filename or not self.chunk_template:
            self._apply_steam_dash_defaults()
        elif self.base_dir:
            lo, hi = self._infer_chunk_number_bounds(0)
            self.start_number = lo
            self.max_chunk_number = hi

    def request_frame(self, media_path, hover_sec, *, batch_dir=None, duration_ms=0):
        self._is_killed = False
        self._cancel_background_warm()

        # hover_sec is already a floor bucket from preview_bucket_sec — do not re-round.
        interval = max(1, int(self.interval))
        target_sec = max(0, int(hover_sec) // interval * interval)
        norm_path = self._norm_media_path(media_path)

        if self._norm_media_path(self.video_path) != norm_path:
            self.kill_worker()
            self._is_killed = False
            self.video_path = media_path
            _log.info("Sniper opened %s", os.path.basename(media_path or ""))

        if self.target_sec >= 0 and target_sec != self.target_sec:
            self._prefer_dir = 1 if target_sec > self.target_sec else -1
            self._fail_until.pop(target_sec, None)
            self._stable_since = time.monotonic()
        elif self.target_sec != target_sec:
            self._stable_since = time.monotonic()

        # Always retarget — cache hits must still drive left/right neighbor prefill.
        self.duration_ms = duration_ms
        self.batch_dir = batch_dir
        self.disk_cover_until_sec = MAX_BATCH_SEC if batch_dir else 0
        self.target_sec = target_sec
        self._last_hover_bucket_sec = target_sec
        if self._in_flight_sec != target_sec:
            self._kill_ffmpeg_subprocess()
        self._wake.set()
        if not self.isRunning():
            self.start()
        return self.cache.get(target_sec)

    def _decode_dash_frame(self, sec: int):
        gen = self._decode_gen
        path = self.video_path
        if not path or not self._ensure_dash_manifest(path) or gen != self._decode_gen:
            _log.debug("Sniper dash manifest not ready sec=%s", sec)
            return None

        chunk_offset = int(max(0, sec) // self.chunk_duration_sec)
        chunk_num = self.start_number + chunk_offset
        chunk_num = min(chunk_num, getattr(self, "max_chunk_number", chunk_num))

        real_init = self.init_filename.replace('$RepresentationID$', self.rep_id)
        real_chunk = self.chunk_template.replace('$RepresentationID$', self.rep_id)

        def _chunk_path_for(num: int) -> str:
            name = real_chunk
            match = re.search(r'\$Number([^$]*)\$', name)
            if match:
                format_spec = match.group(1)
                num_str = format_spec % num if format_spec else str(num)
                name = name[:match.start()] + num_str + name[match.end():]
            else:
                name = name.replace('$Number$', str(num))
            return os.path.normpath(os.path.join(self.base_dir, name))

        init_path = os.path.normpath(os.path.join(self.base_dir, real_init))
        chunk_path = _chunk_path_for(chunk_num)
        while (
            chunk_num > self.start_number
            and not self._is_usable_media_file(chunk_path)
        ):
            chunk_num -= 1
            chunk_path = _chunk_path_for(chunk_num)

        if not self._is_usable_media_file(init_path) or not self._is_usable_media_file(chunk_path):
            _media_log.debug(
                "[PyAV/timeline] Sniper miss sec=%s chunk=%s (init=%s chunk=%s missing)",
                sec, chunk_num, os.path.basename(init_path), os.path.basename(chunk_path),
            )
            return None

        t0 = time.perf_counter()
        try:
            # Re-use the already-loaded init segment when possible (same clip,
            # different chunk).  The file is tiny (1–4 KB) and never changes for
            # the lifetime of a clip, so one read per clip is enough.
            init_bytes = self._init_bytes_cache.get(init_path)
            if init_bytes is None:
                with open(init_path, 'rb') as f:
                    init_bytes = f.read()
                self._init_bytes_cache[init_path] = init_bytes
            if self._is_killed or gen != self._decode_gen:
                return None

            if sys.platform == "win32":
                data = preview_process.decode(chunk_path, init_bytes, sec, self.interval)
                if self._is_killed or gen != self._decode_gen:
                    return None
                if data:
                    return _sniper_pixmap_from_rgb(data)

            with open(chunk_path, 'rb') as f:
                chunk_bytes = f.read()
            if sys.platform == "win32":
                return self._run_sniper_ffmpeg(
                    ["-f", "mov", "-i", "pipe:0"], chunk_path, sec, gen,
                    data=init_bytes + chunk_bytes,
                )

            import av

            ram_buffer = io.BytesIO(init_bytes + chunk_bytes)
            container = av.open(ram_buffer)

            pixmap = None
            stream = container.streams.video[0]
            stream.thread_type = "AUTO"
            for frame in container.decode(stream):
                if self._is_killed or gen != self._decode_gen:
                    break
                pixmap = _sniper_pixmap_from_rgb(frame_rgb(frame))
                break

            container.close()
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if pixmap is not None and not pixmap.isNull():
                _media_log.info(
                    "[PyAV/timeline] Sniper ok sec=%s chunk=%s (%.0fms)",
                    sec, chunk_num, elapsed_ms,
                )
                return pixmap
            _media_log.info(
                "[PyAV/timeline] Sniper miss sec=%s chunk=%s (%.0fms, no frame)",
                sec, chunk_num, elapsed_ms,
            )
            return None
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            _media_log.warning(
                "[PyAV/timeline] Sniper error sec=%s chunk=%s (%.0fms): %s",
                sec, chunk_num, elapsed_ms, exc,
            )
            return None

    def _decode_frame_av_file(self, media_path: str, sec: int):
        """Decode one hover frame from a flat file (rendered mp4/mkv/…) via PyAV."""
        if not media_path or not os.path.isfile(media_path):
            return None
        if self._is_dash_manifest(media_path):
            return None
        if self._is_killed:
            return None
        gen = self._decode_gen
        t0 = time.perf_counter()
        container = None
        try:
            import av

            container = av.open(media_path)
            if not container.streams.video:
                return None
            stream = container.streams.video[0]
            stream.thread_type = "AUTO"
            seek_ts = int(max(0.0, sec) / stream.time_base)
            container.seek(seek_ts, stream=stream, backward=True, any_frame=False)
            pixmap = None
            for frame in container.decode(stream):
                if self._is_killed or gen != self._decode_gen:
                    break
                pixmap = _sniper_pixmap_from_rgb(frame_rgb(frame))
                break
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if pixmap is not None and not pixmap.isNull():
                _media_log.info(
                    "[PyAV/timeline] Sniper file ok sec=%s (%.0fms) file=%s",
                    sec, elapsed_ms, os.path.basename(media_path),
                )
                return pixmap
            _media_log.info(
                "[PyAV/timeline] Sniper file miss sec=%s (%.0fms) file=%s",
                sec, elapsed_ms, os.path.basename(media_path),
            )
            return None
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            _media_log.warning(
                "[PyAV/timeline] Sniper file error sec=%s (%.0fms) file=%s: %s",
                sec, elapsed_ms, os.path.basename(media_path), exc,
            )
            return None
        finally:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass

    def _decode_plain_file_frame(self, media_path: str, sec: int):
        """Prefer a keyframe within the requested interval, then use an accurate seek."""
        if sys.platform == "win32":
            gen = self._decode_gen
            data = preview_process.decode(media_path, None, sec, self.interval)
            if self._is_killed or gen != self._decode_gen:
                return None
            if data:
                return _sniper_pixmap_from_rgb(data)
        else:
            pixmap = self._decode_frame_av_file(media_path, sec)
            if pixmap is not None and not pixmap.isNull():
                return pixmap
        return self._decode_frame_ffmpeg(media_path, sec)

    def _neighbor_buckets(self, sec, radius=None):
        step = max(1, int(self.interval))
        direction = -1 if self._prefer_dir < 0 else 1
        return [
            n
            for offset in range(step, int(radius or step) + 1, step)
            for n in (sec + direction * offset, sec - direction * offset)
            if self._bucket_allowed_for_warm(n) and n not in self.cache
        ]

    def _decode_preview(self, path, sec):
        cached = self._load_disk_preview(sec)
        if cached is not None and not cached.isNull():
            return cached, "disk"
        self._decoder = "pyav"
        if self._is_dash_manifest(path):
            pixmap = self._decode_dash_frame(sec)
        else:
            pixmap = self._decode_plain_file_frame(path, sec)
        return pixmap, self._decoder

    def _next_bucket(self, now):
        """Return (bucket, timeout). A new cursor request interrupts every wait."""
        target = self.target_sec
        if target < 0:
            if self._background_active and now < self._background_end_time:
                queue = self._background_queue
                while queue:
                    n = queue.pop(0)
                    if n not in self.cache and self._fail_until.get(n, 0) <= now:
                        return n, None
            self._background_active = False
            return None, None
        if target not in self.cache:
            delay = self._fail_until.get(target, 0) - now
            return (None, delay) if delay > 0 else (target, None)
        delay = self._stable_since + _NEIGHBOR_STABLE_SEC - now
        if delay > 0:
            return None, delay
        for n in self._neighbor_buckets(target):
            if self._fail_until.get(n, 0) <= now:
                return n, None
        return None, None

    def run(self):
        while True:
            self._wake.clear()
            if self._is_killed:
                return
            gen, path = self._decode_gen, self.video_path
            sec, timeout = self._next_bucket(time.monotonic())
            if sec is None:
                self._wake.wait(timeout)
                continue
            if not path:
                return
            if gen != self._decode_gen or self._wake.is_set():
                continue
            self._in_flight_sec = sec
            if self.target_sec == sec:
                self.preview_status.emit(sec, "gen", 0.0)
            start = time.perf_counter()
            try:
                pixmap, state = self._decode_preview(path, sec)
            except Exception:
                _log.debug("Preview failed at %ss", sec, exc_info=True)
                pixmap, state = None, "miss"
            elapsed_ms = (time.perf_counter() - start) * 1000
            self._in_flight_sec = -1
            if self._is_killed or gen != self._decode_gen:
                continue
            if pixmap is None or pixmap.isNull():
                if self.target_sec == sec:
                    self.preview_status.emit(sec, "miss", elapsed_ms)
                self._fail_until[sec] = time.monotonic() + 2.0
                continue
            self._fail_until.pop(sec, None)
            self._remember_cache(sec, pixmap)
            if self.target_sec == sec:
                self.preview_status.emit(sec, state, elapsed_ms)
                self.preview_ready.emit(sec, pixmap)
                # Speculative frames stay in RAM. The batch owns its own strip.
                if state != "disk" and sec >= self.disk_cover_until_sec:
                    self._store_disk_preview_pixmap(sec, pixmap, path=path)


class ThumbnailBatchThread(QThread):
    """Generate the first ten minutes of the preview strip in one FFmpeg pass."""
    finished_generation = Signal(str)

    def __init__(self, mpd_path, duration_sec, interval=3, parent=None):
        super().__init__(parent)
        self.mpd_path = mpd_path
        self.duration_sec = duration_sec
        self.interval = interval
        self.process = None
        self._cancelled = False

        path_hash = hashlib.md5(mpd_path.encode('utf-8')).hexdigest()[:10]
        self.thumb_dir = os.path.join(tempfile.gettempdir(), f"steempeg_batch_{path_hash}_{self.interval}s")
        _ensure_thumb_dir(self.thumb_dir)

    def stop(self):
        """Cancel ffmpeg/batch work without blocking the UI thread.

        Clip open used to ``wait(3000)`` here on every switch — that froze the
        main window after ``mpv.play`` (audio running, card stuck at ~70%).
        The batch loop kills its process tree on the next cancellation check.

        Callers must keep a strong reference to this QThread until ``finished``
        (see ``PlayerMixin._stop_timeline_thumb_batch``) — dropping a
        running QThread aborts in Qt6Core on Windows.
        """
        self._cancelled = True

    def _emit_if_current(self) -> None:
        if self._cancelled:
            return
        self.finished_generation.emit(self.thumb_dir)

    def run(self):
        if self._cancelled:
            return
        if self.duration_sec <= 0 or self.duration_sec < self.interval:
            self._emit_if_current()
            return

        if sys.platform == "win32":
            preview_process.warm_up()

        batch_sec = min(float(self.duration_sec), float(MAX_BATCH_SEC))
        existing_files = glob.glob(os.path.join(self.thumb_dir, "thumb_*.jpg"))
        expected_count = max(1, int(batch_sec // self.interval))

        if len(existing_files) >= expected_count * 0.9:
            _log.debug(
                "Batch thumbs cache hit: %d/%d for %s",
                len(existing_files), expected_count, self.mpd_path,
            )
            self._emit_if_current()
            return

        shutil.rmtree(self.thumb_dir, ignore_errors=True)
        _ensure_thumb_dir(self.thumb_dir)

        # Steam DASH starts each fragment with a random access picture. For
        # arbitrary rendered files the GOP can be longer than a preview bucket.
        if self._cancelled:
            return
        dash = (self.mpd_path.lower().endswith(".mpd") and self.interval == _STEAM_CHUNK_SEC
                and os.path.isfile(os.path.join(os.path.dirname(self.mpd_path), _STEAM_VIDEO_INIT)))
        decode = ["-skip_frame", "nokey", "-threads", "4"] if dash else [
            "-hwaccel", "auto", "-threads", "2"
        ]
        cmd = [
            resolve_ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", ffmpeg_cli_loglevel(),
            *decode,
            "-t", str(batch_sec),
            "-i", self.mpd_path,
            "-vf", f"fps=1/{self.interval}",
            "-q:v", "7",
            "-s", f"{_SNIPER_W}x{_SNIPER_H}",
            os.path.join(self.thumb_dir, "thumb_%04d.jpg")
        ]

        if self.duration_sec > MAX_BATCH_SEC:
            _log.info(
                "Batch thumbs capped to %ds (clip is %.0fs): %s",
                int(batch_sec), self.duration_sec, self.mpd_path,
            )
        else:
            _log.info(
                "Batch thumbs start: %s (~%d frames, interval=%ds)",
                self.mpd_path, expected_count, self.interval,
            )
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        t0 = time.perf_counter()
        self.process = subprocess.Popen(cmd, creationflags=creationflags)
        try:
            while True:
                proc = self.process
                if proc is None:
                    break
                if proc.poll() is not None:
                    break
                if self._cancelled:
                    _kill_process_tree(proc, label="batch-thumbs")
                    _log.debug("Batch thumbs cancelled: %s", self.mpd_path)
                    return
                time.sleep(0.1)
        finally:
            self.process = None
        elapsed_s = time.perf_counter() - t0
        if self._cancelled:
            return
        produced = len(glob.glob(os.path.join(self.thumb_dir, "thumb_*.jpg")))
        _log.info(
            "Batch thumbs done: %s produced=%d (%.1fs)",
            self.mpd_path, produced, elapsed_s,
        )

        self._emit_if_current()
