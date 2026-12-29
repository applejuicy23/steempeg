"""Out-of-process PyAV frame streamer for ClipCard hover-to-play previews.

Keeps PyAV and its FFmpeg DLLs/finalizers isolated from the Qt/MPV process,
matching ``steempeg.core.preview_decoder``. Only one active card stream runs
at a time, muted, at thumbnail resolution, and the worker exits automatically
after 60 seconds of inactivity.
"""
from __future__ import annotations

from dataclasses import dataclass
import io
import logging
import os
from pathlib import Path
import pickle
import re
import struct
import subprocess
import sys
import threading
import time
from typing import Callable
import xml.etree.ElementTree as ET

from steempeg.core.dash import discovery
from steempeg.infra.logging import (
    MEDIA_LOG_ENV_VAR,
    append_subprocess_media_log,
    get_media_logger,
)
from steempeg.infra.paths import is_frozen_build, running_executable

_IDLE_TIMEOUT_SEC = 60.0
_DEFAULT_FPS = 18.0
_MIN_FPS = 5.0
_MAX_FPS = 24.0
_MIN_DIM = 32
_MAX_W, _MAX_H = 320, 180
_MAX_LOOPS = 20
_MAX_CONSECUTIVE_CHUNK_ERRORS = 3

_REQ_HEADER = struct.Struct("<I")
_FRAME_HEADER = struct.Struct("<IIII")
_MAX_FRAME_BYTES = _MAX_W * _MAX_H * 3

_VIDEO_EXTS = frozenset(
    {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".ts", ".flv", ".wmv", ".mpg", ".mpeg"}
)
_CHUNK_RE = re.compile(r"chunk-stream0-(\d+)\.m4s$", re.IGNORECASE)
_PERIOD_START_RE = re.compile(r"PT(?:\d+H)?(?:\d+M)?(?:[\d.]+S)?")

_log = get_media_logger()


@dataclass(frozen=True)
class CardPreviewSource:
    """Resolved media input for hover-to-play preview decoding."""

    kind: str  # "file" | "dash"
    path: str
    init_path: str = ""
    chunk_paths: tuple[str, ...] = ()
    preroll_sec: float = 0.0


def _clamp_dim(value: int, maximum: int) -> int:
    dim = max(_MIN_DIM, min(maximum, int(value or _MIN_DIM)))
    return dim if dim % 2 == 0 else max(_MIN_DIM, dim - 1)


def _clamp_fps(value: float) -> float:
    try:
        fps = float(value)
    except (TypeError, ValueError):
        return _DEFAULT_FPS
    return max(_MIN_FPS, min(_MAX_FPS, fps))


def _is_non_empty_file(path: str) -> bool:
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _format_chunk_name(template: str, rep_id: str, number: int) -> str:
    name = template.replace("$RepresentationID$", rep_id)
    match = re.search(r"\$Number([^$]*)\$", name)
    if match:
        fmt = match.group(1)
        num_str = fmt % number if fmt else str(number)
        return name[: match.start()] + num_str + name[match.end() :]
    return name.replace("$Number$", str(number))


def _parse_dash_manifest(mpd_path: str) -> tuple[str, str, str, float, int, list[float]]:
    """Return ``(rep_id, init_tmpl, chunk_tmpl, chunk_dur_sec, start_num, anchors_sec)``."""
    rep_id = "0"
    init_tmpl = ""
    chunk_tmpl = ""
    chunk_dur_sec = 3.0
    start_num = 1
    anchors: list[float] = []

    tree = ET.parse(mpd_path)
    root = tree.getroot()
    for tmpl in root.iterfind(".//{*}SegmentTemplate"):
        pto = tmpl.attrib.get("presentationTimeOffset")
        ts = tmpl.attrib.get("timescale")
        if pto is not None and ts:
            try:
                ts_val = float(ts)
                if ts_val > 0:
                    anchors.append(float(pto) / ts_val)
            except (TypeError, ValueError):
                pass

    for adapt in root.iter():
        if not adapt.tag.endswith("AdaptationSet"):
            continue
        is_video = "video" in adapt.attrib.get("mimeType", "").lower()
        if not is_video:
            for rep in adapt.iter():
                if (
                    rep.tag.endswith("Representation")
                    and "video" in rep.attrib.get("mimeType", "").lower()
                ):
                    is_video = True
                    break
        if not is_video:
            continue
        for elem in adapt.iter():
            if elem.tag.endswith("Representation"):
                rep_id = elem.attrib.get("id", rep_id)
            elif elem.tag.endswith("SegmentTemplate"):
                init_tmpl = elem.attrib.get("initialization", init_tmpl)
                chunk_tmpl = elem.attrib.get("media", chunk_tmpl)
                try:
                    ts_val = float(elem.attrib.get("timescale", 1000))
                    dur_val = float(elem.attrib.get("duration", 3000))
                    if ts_val > 0 and dur_val > 0:
                        chunk_dur_sec = dur_val / ts_val
                except (TypeError, ValueError):
                    pass
                try:
                    start_num = int(elem.attrib.get("startNumber", start_num))
                except (TypeError, ValueError):
                    pass
        break
    return rep_id, init_tmpl, chunk_tmpl, chunk_dur_sec, start_num, anchors


def _saved_clip_preroll_sec(
    clip_dir: str,
    mpd_path: str,
    anchors: list[float],
    chunk_dur_sec: float,
) -> float:
    """Compute optional start preroll for saved Steam clips with ``clip.pb``."""
    if not anchors or not (Path(clip_dir) / "clip.pb").is_file():
        return 0.0
    manifest = Path(mpd_path)
    session_mpd = (
        manifest.with_name("session.mpd")
        if manifest.name.lower() != "session.mpd"
        else manifest
    )
    if not session_mpd.is_file():
        return 0.0
    try:
        root = ET.parse(session_mpd).getroot()
        period = root.find("{*}Period")
        if period is None:
            return 0.0
        start_attr = period.get("start", "")
        if not _PERIOD_START_RE.fullmatch(start_attr):
            return 0.0
        clip_start = discovery.parse_duration_seconds(
            f'mediaPresentationDuration="{start_attr}"'
        )
        if clip_start is None or clip_start <= 0:
            return 0.0
        preroll = clip_start - min(anchors)
        if preroll <= 0.0:
            return 0.0
        return max(0.0, min(preroll, max(0.5, chunk_dur_sec * 2.0)))
    except (OSError, ET.ParseError, ValueError):
        return 0.0


def _scan_raw_dash_chunks(base_dir: str) -> tuple[str, tuple[str, ...]]:
    """Fallback lookup for ``init-stream0.m4s`` and sorted ``chunk-stream0-*.m4s``."""
    init_path = os.path.join(base_dir, "init-stream0.m4s")
    if not _is_non_empty_file(init_path):
        return "", ()
    numbered: list[tuple[int, str]] = []
    try:
        with os.scandir(base_dir) as entries:
            for entry in entries:
                match = _CHUNK_RE.match(entry.name)
                if not match:
                    continue
                try:
                    if entry.is_file() and entry.stat().st_size > 0:
                        numbered.append((int(match.group(1)), entry.path))
                except OSError:
                    continue
    except OSError:
        return "", ()
    if not numbered:
        return "", ()
    numbered.sort(key=lambda item: item[0])
    return init_path, tuple(path for _num, path in numbered)


def _resolve_dash_source(clip_dir: str) -> CardPreviewSource | None:
    mpds = discovery.find_mpd_paths_readonly(clip_dir)
    if mpds:
        mpd_path = mpds[0]
        base_dir = os.path.dirname(mpd_path)
        try:
            rep_id, init_tmpl, chunk_tmpl, chunk_dur, start_num, anchors = (
                _parse_dash_manifest(mpd_path)
            )
        except (OSError, ET.ParseError):
            rep_id, init_tmpl, chunk_tmpl, chunk_dur, start_num, anchors = (
                "0", "", "", 3.0, 1, [],
            )

        init_path = ""
        chunk_paths: tuple[str, ...] = ()
        if init_tmpl and chunk_tmpl:
            cand_init = os.path.join(base_dir, init_tmpl.replace("$RepresentationID$", rep_id))
            if _is_non_empty_file(cand_init):
                init_path = cand_init
                found: list[tuple[int, str]] = []
                # Discover real chunk files matching template prefix without guessing max.
                probe_name = _format_chunk_name(chunk_tmpl, rep_id, start_num)
                prefix = re.split(r"\d+", os.path.basename(probe_name), maxsplit=1)[0]
                ext = os.path.splitext(probe_name)[1].lower()
                try:
                    with os.scandir(base_dir) as entries:
                        for entry in entries:
                            name = entry.name
                            if not name.startswith(prefix) or not name.lower().endswith(ext):
                                continue
                            nums = re.findall(r"\d+", name[len(prefix) :])
                            if not nums:
                                continue
                            num = int(nums[-1])
                            if num < start_num:
                                continue
                            try:
                                if entry.is_file() and entry.stat().st_size > 0:
                                    found.append((num, entry.path))
                            except OSError:
                                continue
                except OSError:
                    found = []
                if found:
                    found.sort(key=lambda item: item[0])
                    chunk_paths = tuple(path for _n, path in found)

        if not init_path or not chunk_paths:
            init_path, chunk_paths = _scan_raw_dash_chunks(base_dir)
        if init_path and chunk_paths:
            preroll = _saved_clip_preroll_sec(clip_dir, mpd_path, anchors, chunk_dur)
            return CardPreviewSource(
                kind="dash",
                path=clip_dir,
                init_path=init_path,
                chunk_paths=chunk_paths,
                preroll_sec=preroll,
            )

    # No MPD: check clip root and immediate subdirectories for raw Steam DASH chunks.
    init_path, chunk_paths = _scan_raw_dash_chunks(clip_dir)
    if init_path and chunk_paths:
        return CardPreviewSource(
            kind="dash", path=clip_dir, init_path=init_path, chunk_paths=chunk_paths
        )
    try:
        with os.scandir(clip_dir) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                init_path, chunk_paths = _scan_raw_dash_chunks(entry.path)
                if init_path and chunk_paths:
                    return CardPreviewSource(
                        kind="dash",
                        path=clip_dir,
                        init_path=init_path,
                        chunk_paths=chunk_paths,
                    )
    except OSError:
        pass
    return None


def resolve_card_preview_source(media_path: str) -> CardPreviewSource | None:
    """Resolve a library clip folder or flat video file into a preview source."""
    if not media_path:
        return None
    if os.path.isdir(media_path):
        return _resolve_dash_source(media_path)
    if os.path.isfile(media_path):
        ext = os.path.splitext(media_path)[1].lower()
        if ext in _VIDEO_EXTS:
            return CardPreviewSource(kind="file", path=media_path)
    return None


def frame_rgb_cover(frame, target_w: int, target_h: int) -> bytes:
    """Scale preserving aspect ratio (cover) and center-crop to exact RGB24 bytes."""
    tw = max(1, int(target_w))
    th = max(1, int(target_h))
    src_w = int(getattr(frame, "width", 0) or 0)
    src_h = int(getattr(frame, "height", 0) or 0)
    if src_w <= 0 or src_h <= 0:
        return b""

    scale = max(tw / float(src_w), th / float(src_h))
    scaled_w = max(tw, int(round(src_w * scale)))
    scaled_h = max(th, int(round(src_h * scale)))
    rgb = frame.reformat(width=scaled_w, height=scaled_h, format="rgb24")
    plane = rgb.planes[0]
    stride = int(plane.line_size)
    data = memoryview(plane)

    x0 = max(0, (scaled_w - tw) // 2)
    y0 = max(0, (scaled_h - th) // 2)
    row_bytes = tw * 3
    if x0 == 0 and y0 == 0 and stride == row_bytes and scaled_h == th:
        return bytes(data[: row_bytes * th])

    x_byte = x0 * 3
    return b"".join(
        bytes(data[(y0 + y) * stride + x_byte : (y0 + y) * stride + x_byte + row_bytes])
        for y in range(th)
    )


def _read_exact(stream, size: int) -> bytes | None:
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _write_frame(out, write_lock: threading.Lock, gen: int, w: int, h: int, data: bytes) -> bool:
    header = _FRAME_HEADER.pack(gen, w, h, len(data))
    try:
        with write_lock:
            out.write(header)
            if data:
                out.write(data)
            out.flush()
        return True
    except (BrokenPipeError, OSError, ValueError):
        return False


def _stream_file(
    av,
    source: CardPreviewSource,
    gen: int,
    width: int,
    height: int,
    fps: float,
    cancel_event: threading.Event,
    emit: Callable[[int, int, int, bytes], bool],
) -> None:
    step = 1.0 / fps
    for _loop in range(_MAX_LOOPS):
        if cancel_event.is_set():
            return
        emitted_any = False
        first_pts: float | None = None
        next_emit_t = 0.0
        frame_idx = 0
        start_wall = time.monotonic()
        try:
            with av.open(source.path) as container:
                if not container.streams.video:
                    break
                stream = container.streams.video[0]
                stream.thread_count = 2
                time_base = float(stream.time_base) if stream.time_base else (1.0 / 30.0)
                avg_rate = float(stream.average_rate) if stream.average_rate else 30.0
                if avg_rate <= 0:
                    avg_rate = 30.0
                for frame in container.decode(stream):
                    if cancel_event.is_set():
                        return
                    if frame.pts is not None:
                        raw_t = float(frame.pts) * time_base
                    else:
                        raw_t = frame_idx / avg_rate
                    frame_idx += 1
                    if first_pts is None:
                        first_pts = raw_t
                    media_t = max(0.0, raw_t - first_pts)
                    if media_t + 1e-4 < next_emit_t:
                        continue
                    wait_s = media_t - (time.monotonic() - start_wall)
                    while wait_s > 0.002:
                        if cancel_event.wait(timeout=min(0.02, wait_s)):
                            return
                        wait_s = media_t - (time.monotonic() - start_wall)
                    pixels = frame_rgb_cover(frame, width, height)
                    if not pixels:
                        continue
                    if not emit(gen, width, height, pixels):
                        return
                    emitted_any = True
                    next_emit_t = max(next_emit_t + step, media_t + step * 0.5)
        except Exception:
            if not emitted_any:
                break
        if not emitted_any:
            break


def _stream_dash(
    av,
    source: CardPreviewSource,
    gen: int,
    width: int,
    height: int,
    fps: float,
    cancel_event: threading.Event,
    emit: Callable[[int, int, int, bytes], bool],
) -> None:
    try:
        with open(source.init_path, "rb") as fh:
            init_bytes = fh.read()
    except OSError:
        return
    if not init_bytes:
        return

    step = 1.0 / fps
    for _loop in range(_MAX_LOOPS):
        if cancel_event.is_set():
            return
        emitted_any = False
        consecutive_errors = 0
        start_wall = time.monotonic()
        chunk_base_t = 0.0
        next_emit_t = 0.0

        for idx, chunk_path in enumerate(source.chunk_paths):
            if cancel_event.is_set():
                return
            try:
                with open(chunk_path, "rb") as cf:
                    chunk_bytes = cf.read()
            except OSError:
                consecutive_errors += 1
                if consecutive_errors >= _MAX_CONSECUTIVE_CHUNK_ERRORS:
                    break
                continue
            if not chunk_bytes:
                continue

            chunk_first_pts: float | None = None
            chunk_last_rel_t = 0.0
            chunk_frame_idx = 0
            chunk_ok = False
            try:
                with av.open(io.BytesIO(init_bytes + chunk_bytes)) as container:
                    if not container.streams.video:
                        consecutive_errors += 1
                        if consecutive_errors >= _MAX_CONSECUTIVE_CHUNK_ERRORS:
                            break
                        continue
                    stream = container.streams.video[0]
                    stream.thread_count = 2
                    time_base = float(stream.time_base) if stream.time_base else (1.0 / 30.0)
                    avg_rate = float(stream.average_rate) if stream.average_rate else 30.0
                    if avg_rate <= 0:
                        avg_rate = 30.0
                    preroll = source.preroll_sec if idx == 0 else 0.0
                    preroll_origin: float | None = None

                    for frame in container.decode(stream):
                        if cancel_event.is_set():
                            return
                        chunk_ok = True
                        if frame.pts is not None:
                            raw_t = float(frame.pts) * time_base
                        else:
                            raw_t = chunk_frame_idx / avg_rate
                        chunk_frame_idx += 1
                        if chunk_first_pts is None:
                            chunk_first_pts = raw_t
                        rel_from_chunk = max(0.0, raw_t - chunk_first_pts)
                        if preroll > 0.0 and rel_from_chunk + 1e-4 < preroll:
                            continue
                        if preroll_origin is None:
                            preroll_origin = rel_from_chunk
                        rel_t = max(0.0, rel_from_chunk - preroll_origin)
                        chunk_last_rel_t = max(chunk_last_rel_t, rel_t)
                        media_t = chunk_base_t + rel_t
                        if media_t + 1e-4 < next_emit_t:
                            continue
                        wait_s = media_t - (time.monotonic() - start_wall)
                        while wait_s > 0.002:
                            if cancel_event.wait(timeout=min(0.02, wait_s)):
                                return
                            wait_s = media_t - (time.monotonic() - start_wall)
                        pixels = frame_rgb_cover(frame, width, height)
                        if not pixels:
                            continue
                        if not emit(gen, width, height, pixels):
                            return
                        emitted_any = True
                        next_emit_t = max(next_emit_t + step, media_t + step * 0.5)
                    if chunk_ok:
                        consecutive_errors = 0
                        chunk_base_t += chunk_last_rel_t + (1.0 / avg_rate)
            except Exception:
                consecutive_errors += 1
                if consecutive_errors >= _MAX_CONSECUTIVE_CHUNK_ERRORS:
                    break
                continue
        if not emitted_any:
            break


def _worker_command() -> list[str]:
    """Return command to launch the standalone card hover-preview worker."""
    if is_frozen_build():
        return [running_executable(), "--card-preview-worker"]
    return [sys.executable, "-m", "steempeg.core.card_preview_decoder"]


def serve_stdio() -> None:
    """Run the stdio streaming decoder loop without importing Qt or MPV."""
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
        "PyAV/card-worker",
        "INFO",
        f"Worker started (PyAV {getattr(av, '__version__', '?')})",
    )

    state_lock = threading.Lock()
    write_lock = threading.Lock()
    work_event = threading.Event()
    cancel_event = threading.Event()
    quit_event = threading.Event()
    state: dict[str, object] = {"request": None, "active_gen": 0}
    idle_timer_box: list[threading.Timer | None] = [None]

    def _cancel_idle() -> None:
        timer = idle_timer_box[0]
        idle_timer_box[0] = None
        if timer is not None:
            timer.cancel()

    def _arm_idle() -> None:
        _cancel_idle()
        timer = threading.Timer(_IDLE_TIMEOUT_SEC, os._exit, args=(0,))
        timer.daemon = True
        idle_timer_box[0] = timer
        timer.start()

    def _reader() -> None:
        try:
            while not quit_event.is_set():
                header = _read_exact(inp, _REQ_HEADER.size)
                if header is None:
                    break
                (size,) = _REQ_HEADER.unpack(header)
                payload = _read_exact(inp, size)
                if payload is None:
                    break
                try:
                    msg = pickle.loads(payload)
                except Exception:
                    continue
                if not isinstance(msg, tuple) or not msg:
                    continue
                cmd = msg[0]
                if cmd == "start" and len(msg) >= 6:
                    _, gen, media_path, w, h, fps = msg[:6]
                    with state_lock:
                        state["active_gen"] = int(gen)
                        state["request"] = (
                            int(gen),
                            str(media_path or ""),
                            _clamp_dim(int(w), _MAX_W),
                            _clamp_dim(int(h), _MAX_H),
                            _clamp_fps(float(fps)),
                        )
                        cancel_event.set()
                        work_event.set()
                elif cmd == "stop" and len(msg) >= 2:
                    stop_gen = int(msg[1])
                    with state_lock:
                        active_gen = int(state["active_gen"])  # type: ignore[arg-type]
                        if stop_gen == 0 or stop_gen == active_gen:
                            state["request"] = None
                            cancel_event.set()
                elif cmd == "quit":
                    break
        finally:
            quit_event.set()
            cancel_event.set()
            work_event.set()

    def _emit(gen: int, w: int, h: int, pixels: bytes) -> bool:
        return _write_frame(out, write_lock, gen, w, h, pixels)

    reader_thread = threading.Thread(target=_reader, name="CardPreviewCmdReader", daemon=True)
    reader_thread.start()
    _arm_idle()

    try:
        while not quit_event.is_set():
            work_event.wait(timeout=1.0)
            if quit_event.is_set():
                break
            with state_lock:
                req = state["request"]
                state["request"] = None
                work_event.clear()
                if req is None:
                    continue
                cancel_event.clear()
                gen, media_path, width, height, fps = req  # type: ignore[misc]

            _cancel_idle()
            try:
                source = resolve_card_preview_source(media_path)
                if source is None:
                    _emit(gen, 0, 0, b"")
                elif source.kind == "dash":
                    _stream_dash(av, source, gen, width, height, fps, cancel_event, _emit)
                else:
                    _stream_file(av, source, gen, width, height, fps, cancel_event, _emit)
                if not cancel_event.is_set():
                    _emit(gen, 0, 0, b"")
            except Exception as exc:
                append_subprocess_media_log(
                    media_log,
                    "PyAV/card-worker",
                    "WARNING",
                    f"Preview decode error ({os.path.basename(media_path)}): {exc}",
                )
                if not cancel_event.is_set():
                    _emit(gen, 0, 0, b"")
            finally:
                with state_lock:
                    has_next = state["request"] is not None
                if not has_next and not quit_event.is_set():
                    _arm_idle()
    finally:
        _cancel_idle()
        try:
            out.close()
        except OSError:
            pass


class CardPreviewProcess:
    """Lazy subprocess manager streaming RGB frames to a callback."""

    def __init__(self, on_frame: Callable[[int, int, int, bytes], None]) -> None:
        self._on_frame = on_frame
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._shut_down = False

    def _stop_proc(self) -> None:
        proc = self._process
        self._process = None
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
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            except OSError:
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass

    def _reader_loop(self, proc: subprocess.Popen) -> None:
        stdout = proc.stdout
        if stdout is None:
            return
        try:
            while True:
                header = _read_exact(stdout, _FRAME_HEADER.size)
                if header is None:
                    return
                gen, w, h, size = _FRAME_HEADER.unpack(header)
                if size > _MAX_FRAME_BYTES:
                    return
                payload = _read_exact(stdout, size) if size else b""
                if payload is None:
                    return
                if size and size != w * h * 3:
                    continue
                try:
                    self._on_frame(gen, w, h, payload)
                except Exception:
                    _log.debug("[PyAV/card] Card preview frame callback failed", exc_info=True)
        except (OSError, ValueError):
            return

    def _ensure_started(self) -> subprocess.Popen | None:
        if self._shut_down:
            return None
        if self._process is not None and self._process.poll() is None:
            return self._process
        self._stop_proc()
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            proc = subprocess.Popen(
                _worker_command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except (OSError, RuntimeError):
            _log.debug("[PyAV/card] Card preview worker failed to start", exc_info=True)
            return None
        self._process = proc
        threading.Thread(
            target=self._reader_loop,
            args=(proc,),
            name="CardPreviewFrameReader",
            daemon=True,
        ).start()
        return proc

    def _send(self, msg: tuple, *, spawn: bool) -> bool:
        with self._lock:
            proc = self._ensure_started() if spawn else self._process
            if proc is None or proc.poll() is not None or proc.stdin is None:
                return False
            try:
                payload = pickle.dumps(msg, protocol=pickle.HIGHEST_PROTOCOL)
                proc.stdin.write(_REQ_HEADER.pack(len(payload)) + payload)
                proc.stdin.flush()
                return True
            except (BrokenPipeError, OSError, ValueError):
                self._stop_proc()
                return False

    def warm_up(self) -> None:
        """Start the idle worker early so Python and PyAV finish importing ahead of dwell."""
        with self._lock:
            self._ensure_started()

    def start_stream(
        self,
        gen: int,
        media_path: str,
        width: int,
        height: int,
        fps: float = _DEFAULT_FPS,
    ) -> bool:
        """Start streaming frames for *media_path* under generation id *gen*."""
        return self._send(
            ("start", int(gen), str(media_path or ""), int(width), int(height), float(fps)),
            spawn=True,
        )

    def stop_stream(self, gen: int = 0) -> None:
        """Cancel the active stream without killing the idle worker."""
        self._send(("stop", int(gen)), spawn=False)

    def shutdown(self) -> None:
        """Terminate the preview worker subprocess cleanly."""
        with self._lock:
            self._shut_down = True
            proc = self._process
            if proc is not None and proc.poll() is None and proc.stdin is not None:
                try:
                    payload = pickle.dumps(("quit", 0), protocol=pickle.HIGHEST_PROTOCOL)
                    proc.stdin.write(_REQ_HEADER.pack(len(payload)) + payload)
                    proc.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    pass
            self._stop_proc()


if __name__ == "__main__":
    serve_stdio()
