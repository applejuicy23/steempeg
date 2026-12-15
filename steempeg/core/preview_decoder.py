"""Small RGB timeline previews. Keep PyAV and its finalizers out of Windows Qt."""
from __future__ import annotations

import io
import logging
import multiprocessing
import sys
import threading
from pathlib import Path

from steempeg.infra.paths import is_frozen_build

WIDTH, HEIGHT = 192, 108
_log = logging.getLogger(__name__)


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
                container.seek(origin + int(seek / stream.time_base), stream=stream, backward=False)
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


def _serve(connection):
    import av

    with connection:
        while connection.poll(60):
            try:
                request = connection.recv()
            except EOFError:
                return
            try:
                pixels = _read_frame(av, *request)
            except Exception:
                # Unsupported streams and broken chunks use the FFmpeg fallback.
                pixels = b""
            connection.send_bytes(pixels)


def _start_windowless(proc):
    """Keep spawn from allocating a new console after Steempeg's FreeConsole()."""
    if sys.platform != "win32" or is_frozen_build():
        proc.start()
        return

    from multiprocessing.spawn import get_executable

    # Windows multiprocessing bypasses the venv redirector. Use the GUI
    # interpreter from the same base install; spawn forwards the venv sys.path.
    pythonw = Path(getattr(sys, "_base_executable", sys.executable)).with_name("pythonw.exe")
    if not pythonw.is_file():
        # The caller can still use the existing CREATE_NO_WINDOW FFmpeg path.
        raise FileNotFoundError(pythonw)
    previous = get_executable()
    try:
        multiprocessing.set_executable(str(pythonw))
        proc.start()
    finally:
        multiprocessing.set_executable(previous)


class _PreviewProcess:
    """One lazy decoder shared by the main and express players, idle for at most 60s."""

    def __init__(self):
        self._lock = threading.Lock()
        self._process = None
        self._connection = None

    def _stop(self):
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        if self._process is not None:
            if self._process.is_alive():
                self._process.terminate()
            self._process.join(timeout=1)
            self._process = None

    def _start(self):
        if self._process is not None and self._process.is_alive():
            return False
        self._stop()
        ctx = multiprocessing.get_context("spawn")
        self._connection, child = ctx.Pipe()
        with child:
            proc = ctx.Process(target=_serve, args=(child,), daemon=True, name="TimelinePreview")
            _start_windowless(proc)
            self._process = proc
        return True

    def warm_up(self):
        # Called from the batch thread while the user is opening a clip.
        with self._lock:
            try:
                self._start()
            except (OSError, RuntimeError):
                self._stop()
                _log.debug("Preview process unavailable", exc_info=True)

    def decode(self, path, init, sec, interval):
        with self._lock:
            try:
                cold = self._start()
                if cold and init:
                    # A single FFmpeg DASH seek is cheaper than waiting for
                    # Python and PyAV to import. The next request can reuse us.
                    return None
                self._connection.send((path, init, sec, interval))
                if not self._connection.poll(4):
                    raise TimeoutError("Preview decoder timed out")
                data = self._connection.recv_bytes(WIDTH * HEIGHT * 3)
                return data if len(data) == WIDTH * HEIGHT * 3 else None
            except (EOFError, OSError, RuntimeError):
                self._stop()
                _log.debug("Preview process failed", exc_info=True)
                return None


preview_process = _PreviewProcess()
