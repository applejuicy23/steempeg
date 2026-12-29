"""Small RGB timeline previews. Keep PyAV and its finalizers out of Windows Qt."""
from __future__ import annotations

import io
import logging
import os
import pickle
import queue
import struct
import subprocess
import sys
import threading

from steempeg.infra.logging import (
    MEDIA_LOG_ENV_VAR,
    append_subprocess_media_log,
    get_media_logger,
)
from steempeg.infra.paths import is_frozen_build, running_executable

WIDTH, HEIGHT = 192, 108
_HEADER = struct.Struct("<I")
_IDLE_TIMEOUT_SEC = 60.0
_DECODE_TIMEOUT_SEC = 4.0
_MAX_RESPONSE_BYTES = WIDTH * HEIGHT * 3
_log = get_media_logger()


def frame_rgb(frame) -> bytes:
    """Scale before copying. The RGB plane may have padding between rows."""
    small = frame.reformat(width=WIDTH, height=HEIGHT, format="rgb24")
    plane = small.planes[0]
    stride = plane.line_size
    row = WIDTH * 3
    data = memoryview(plane)
    if stride == row:
        return bytes(data[:row * HEIGHT])
    return b"".join(data[y * stride:y * stride + row] for y in range(HEIGHT))


def _read_frame(av, path, init, sec, interval):
    source = path
    if init:
        with open(path, "rb") as chunk:
            source = io.BytesIO(init + chunk.read())
    with av.open(source) as container:
        stream = container.streams.video[0]
        stream.thread_count = 1
        if not init:
            # A seek backwards can show a scene several seconds before the
            # cursor. Only accept a keyframe within this preview interval.
            origin = stream.start_time or 0
            if sec:
                # Allow for DTS reordering and keyframes just before a boundary.
                seek = max(0, sec - 0.125)
                container.seek(
                    origin + int(seek / stream.time_base), stream=stream, backward=False
                )
        packet = next(container.demux(stream))
        if not packet.is_keyframe:
            return b""
        if not init and packet.pts is not None:
            shown = (packet.pts - origin) * stream.time_base
            if shown >= sec + interval or shown < sec - 0.25:
                return b""
            if shown < sec:
                # Decode the short lead-in instead of falling back for a few ms.
                stream.decode(packet)
                for frame in container.decode(stream):
                    shown = (frame.pts - origin) * stream.time_base
                    if shown >= sec:
                        return frame_rgb(frame) if shown < sec + interval else b""
                return b""
        # Drain the first picture without decoding a queue of following B-frames.
        frames = stream.decode(packet) or stream.decode(None)
        frame = frames[0]
        if not init and not sec <= (frame.pts - origin) * stream.time_base < sec + interval:
            return b""
        return frame_rgb(frame)


def _read_exact(stream, size: int) -> bytes | None:
    """Read *size* bytes from *stream*, returning None on EOF."""
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _worker_command() -> list[str]:
    """Return command to launch the standalone PyAV preview worker."""
    if is_frozen_build():
        return [running_executable(), "--preview-worker"]
    return [sys.executable, "-m", "steempeg.core.preview_decoder"]


def serve_stdio() -> None:
    """Run the stdio frame-decoding worker loop without importing Qt or MPV."""
    reply_fd = os.dup(1)
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull_fd, 1)
    finally:
        os.close(devnull_fd)
    out = os.fdopen(reply_fd, "wb", buffering=0)
    inp = sys.stdin.buffer if sys.stdin is not None else os.fdopen(0, "rb", closefd=False)

    media_log = os.environ.get(MEDIA_LOG_ENV_VAR)
    import av

    try:
        av.logging.set_level(av.logging.ERROR)
    except Exception:
        pass
    append_subprocess_media_log(
        media_log,
        "PyAV/timeline-worker",
        "INFO",
        f"Worker started (PyAV {getattr(av, '__version__', '?')})",
    )

    idle_timer: threading.Timer | None = None

    def _reset_idle_timer() -> None:
        nonlocal idle_timer
        if idle_timer is not None:
            idle_timer.cancel()
        idle_timer = threading.Timer(_IDLE_TIMEOUT_SEC, os._exit, args=(0,))
        idle_timer.daemon = True
        idle_timer.start()

    _reset_idle_timer()
    try:
        while True:
            header = _read_exact(inp, _HEADER.size)
            if header is None:
                break
            (size,) = _HEADER.unpack(header)
            payload = _read_exact(inp, size)
            if payload is None:
                break
            _reset_idle_timer()
            try:
                request = pickle.loads(payload)
                pixels = _read_frame(av, *request)
            except Exception as exc:
                # Unsupported streams and broken chunks use the FFmpeg fallback.
                src_name = ""
                try:
                    if isinstance(request, tuple) and request:
                        src_name = os.path.basename(str(request[0] or ""))
                except Exception:
                    pass
                append_subprocess_media_log(
                    media_log,
                    "PyAV/timeline-worker",
                    "WARNING",
                    f"Decode error ({src_name or 'unknown'}): {exc}",
                )
                pixels = b""
            try:
                out.write(_HEADER.pack(len(pixels)) + pixels)
            except (BrokenPipeError, OSError):
                break
    finally:
        if idle_timer is not None:
            idle_timer.cancel()
        try:
            out.close()
        except OSError:
            pass


class _PreviewProcess:
    """One lazy decoder shared by the main and express players, idle for at most 60s."""

    def __init__(self):
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._reply_queue: queue.Queue[bytes | None] | None = None

    def _stop(self):
        proc = self._process
        self._process = None
        self._reply_queue = None
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            except OSError:
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass

    @staticmethod
    def _reader_loop(stdout, reply_queue: queue.Queue[bytes | None]) -> None:
        try:
            while True:
                header = _read_exact(stdout, _HEADER.size)
                if header is None:
                    reply_queue.put(None)
                    return
                (size,) = _HEADER.unpack(header)
                if size > _MAX_RESPONSE_BYTES:
                    reply_queue.put(None)
                    return
                payload = _read_exact(stdout, size) if size else b""
                if payload is None:
                    reply_queue.put(None)
                    return
                reply_queue.put(payload)
        except (OSError, ValueError):
            try:
                reply_queue.put_nowait(None)
            except queue.Full:
                pass

    def _start(self):
        if self._process is not None and self._process.poll() is None:
            return False
        self._stop()
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        proc = subprocess.Popen(
            _worker_command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        reply_queue: queue.Queue[bytes | None] = queue.Queue(maxsize=1)
        self._process = proc
        self._reply_queue = reply_queue
        threading.Thread(
            target=self._reader_loop,
            args=(proc.stdout, reply_queue),
            name="TimelinePreviewReader",
            daemon=True,
        ).start()
        return True

    def warm_up(self):
        # Called from the batch thread while the user is opening a clip.
        with self._lock:
            try:
                self._start()
            except (OSError, RuntimeError):
                self._stop()
                _log.debug("[PyAV/timeline] Preview process unavailable", exc_info=True)

    def decode(self, path, init, sec, interval):
        with self._lock:
            try:
                cold = self._start()
                if cold and init:
                    # A single FFmpeg DASH seek is cheaper than waiting for
                    # Python and PyAV to import. The next request can reuse us.
                    return None
                proc = self._process
                reply_queue = self._reply_queue
                if proc is None or proc.stdin is None or reply_queue is None:
                    return None
                payload = pickle.dumps(
                    (path, init, sec, interval), protocol=pickle.HIGHEST_PROTOCOL
                )
                proc.stdin.write(_HEADER.pack(len(payload)) + payload)
                proc.stdin.flush()
                data = reply_queue.get(timeout=_DECODE_TIMEOUT_SEC)
                if data is None:
                    raise EOFError("Preview decoder exited")
                return data if len(data) == _MAX_RESPONSE_BYTES else None
            except (EOFError, OSError, RuntimeError, queue.Empty, TimeoutError):
                self._stop()
                _log.debug("[PyAV/timeline] Preview process failed", exc_info=True)
                return None


preview_process = _PreviewProcess()

if __name__ == "__main__":
    serve_stdio()
