"""The background render worker: a QThread that drives FFmpeg to produce the output clip.

Receives every render parameter (including the ffmpeg executable path) through its
constructor, so it carries no reference back to the application or its widgets. The
Qt-free command-building and execution logic will later move into render/command.py
and render/job.py; for now the whole worker lives here in the Qt layer.
"""
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import time
from threading import Lock

import psutil

from PySide6.QtCore import QThread, Signal

from steempeg.core.capabilities import vaapi_device, vaapi_software_encoder
from steempeg.render.output_formats import build_audio_args, is_original_video_export, video_encoder_extra_args
from steempeg.render import pro_encoding as pro
from steempeg.render.gpu_decode import (
    ffprobe_beside,
    probe_nvdec_source,
    promote_nvdec_command,
)
from steempeg.render.multi_trim import (
    build_multi_trim_filter_complex,
    build_multi_trim_input_args,
    normalize_sequence_ranges,
    probe_media_streams,
    separate_clip_output_path,
    slice_ranges_for_mpds,
    total_trim_duration_sec,
)
from steempeg.core.dash.mpd import estimate_render_duration_sec
from steempeg.core.dash.repair import DASH_COPY_TIMESTAMP_FILTER
from steempeg.render.quality_presets import is_direct_copy_text, is_original_reencode_text


def _popen_cmdline(cmd: str | list[str], *, cwd: str | None, creation_flags: int, priority: str = "normal", **kwargs):
    """Run a Windows-style quoted command line on any OS.

    On Windows, ``Popen(string, shell=False)`` is a command line. On POSIX the
    same call treats the entire string as argv[0] and fails with ENOENT.
    """
    from steempeg.infra.render_priority import popen_render_command

    return popen_render_command(cmd, cwd=cwd, creation_flags=creation_flags,
                                priority=priority, **kwargs)


def _bitrate_to_kbps(value: object, default: int = 1500) -> int:
    """Parse FFmpeg-style bitrate values (e.g. ``1500k``, ``1M``, ``2.5M``, ``1500``) to kbps."""
    text = str(value or "").strip()
    if not text:
        return default
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kKmM]?)", text)
    if not match:
        return default
    try:
        amount = float(match.group(1))
    except ValueError:
        return default
    if amount <= 0:
        return default
    unit = match.group(2).lower()
    if unit == "m":
        return max(100, int(round(amount * 1000.0)))
    return max(100, int(round(amount)))


class _VaapiEncodeFailed(RuntimeError):
    pass


class _OriginalCopyFailed(RuntimeError):
    pass


_COPY_TIMELINE_ERROR = re.compile(
    r"non[- ]monoton\w*.*\bdts\b|\bdts\b.*out of order|corrupt(?:ed)? (?:input )?packet",
    re.IGNORECASE,
)
_FFMPEG_PROGRESS_KEY = re.compile(
    r"frame|fps|stream_\d+_\d+_q|bitrate|total_size|out_time(?:_us|_ms)?|"
    r"dup_frames|drop_frames|speed|progress"
)


def _copy_timeline_ok(info: dict, expected_seconds: float) -> bool:
    """Only publish a one-pass MP4 when its track and container clocks agree."""
    video = info.get("video") or {}
    audio = info.get("audio")
    try:
        duration = float(video["duration"])
        start = float(video["start_time"])
        end = start + duration
        if not (math.isfinite(duration) and duration > 0 and 0 <= start <= 0.1):
            return False
        # Chunk count rounds up to the last three-second Steam fragment.
        if expected_seconds > 0 and abs(duration - expected_seconds) > 3.5:
            return False
        if audio:
            audio_start = float(audio["start_time"])
            audio_end = audio_start + float(audio["duration"])
            # Steam's final AAC chunk typically extends ~0.2s past the last
            # video frame; allow small framing differences while rejecting real
            # start skew or trailing audio tails.
            if not (abs(start - audio_start) <= 0.1 and abs(end - audio_end) <= 0.35):
                return False
            media_start = min(start, audio_start)
            media_end = max(end, audio_end)
        else:
            media_start = start
            media_end = end
        media_span = media_end - media_start
        fmt_dur = float(info["format"]["duration"])
        return abs(fmt_dur - media_span) <= 0.1 and abs(fmt_dur - duration) <= 0.35
    except (KeyError, TypeError, ValueError):
        return False


def _detect_dead_opening_cut_sec(
    ffprobe_exe: str,
    media_path: str,
    v_start: float,
    a_start: float,
    *,
    run=None,
) -> float | None:
    """Return a clean keyframe cut time when video stalls before late audio starts.

    Steam captures with an A/V start offset often emit an orphan keyframe at
    ``0.0s`` followed by a 1.5–2.1s frozen gap before continuous video and audio
    begin together. When the opening is genuinely continuous (no stall), return
    ``None`` so the caller falls back to prepending leading silence instead.
    """
    try:
        av_delta = float(a_start) - float(v_start)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(av_delta) and av_delta > 0.1):
        return None

    window = min(float(a_start) + 5.0, 20.0)
    argv = [
        ffprobe_exe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "packet=pts_time,dts_time,flags",
        "-read_intervals",
        f"0%{window:.3f}",
        "-of",
        "json",
        media_path,
    ]
    try:
        if run is not None:
            raw = run(argv)
        else:
            raw = subprocess.check_output(
                argv,
                text=True,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if sys.platform == "win32" else 0,
                timeout=15,
            )
        payload = json.loads(raw or "{}")
    except Exception:
        return None

    frames: list[tuple[float, bool]] = []
    for pkt in payload.get("packets") or []:
        pts_raw = pkt.get("pts_time")
        if pts_raw in (None, "", "N/A"):
            continue
        try:
            pts = float(pts_raw)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(pts):
            continue
        flags = str(pkt.get("flags") or "")
        frames.append((pts, "K" in flags))

    if len(frames) < 4:
        return None
    frames.sort(key=lambda item: item[0])

    max_leading_gap = 0.0
    for idx in range(len(frames) - 1):
        pts = frames[idx][0]
        if pts < a_start + 0.25:
            gap = frames[idx + 1][0] - pts
            if gap > max_leading_gap:
                max_leading_gap = gap

    pre_audio_count = sum(1 for pts, _ in frames if pts < a_start)
    leading_fps = pre_audio_count / av_delta
    if not (max_leading_gap >= 0.25 or (av_delta >= 0.4 and leading_fps < 5.0)):
        return None

    max_pts = a_start + 3.5

    def _find_clean_keyframe(min_pts: float) -> int | None:
        for idx, (pts, is_kf) in enumerate(frames):
            if not is_kf or pts < min_pts or pts > max_pts:
                continue
            if idx + 1 < len(frames) and frames[idx + 1][0] - pts >= 0.25:
                continue
            return idx
        return None

    kf_idx = _find_clean_keyframe(a_start - 0.02)
    if kf_idx is None:
        kf_idx = _find_clean_keyframe(a_start - 0.05)
    if kf_idx is None:
        return None

    kf_pts = frames[kf_idx][0]
    next_kf_pts = next(
        (pts for pts, is_kf in frames[kf_idx + 1 :] if is_kf),
        None,
    )
    if next_kf_pts is not None:
        return min(kf_pts + 0.001, (kf_pts + next_kf_pts) / 2.0)
    return kf_pts + 0.001


def _build_direct_copy_remux_cmd(
    ffmpeg_exe: str,
    safe_in: str,
    safe_out: str,
    *,
    probe_info: dict | None = None,
    mute_audio: bool = False,
    audio_format: str = "Copy",
    audio_bitrate_kbps: str = "192k",
    dead_opening_cut_sec: float | None = None,
) -> tuple[str, str]:
    """Build Stage-2 Direct Copy finalize command with A/V alignment and ``-shortest``.

    Returns ``(cmd, mode)`` where ``mode`` is one of ``"trim_early_audio"``,
    ``"trim_dead_opening"``, ``"delay_late_audio"``, or ``"copy_shortest"``.
    """
    ext = os.path.splitext(safe_out)[1].lower()
    faststart = "-movflags +faststart " if ext in {".mp4", ".m4v", ".mov"} else ""

    v_start: float | None = None
    a_start: float | None = None
    if probe_info and not mute_audio:
        video = probe_info.get("video") or {}
        audio = probe_info.get("audio") or {}
        if video and audio:
            try:
                vs = float(video["start_time"])
                as_ = float(audio["start_time"])
                if math.isfinite(vs) and math.isfinite(as_):
                    v_start, a_start = vs, as_
            except (KeyError, TypeError, ValueError):
                pass

    if v_start is not None and a_start is not None:
        av_delta = a_start - v_start
        if av_delta < -0.1 and v_start > 0.05:
            # Audio starts earlier than video: drop orphan leading audio while
            # shifting video to 0.000s so both streams start in sync losslessly.
            cmd = (
                f'"{ffmpeg_exe}" -itsoffset {-v_start:.6f} -i "{safe_in}" '
                f'-ss {v_start:.6f} -i "{safe_in}" '
                f"-map 0:v:0 -map 1:a:0 -c copy -shortest "
                f"-avoid_negative_ts make_zero -fflags +genpts {faststart}"
                f'-y "{safe_out}"'
            )
            return cmd, "trim_early_audio"
        if av_delta > 0.1:
            if (
                dead_opening_cut_sec is not None
                and math.isfinite(dead_opening_cut_sec)
                and dead_opening_cut_sec > 0
            ):
                # Steam A/V offset clip with a frozen opening gap: trim cleanly
                # at the first live keyframe once audio starts so playback begins
                # immediately with video and audio in sync.
                cmd = (
                    f'"{ffmpeg_exe}" -ss {dead_opening_cut_sec:.6f} -i "{safe_in}" '
                    f"-map 0:v:0 -map 0:a:0 -c copy -shortest "
                    f"-avoid_negative_ts make_zero -fflags +genpts {faststart}"
                    f'-y "{safe_out}"'
                )
                return cmd, "trim_dead_opening"
            # Audio starts later than video: keep video lossless (-c:v copy)
            # and prepend exact leading silence via anullsrc + concat (avoids
            # FFmpeg adelay deadlocks on MKV inputs with sparse/offset audio).
            v_shift = f"-itsoffset {-v_start:.6f} " if v_start > 0.05 else ""
            audio_meta = (probe_info or {}).get("audio") or {}
            try:
                sr = int(audio_meta.get("sample_rate") or 48000)
                if sr <= 0:
                    sr = 48000
            except (TypeError, ValueError):
                sr = 48000
            try:
                ch = int(audio_meta.get("channels") or 2)
            except (TypeError, ValueError):
                ch = 2
            cl = "mono" if ch == 1 else "stereo"
            eff_audio_fmt = "AAC" if audio_format == "Copy" else audio_format
            reencode_audio = build_audio_args(eff_audio_fmt, audio_bitrate_kbps, False).strip()
            fc = (
                f"[0:a:0]aformat=sample_rates={sr}:channel_layouts={cl},asetpts=PTS-STARTPTS[a0];"
                f"[1:a:0][a0]concat=n=2:v=0:a=1[aout]"
            )
            cmd = (
                f'"{ffmpeg_exe}" {v_shift}-i "{safe_in}" '
                f'-f lavfi -t {av_delta:.6f} -i anullsrc=channel_layout={cl}:sample_rate={sr} '
                f'-filter_complex "{fc}" -map 0:v:0 -map "[aout]" '
                f"-c:v copy {reencode_audio} -shortest -avoid_negative_ts make_zero {faststart}"
                f'-y "{safe_out}"'
            )
            return cmd, "delay_late_audio"

    cmd = (
        f'"{ffmpeg_exe}" -i "{safe_in}" '
        f"-map 0:v:0 -map 0:a:0? -c copy -shortest "
        f"-avoid_negative_ts make_zero -fflags +genpts {faststart}"
        f'-y "{safe_out}"'
    )
    return cmd, "copy_shortest"


class RenderThread(QThread):
    progress_signal = Signal(str)  
    finished_signal = Signal(bool, str, str) 

    def __init__(
        self,
        mpd_paths,
        quality_text,
        output_file,
        ffmpeg_exe,
        save_dir,
        selected_encoder,
        video_bitrate,
        fps_text,
        audio_only,
        mute_audio,
        audio_format,
        audio_bitrate_kbps,
        target_scale_h=-1,
        trim_start_sec=-1.0,
        trim_duration_sec=-1.0,
        encode_speed="balanced",
        *,
        trim_ranges=None,
        trim_export_mode="joined",
        rate_control=pro.RATE_BITRATE,
        quality_value=-1,
        two_pass=False,
        ten_bit=False,
        preset="",
        tune="",
        keyint_frames=0,
        gpu_decode=False,
        process_priority="normal",
        smart_renderer=True,
        deep_verify=False,
        encoder_device_id="",
    ):
        super().__init__()
        self.process_priority = process_priority
        self.smart_renderer = smart_renderer
        self._last_copy_probe_info: dict | None = None
        self.deep_verify = bool(deep_verify)
        self.encoder_device_id = str(encoder_device_id or "").strip()
        self._gpu_decode_enabled = bool(gpu_decode)
        self._nvdec_probed = False
        self._nvdec_color_suffix = ""
        self._nvdec_source_width = 0
        self._nvdec_source_height = 0
        self._nvdec_announced = False
        self.rate_control = pro.normalize_rate_control(rate_control)
        self.quality_value = quality_value
        self.two_pass = bool(two_pass)
        self.ten_bit = bool(ten_bit)
        self.preset = str(preset or "")
        self.tune = str(tune or "")
        self.keyint_frames = int(keyint_frames or 0)
        self.target_scale_h = target_scale_h 
        self.trim_start_sec = trim_start_sec
        self.trim_duration_sec = trim_duration_sec
        self.trim_ranges = normalize_sequence_ranges(trim_ranges)
        self.trim_export_mode = (
            "separate"
            if str(trim_export_mode or "").strip().lower() == "separate"
            else "joined"
        )
        self.produced_output_files: list[str] = []
        self.produced_output_durations: list[tuple[str, float]] = []
        self.mpd_paths = mpd_paths
        self.quality_text = quality_text
        self.output_file = output_file
        self.ffmpeg_exe = ffmpeg_exe
        self.save_dir = save_dir
        
        self.selected_encoder = selected_encoder
        self.video_bitrate = video_bitrate
        self.fps_text = fps_text
        self.encode_speed = encode_speed
        
        self.audio_only = audio_only
        self.mute_audio = mute_audio
        self.audio_format = audio_format
        self.audio_bitrate_kbps = audio_bitrate_kbps
        
        self.target_scale_h = target_scale_h
        
        self.is_cancelled = False
        self.is_paused = False
        self._pause_started_monotonic: float | None = None
        self._paused_seconds: float = 0.0
        self.current_process = None
        self._active_processes = set()
        self._process_lock = Lock()
        self._can_pause_process = False
        self._process_has_children = False
        self.last_original_stats: dict | None = None
        self.copy_durations: tuple[float, float, float] | None = None
        self._last_repair_error = ""

    @staticmethod
    def _parse_ffmpeg_time_hms(line: str) -> float | None:
        match = re.search(r"time=(\d{2}):(\d{2}):(\d{2}\.\d+)", line)
        if not match:
            return None
        h, m, s = float(match.group(1)), float(match.group(2)), float(match.group(3))
        return h * 3600 + m * 60 + s

    @staticmethod
    def _parse_ffmpeg_duration_hms(line: str) -> float | None:
        match = re.search(r"Duration: (\d{2}):(\d{2}):(\d{2}\.\d+)", line)
        if not match:
            return None
        h, m, s = float(match.group(1)), float(match.group(2)), float(match.group(3))
        return h * 3600 + m * 60 + s

    def _report_part_progress(self, part_index: int, part_count: int, percent: float) -> None:
        label = f"Rendering (Part {part_index + 1}/{part_count})" if part_count > 1 else "Rendering"
        self.progress_signal.emit(f"{label} ({percent:.1f}%)")

    def _emit_part_progress(
        self,
        part_index: int,
        part_count: int,
        current_sec: float,
        duration_sec: float,
        last_pct: list,
        step: int = 0,
        steps: int = 1,
    ) -> None:
        if duration_sec <= 0:
            return
        run_frac = min(1.0, max(0.0, current_sec / duration_sec))
        part_frac = (step + run_frac) / max(1, steps)
        overall = ((part_index + part_frac) / part_count) * 100.0
        overall = min(99.9, overall)
        if last_pct and abs(overall - last_pct[0]) < 0.4:
            return
        last_pct[:] = [overall]
        self._report_part_progress(part_index, part_count, overall)

    def _start_ffmpeg(
        self, cmd: str | list[str], *, cwd: str, creation_flags: int,
        can_pause: bool = False, env: dict[str, str] | None = None, has_children: bool = False,
    ) -> subprocess.Popen:
        self._check_cancelled()
        process = _popen_cmdline(
            cmd,
            cwd=cwd,
            creation_flags=creation_flags,
            priority=self.process_priority,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
            encoding="utf-8",
            errors="ignore",
            env=env,
        )
        with self._process_lock:
            self.current_process = process
            self._active_processes.add(process)
            cancelled = self.is_cancelled
            self._can_pause_process = can_pause and not cancelled
            self._process_has_children = has_children
        # Cancel may have arrived while Windows was creating the process.
        if cancelled:
            self._kill_ffmpeg(process, has_children=has_children)
        return process

    def _wait_ffmpeg(self, process: subprocess.Popen) -> None:
        with self._process_lock:
            self._can_pause_process = False
        try:
            process.wait()
        finally:
            if process.stdout is not None:
                try:
                    process.stdout.close()
                except OSError:
                    pass
            with self._process_lock:
                self._active_processes.discard(process)
                if self.current_process is process:
                    self.current_process = None
                self.is_paused = False
                self._process_has_children = False

    def _check_cancelled(self) -> None:
        if self.is_cancelled:
            raise RuntimeError("Render cancelled by user.")

    @staticmethod
    def _kill_ffmpeg(process: subprocess.Popen, *, has_children: bool = False) -> None:
        if process.poll() is not None:
            return
        if has_children:
            from steempeg.infra.process import kill_process_tree

            kill_process_tree(process, label="edgecut")
            if process.poll() is not None:
                return
        try:
            # Use the existing process handle, including for a suspended child.
            process.kill()
        except OSError:
            if process.poll() is None:
                logging.warning("Direct FFmpeg termination failed for PID %s", process.pid, exc_info=True)
                from steempeg.infra.process import kill_process_tree

                kill_process_tree(process, label="ffmpeg")

    def _run_part_command(
        self,
        cmd: str,
        *,
        cwd: str,
        creation_flags: int,
        part_index: int,
        expected_duration: float,
        step: int,
        steps: int,
        watch_copy: bool = False,
        lock_progress_duration: bool = False,
    ) -> None:
        """Run one ffmpeg invocation for a part; raise on cancel / failure."""
        logging.debug(f"FFmpeg cmd for part {part_index} ({step + 1}/{steps}): {cmd}")
        started = time.monotonic()
        process = self._start_ffmpeg(cmd, cwd=cwd, creation_flags=creation_flags, can_pause=True)

        progress_duration = expected_duration
        last_ffmpeg_output = []
        last_emitted_pct: list[float] = []
        copy_error = None

        for line in process.stdout:
            if self.is_cancelled:
                break

            clean_line = line.strip()
            if watch_copy and copy_error is None and _COPY_TIMELINE_ERROR.search(clean_line):
                copy_error = clean_line
            if "Lsize=" in clean_line:
                # FFmpeg wrote its trailer and is exiting. Keep Pause from
                # suspending the last thread before the process can signal exit.
                with self._process_lock:
                    self._can_pause_process = False
            if clean_line:
                logging.debug(f"[FFmpeg] {clean_line}")
                last_ffmpeg_output.append(clean_line)
                if len(last_ffmpeg_output) > 5:
                    last_ffmpeg_output.pop(0)

            parsed_dur = self._parse_ffmpeg_duration_hms(line)
            if not lock_progress_duration and parsed_dur and parsed_dur > 0:
                if progress_duration <= 0:
                    progress_duration = parsed_dur
                elif parsed_dur <= progress_duration * 2:
                    # Larger = manifest/ffmpeg duration inflated — keep chunk-based estimate.
                    progress_duration = min(progress_duration, parsed_dur)

            current_time = self._parse_ffmpeg_time_hms(line)
            if current_time is None:
                continue
            if progress_duration <= 0:
                if not last_emitted_pct:
                    percent = (part_index + step / steps) * 100.0 / len(self.mpd_paths)
                    last_emitted_pct.append(percent)
                    self._report_part_progress(part_index, len(self.mpd_paths), percent)
            else:
                self._emit_part_progress(
                    part_index,
                    len(self.mpd_paths),
                    current_time,
                    progress_duration,
                    last_emitted_pct,
                    step,
                    steps,
                )

        self._wait_ffmpeg(process)
        self._check_cancelled()

        if watch_copy and (copy_error or process.returncode != 0):
            raise _OriginalCopyFailed(copy_error or "\n".join(last_ffmpeg_output))
        if self._is_original_video_export():
            logging.info("Original copy part %d took %.3fs", part_index + 1, time.monotonic() - started)
        if process.returncode != 0:
            error_details = "\n".join(last_ffmpeg_output)
            logging.error(f"FFmpeg ERROR in part {part_index}:\n{error_details}")
            raise Exception(
                f"Failed to render part {part_index + 1}.\nFFmpeg error:\n{error_details}"
            )

    def _nvdec_color_for(self, mpd: str) -> str | None:
        """Confirms the manifest with ffprobe once. None means stay on the CPU.

        The check runs on this worker, before the first CUDA command. A clip
        the library already called Healthy is asked again here, because NVDEC
        only starts when ffprobe itself can open the manifest.
        """
        if not self._gpu_decode_enabled:
            return None
        if not self._nvdec_probed:
            self._nvdec_probed = True
            source = probe_nvdec_source(ffprobe_beside(self.ffmpeg_exe), mpd)
            if not source.opens:
                self._gpu_decode_enabled = False
                return None
            self._nvdec_color_suffix = source.color_suffix
            self._nvdec_source_width = source.width
            self._nvdec_source_height = source.height
        return self._nvdec_color_suffix

    def _discard_failed_gpu_part(self, temp_mp4: str, part_index: int, cmd: str) -> None:
        """Drops a half-written CUDA part so the CPU retry starts clean."""
        if temp_mp4 and os.path.isfile(temp_mp4):
            try:
                os.remove(temp_mp4)
            except OSError as exc:
                logging.warning(
                    "Could not remove partial NVDEC part %s: %s", temp_mp4, exc
                )
        if " -pass 1" in cmd or " -f null" in cmd:
            pro.remove_two_pass_logs(pro.two_pass_log_prefix(self.save_dir, part_index))

    def _run_encoded_part(
        self,
        cpu_cmd: str,
        *,
        mpd: str,
        temp_mp4: str,
        cwd: str,
        creation_flags: int,
        part_index: int,
        expected_duration: float,
        step: int,
        steps: int,
        watch_copy: bool = False,
        lock_progress_duration: bool = False,
    ) -> None:
        """Runs one encode. A dead NVDEC child is retried once on the CPU.

        The hardware decoder is a separate process. Its crash does not take
        the window down, but that part has to be encoded again in software
        or the export would stop on a broken temporary file.
        """
        gpu_cmd = None
        if self._gpu_decode_enabled and not watch_copy:
            draft = promote_nvdec_command(
                cpu_cmd, ten_bit=self.ten_bit, color_suffix=""
            )
            if draft is not None:
                color = self._nvdec_color_for(mpd)
                if color is not None:
                    gpu_cmd = promote_nvdec_command(
                        cpu_cmd,
                        ten_bit=self.ten_bit,
                        color_suffix=color,
                        source_width=self._nvdec_source_width,
                        source_height=self._nvdec_source_height,
                    )
        if gpu_cmd:
            if not self._nvdec_announced:
                logging.info("NVDEC decode+scale on (%s)", self.selected_encoder)
                self._nvdec_announced = True
            try:
                self._run_part_command(
                    gpu_cmd,
                    cwd=cwd,
                    creation_flags=creation_flags,
                    part_index=part_index,
                    expected_duration=expected_duration,
                    step=step,
                    steps=steps,
                )
                return
            except Exception as exc:
                if self.is_cancelled or "cancelled by user" in str(exc).lower():
                    raise
                logging.warning(
                    "NVDEC failed on part %s; encoding that part on the CPU. %s",
                    part_index + 1,
                    exc,
                )
                self._gpu_decode_enabled = False
                self._discard_failed_gpu_part(temp_mp4, part_index, gpu_cmd)
        self._run_part_command(
            cpu_cmd,
            cwd=cwd,
            creation_flags=creation_flags,
            part_index=part_index,
            expected_duration=expected_duration,
            step=step,
            steps=steps,
            watch_copy=watch_copy,
            lock_progress_duration=lock_progress_duration,
        )

    def cancel(self):
        """Record cancellation before touching any active FFmpeg child processes."""
        with self._process_lock:
            self.is_cancelled = True
            self._can_pause_process = False
            if self._pause_started_monotonic is not None:
                self._paused_seconds += max(
                    0.0, time.monotonic() - self._pause_started_monotonic
                )
                self._pause_started_monotonic = None
            processes = list(self._active_processes)
            if self.current_process is not None and self.current_process not in processes:
                processes.append(self.current_process)
            has_children = self._process_has_children
            for process in processes:
                if process is not None and self.is_paused and process.poll() is None:
                    try:
                        psutil.Process(process.pid).resume()
                    except psutil.Error:
                        logging.debug(
                            "Could not resume FFmpeg PID %s before terminating it", process.pid
                        )
        for process in processes:
            if process is not None:
                self._kill_ffmpeg(process, has_children=has_children)

    def _remove_partial_output(self):
        """Deletes the half-written output file left by a killed finalize step."""
        try:
            if self.output_file and os.path.exists(self.output_file):
                os.remove(self.output_file)
        except OSError as exc:
            logging.warning("Could not remove partial output %s: %s", self.output_file, exc)

    def paused_seconds(self) -> float:
        """Total accumulated pause time (seconds), excluding active render work."""
        with self._process_lock:
            total = self._paused_seconds
            if self._pause_started_monotonic is not None:
                total += max(0.0, time.monotonic() - self._pause_started_monotonic)
            return total

    def toggle_pause(self):
        """Pause or resume active FFmpeg encodes, while they still accept Pause."""
        with self._process_lock:
            live = [
                p for p in self._active_processes
                if p is not None and p.poll() is None
            ]
            if (
                self.current_process is not None
                and self.current_process.poll() is None
                and self.current_process not in live
            ):
                live.append(self.current_process)
            if self.is_cancelled or not live:
                return self.is_paused
            if not self.is_paused and not self._can_pause_process:
                return False
            paused = not self.is_paused
            pause_start = time.monotonic() if paused else None
            for process in live:
                try:
                    target = psutil.Process(process.pid)
                    if paused:
                        target.suspend()
                    else:
                        target.resume()
                except psutil.Error:
                    logging.debug("Could not toggle pause for FFmpeg PID %s", process.pid)
            if paused:
                self._pause_started_monotonic = pause_start
            elif self._pause_started_monotonic is not None:
                self._paused_seconds += max(
                    0.0, time.monotonic() - self._pause_started_monotonic
                )
                self._pause_started_monotonic = None
            self.is_paused = paused
            return paused

    def _assert_output_distinct_from_sources(self) -> None:
        out_raw = str(self.output_file or "").strip()
        if not out_raw:
            return
        out_abs = os.path.normcase(os.path.abspath(out_raw))
        for src in self.mpd_paths:
            if not src or not os.path.isfile(src):
                continue
            same = os.path.normcase(os.path.abspath(src)) == out_abs
            if not same and os.path.exists(out_raw):
                try:
                    same = os.path.samefile(out_raw, src)
                except OSError:
                    same = False
            if same:
                raise RuntimeError(
                    "Output path refers to the source file. "
                    "Choose a different output name or folder."
                )

    def _can_use_mp4_original_edgecut(self) -> bool:
        """True when Original trim export can use the H.264/HEVC MP4 edge-cutter."""
        if not self.mpd_paths:
            return False
        if all(str(p).lower().endswith(".mpd") for p in self.mpd_paths):
            return True
        if os.path.splitext(self.output_file)[1].lower() != ".mp4":
            return False
        if not self.mute_audio and self.audio_format not in {"AAC", "Copy"}:
            return False
        ffprobe = ffprobe_beside(self.ffmpeg_exe)
        for src in self.mpd_paths:
            ext = os.path.splitext(src)[1].lower()
            if ext == ".mpd":
                continue
            if ext == ".avi":
                return False
            try:
                info = probe_media_streams(ffprobe, src, run=self._run_smart_command)
            except Exception:
                return False
            video = info.get("video") or {}
            codec = str(video.get("codec_name") or "").lower()
            if codec not in {"h264", "hevc"}:
                return False
            audio = info.get("audio") or {}
            if not self.mute_audio and audio:
                a_codec = str(audio.get("codec_name") or "").lower()
                if a_codec not in {"aac", "mp3"}:
                    return False
        return True

    def _can_stream_copy_single_trim(self) -> bool:
        """True when a flat file's codecs can be stream-copied into ``self.output_file``."""
        if len(self.mpd_paths) != 1:
            return False
        src = self.mpd_paths[0]
        if not os.path.isfile(src) or str(src).lower().endswith(".mpd"):
            return False
        ext = os.path.splitext(self.output_file)[1].lower()
        container_map = {
            ".mp4": "MP4",
            ".m4v": "MP4",
            ".mkv": "MKV",
            ".mov": "MOV",
            ".webm": "WebM",
        }
        container = container_map.get(ext, "")
        if not container:
            return False
        try:
            info = probe_media_streams(
                ffprobe_beside(self.ffmpeg_exe), src, run=self._run_smart_command
            )
        except Exception:
            return False
        v_codec = str((info.get("video") or {}).get("codec_name") or "").lower()
        a_codec = str((info.get("audio") or {}).get("codec_name") or "").lower()
        if not v_codec:
            return False
        from steempeg.render.output_formats import is_valid_output_combo

        return is_valid_output_combo(
            container,
            "",
            self.audio_format,
            mute_audio=bool(self.mute_audio),
            stream_copy=True,
            source_video_codec=v_codec,
            source_audio_codec=a_codec,
        )

    def run(self):
        """ Main thread loop """
        if os.environ.get("STEEMPEG_DEBUG_RENDER_FAIL"):
            self.finished_signal.emit(
                False,
                "DEBUG: Simulated FFmpeg crash (STEEMPEG_DEBUG_RENDER_FAIL=1).\n"
                "ffmpeg version N/A\nError: Invalid data found when processing input",
                "",
            )
            return

        try:
            self._assert_output_distinct_from_sources()
            if self.trim_export_mode == "separate" and self._effective_original_trim_ranges():
                self._run_separate_clips_export(self._effective_original_trim_ranges())
                return

            original_ranges = self._effective_original_trim_ranges()
            if original_ranges and self._is_original_video_export():
                if self._can_use_mp4_original_edgecut():
                    self._run_original_trimmed_export(original_ranges)
                    return
                if len(original_ranges) == 1 and self._can_stream_copy_single_trim():
                    self._export_with_encoder_fallback(repair_fallback=False)
                    return
                if len(original_ranges) == 1:
                    out_ext = os.path.splitext(self.output_file)[1]
                    self._fail_original_export(
                        "Original trimmed export requires a compatible container such as MP4 "
                        f"(got '{out_ext}')."
                    )
                    return
                self._fail_original_export(
                    "Direct Copy Multi-Trim supports H.264/HEVC MP4 exports only."
                )
                return

            repair_jump = self._original_repair_jump()
            if repair_jump is not None:
                if not self._try_original_repair(repair_jump):
                    detail = f" ({self._last_repair_error})" if self._last_repair_error else ""
                    self._fail_original_export(
                        f"Original repair could not safely process this damaged recording{detail}."
                    )
                return

            try:
                self._export_with_encoder_fallback(repair_fallback=False)
            except _OriginalCopyFailed as exc:
                self._check_cancelled()
                self._remove_partial_output()
                logging.warning("Original copy reported a timeline problem: %s", exc)
                repair_jump = self._original_repair_jump()
                if repair_jump is not None:
                    if self._try_original_repair(repair_jump):
                        return
                self._fail_original_export(
                    f"Original stream copy encountered recording damage ({exc})."
                )
        except Exception as exc:
            self.finished_signal.emit(False, str(exc), "")

    def _export_with_encoder_fallback(self, *, repair_fallback: bool) -> None:
        try:
            self._run_export(self.selected_encoder, repair_fallback=repair_fallback)
        except _VaapiEncodeFailed as exc:
            self._check_cancelled()
            software_encoder = vaapi_software_encoder(self.selected_encoder)
            logging.warning("VAAPI encode failed; retrying the export with %s. %s", software_encoder, exc)
            self.progress_signal.emit("Retrying with CPU…")
            self._run_export(software_encoder, repair_fallback=repair_fallback)

    def _run_smart_command(self, argv, *, env=None, on_frame=None, on_progress=None):
        want_progress = on_frame is not None or on_progress is not None
        if want_progress:
            argv = [argv[0], "-progress", "pipe:1", "-stats_period", "0.1", "-nostats", *argv[1:]]
        process = self._start_ffmpeg(
            argv, cwd=self.save_dir, creation_flags=0x08000000 if sys.platform == "win32" else 0,
            env=env, has_children=env is not None, can_pause=want_progress,
        )
        try:
            if not want_progress:
                output, _ = process.communicate()
            else:
                lines = []
                last_frame = 0
                last_time_us = 0
                for line in process.stdout:
                    if self.is_cancelled:
                        break
                    key, separator, value = line.strip().partition("=")
                    if key == "frame" and value.isdecimal():
                        last_frame = int(value)
                        if on_frame is not None:
                            on_frame(last_frame)
                    elif key == "out_time_us":
                        try:
                            parsed_us = int(value)
                            if parsed_us >= 0:
                                last_time_us = parsed_us
                        except ValueError:
                            pass
                    elif key == "progress" and on_progress is not None:
                        on_progress(last_frame, last_time_us)
                    # Strict decode probes need diagnostics only. Progress shares
                    # the pipe with stderr and must never trigger a false repair.
                    if not separator or not _FFMPEG_PROGRESS_KEY.fullmatch(key):
                        lines.append(line)
                output = "".join(lines)
        finally:
            self._wait_ffmpeg(process)
        self._check_cancelled()
        if process.returncode != 0:
            raise RuntimeError(output.strip()[-1000:] or f"Process exited with {process.returncode}")
        return output

    def _is_original_video_export(self) -> bool:
        return is_original_video_export(self.quality_text, self.fps_text, self.audio_only)

    def _effective_original_trim_ranges(self) -> list[tuple[float, float]]:
        if len(self.trim_ranges) >= 2:
            return list(self.trim_ranges)
        if self.trim_start_sec >= 0 and self.trim_duration_sec > 0:
            return [(self.trim_start_sec, self.trim_start_sec + self.trim_duration_sec)]
        if len(self.trim_ranges) == 1:
            return list(self.trim_ranges)
        return []

    def _fail_original_export(self, reason: str) -> None:
        self._check_cancelled()
        self._remove_partial_output()
        msg = (
            f"{reason} Full re-encoding was NOT started because Original mode preserves the "
            "source video stream. Select a re-encoding preset (such as 1440p, 1080p, or 720p) "
            "if you want to re-encode instead."
        )
        logging.error("Original export aborted: %s", msg)
        self.finished_signal.emit(False, msg, "")

    def _smart_renderer_active(self) -> bool:
        has_trim = bool(self._effective_original_trim_ranges())
        return (
            self.smart_renderer
            and not has_trim
            and self._is_original_video_export()
            and os.path.splitext(self.output_file)[1].lower() == ".mp4"
        )

    def _original_repair_jump(self) -> float | None:
        if not self._smart_renderer_active():
            return None
        from steempeg.core.dash.health import initial_decode_timeline_jump

        for path in self.mpd_paths:
            if os.path.splitext(path)[1].lower() == ".mpd":
                jump = initial_decode_timeline_jump(os.path.dirname(path))
                if jump is not None:
                    return jump
        return None

    def _try_original_repair(self, jump: float) -> bool:
        if len(self.mpd_paths) == 1:
            from steempeg.render.smart_renderer import repair_original_export

            self.progress_signal.emit("Rendering (0.0%)")
            try:
                repair_original_export(
                    self.mpd_paths[0], self.output_file, self.ffmpeg_exe, jump,
                    mute_audio=self.mute_audio, run=self._run_smart_command,
                    progress=self.progress_signal.emit, check_cancelled=self._check_cancelled,
                    preferred_encoder=self.selected_encoder,
                )
            except (OSError, RuntimeError, ValueError, KeyError, IndexError, TypeError) as exc:
                self._check_cancelled()
                self._remove_partial_output()
                logging.error("Original partial repair failed: %s", exc)
                self._last_repair_error = str(exc)
            else:
                self.finished_signal.emit(True, "", self.output_file)
                return True
        return False

    def _run_original_trimmed_export(self, ranges: list[tuple[float, float]]) -> None:
        from steempeg.render.original_cut import OriginalExportError
        from steempeg.render.smart_renderer import export_original_trimmed

        self.progress_signal.emit("Rendering (0.0%)")
        try:
            stats = export_original_trimmed(
                self.mpd_paths,
                self.output_file,
                self.ffmpeg_exe,
                ranges,
                repair_damage=bool(self.smart_renderer),
                deep_verify=bool(self.deep_verify),
                mute_audio=bool(self.mute_audio),
                audio_format=self.audio_format,
                audio_bitrate=self.audio_bitrate_kbps,
                preferred_encoder=self.selected_encoder,
                run=self._run_smart_command,
                progress=self.progress_signal.emit,
                check_cancelled=self._check_cancelled,
            )
        except OriginalExportError as exc:
            self._check_cancelled()
            self._remove_partial_output()
            logging.error("Original export failed: %s", exc)
            self.finished_signal.emit(False, str(exc), "")
            return
        except Exception as exc:
            self._check_cancelled()
            self._remove_partial_output()
            self._fail_original_export(f"Original export failed unexpectedly: {exc}")
            return
        self.last_original_stats = stats
        self.finished_signal.emit(True, "", self.output_file)

    def _multi_trim_video_profile(self, encoder: str, upload: str) -> tuple[str, str, bool]:
        """Return ``(scale_filter, encode_rate_args, use_two_pass)`` for Multi-Trim."""
        if is_direct_copy_text(self.quality_text) and "Target File" not in self.quality_text:
            bitrate = self.video_bitrate or "12M"
            return (
                f"scale=trunc(iw/2)*2:trunc(ih/2)*2{upload}",
                f"-c:v {encoder} -b:v {bitrate} ",
                False,
            )
        if "Target File Size" in self.quality_text:
            bitrate_val = _bitrate_to_kbps(self.video_bitrate)
            bitrate_k = f"{bitrate_val}k"
            bufsize = f"{bitrate_val * 2}k"
            if self.target_scale_h > 0:
                scale_filter = f"scale=-2:min(ih\\,{self.target_scale_h})"
            else:
                scale_filter = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
            rate_args = (
                f"-c:v {encoder} -b:v {bitrate_k} "
                f"-maxrate {bitrate_k} -bufsize {bufsize} "
            )
            return (
                f"{scale_filter}{upload}",
                rate_args,
                bool(self.two_pass and pro.supports_two_pass(encoder)),
            )
        match = re.search(r"^(\d+)p", self.quality_text or "")
        scale_filter = (
            f"scale=-2:{match.group(1)}{upload}"
            if match
            else f"scale=trunc(iw/2)*2:trunc(ih/2)*2{upload}"
        )
        if self.rate_control == pro.RATE_QUALITY and pro.supports_constant_quality(encoder):
            rate_args = pro.constant_quality_args(encoder, self.quality_value)
        else:
            rate_args = f"-b:v {self.video_bitrate} "
        return scale_filter, f"-c:v {encoder} {rate_args}", False

    def _run_separate_clips_export(self, ranges: list[tuple[float, float]]) -> None:
        """Export each sequence step as its own standalone media file."""
        from steempeg.render.original_cut import OriginalExportError
        from steempeg.render.smart_renderer import export_original_trimmed

        self._assert_output_distinct_from_sources()
        total = len(ranges)
        self.produced_output_files = []
        self.produced_output_durations = []
        creation_flags = 0x08000000 if os.name == "nt" else 0
        _, ext = os.path.splitext(self.output_file)
        encoder, device_args, upload, _gpu_args = self._resolve_encoder_device_setup(
            self.selected_encoder
        )

        is_original = self._is_original_video_export()
        use_edgecut = is_original and self._can_use_mp4_original_edgecut()
        orig_ranges = self.trim_ranges
        orig_output = self.output_file
        orig_trim_start = self.trim_start_sec
        orig_trim_dur = self.trim_duration_sec
        try:
            for step_idx, (seg_start, seg_end) in enumerate(ranges, start=1):
                self._check_cancelled()
                step_out = separate_clip_output_path(orig_output, step_idx, total)
                step_dur = max(0.0, float(seg_end) - float(seg_start))
                base_pct = (step_idx - 1) * 100.0 / total
                self.progress_signal.emit(f"Clip {step_idx}/{total} ({base_pct:.1f}%)")
                if use_edgecut:
                    def _step_progress(msg: str, idx: int = step_idx) -> None:
                        m = re.search(r"([\d.]+)%", str(msg or ""))
                        if m:
                            local_pct = float(m.group(1))
                            overall = ((idx - 1) + local_pct / 100.0) * 100.0 / total
                            self.progress_signal.emit(f"Clip {idx}/{total} ({overall:.1f}%)")
                        else:
                            self.progress_signal.emit(f"Clip {idx}/{total} — {msg}")

                    try:
                        export_original_trimmed(
                            self.mpd_paths,
                            step_out,
                            self.ffmpeg_exe,
                            [(seg_start, seg_end)],
                            repair_damage=bool(self.smart_renderer),
                            deep_verify=bool(self.deep_verify),
                            mute_audio=bool(self.mute_audio),
                            audio_format=self.audio_format,
                            audio_bitrate=self.audio_bitrate_kbps,
                            preferred_encoder=self.selected_encoder,
                            run=self._run_smart_command,
                            progress=_step_progress,
                            check_cancelled=self._check_cancelled,
                        )
                    except OriginalExportError:
                        if os.path.exists(step_out):
                            try:
                                os.remove(step_out)
                            except OSError:
                                pass
                        raise
                elif is_original:
                    temp_files: list[str] = []
                    two_pass_logs: list[str] = []
                    try:
                        self.trim_ranges = [(seg_start, seg_end)]
                        self.trim_start_sec = float(seg_start)
                        self.trim_duration_sec = float(step_dur)
                        self.output_file = step_out
                        self._run_single_or_full_export(
                            encoder=encoder,
                            device_args=device_args,
                            upload=upload,
                            ext=ext,
                            creation_flags=creation_flags,
                            temp_files=temp_files,
                            two_pass_logs=two_pass_logs,
                            repair_fallback=False,
                            watch_original_copy=False,
                        )
                        self._check_cancelled()
                        if os.path.exists(step_out):
                            os.remove(step_out)
                        if len(temp_files) == 1:
                            shutil.move(temp_files[0], step_out)
                        else:
                            raise RuntimeError(
                                f"Unexpected part count for clip {step_idx}/{total}."
                            )
                    finally:
                        for tmp in temp_files:
                            if os.path.exists(tmp):
                                try:
                                    os.remove(tmp)
                                except OSError:
                                    pass
                        for log_prefix in two_pass_logs:
                            pro.remove_two_pass_logs(log_prefix)
                else:
                    temp_files: list[str] = []
                    script_files: list[str] = []
                    two_pass_logs: list[str] = []
                    concat_file = None
                    try:
                        self.trim_ranges = [(seg_start, seg_end)]
                        self.output_file = step_out
                        self._run_multi_trim_export(
                            encoder=encoder,
                            device_args=device_args,
                            upload=upload,
                            ext=ext,
                            creation_flags=creation_flags,
                            temp_files=temp_files,
                            script_files=script_files,
                            two_pass_logs=two_pass_logs,
                        )
                        self._check_cancelled()
                        if os.path.exists(step_out):
                            os.remove(step_out)
                        if len(temp_files) == 1:
                            shutil.move(temp_files[0], step_out)
                        else:
                            concat_file = os.path.join(
                                self.save_dir, f"temp_steempeg_sep_concat_{step_idx}.txt"
                            )
                            with open(concat_file, "w", encoding="utf-8") as handle:
                                for tmp in temp_files:
                                    safe_p = tmp.replace("\\", "/").replace("'", "'\\''")
                                    handle.write(f"file '{safe_p}'\n")
                            merge = self._start_ffmpeg(
                                f'"{self.ffmpeg_exe}" -f concat -safe 0 -i "{concat_file}" '
                                f'-c copy -y "{step_out}"',
                                cwd=self.save_dir,
                                creation_flags=creation_flags,
                            )
                            for _line in merge.stdout:
                                pass
                            self._wait_ffmpeg(merge)
                            if self.is_cancelled:
                                if os.path.exists(step_out):
                                    os.remove(step_out)
                                raise Exception("Render cancelled by user.")
                            if merge.returncode != 0:
                                raise RuntimeError(f"Merge failed for clip {step_idx}/{total}.")
                    finally:
                        if concat_file and os.path.exists(concat_file):
                            try:
                                os.remove(concat_file)
                            except OSError:
                                pass
                        for tmp in temp_files:
                            if os.path.exists(tmp):
                                try:
                                    os.remove(tmp)
                                except OSError:
                                    pass
                        for script_file in script_files:
                            if os.path.exists(script_file):
                                try:
                                    os.remove(script_file)
                                except OSError:
                                    pass
                        for log_prefix in two_pass_logs:
                            pro.remove_two_pass_logs(log_prefix)

                self.produced_output_files.append(step_out)
                self.produced_output_durations.append((step_out, step_dur))
                done_pct = step_idx * 100.0 / total
                self.progress_signal.emit(f"Clip {step_idx}/{total} ({done_pct:.1f}%)")
        finally:
            self.trim_ranges = orig_ranges
            self.trim_start_sec = orig_trim_start
            self.trim_duration_sec = orig_trim_dur
            self.output_file = orig_output

        self.finished_signal.emit(True, "", self.produced_output_files[0])

    def _run_multi_trim_export(
        self,
        *,
        encoder: str,
        device_args: str,
        upload: str,
        ext: str,
        creation_flags: int,
        temp_files: list[str],
        script_files: list[str],
        two_pass_logs: list[str],
    ) -> None:
        """Render Multi-Trim selections via FFmpeg ``filter_complex_script`` per MPD part."""
        ffprobe = ffprobe_beside(self.ffmpeg_exe)
        sliced = slice_ranges_for_mpds(
            self.mpd_paths, self.trim_ranges, ffprobe_exe=ffprobe, preserve_order=True
        )
        if not sliced:
            raise RuntimeError("No valid Multi-Trim ranges overlap the source recording.")

        part_count = len(sliced)
        for idx, (mpd_path, part_ranges) in enumerate(sliced):
            self._check_cancelled()
            temp_out = os.path.join(self.save_dir, f"temp_steempeg_part_{idx}{ext}")
            temp_files.append(temp_out)

            streams = probe_media_streams(ffprobe, mpd_path)
            self._check_cancelled()
            source_has_audio = bool(streams.get("has_audio"))
            if self.audio_only and not source_has_audio:
                raise RuntimeError("Source clip has no audio track.")
            include_audio = source_has_audio and (self.audio_only or not self.mute_audio)

            audio_fmt = "AAC" if self.audio_format == "Copy" else self.audio_format
            base_audio = build_audio_args(
                audio_fmt, self.audio_bitrate_kbps, not include_audio
            )
            fps_arg = ""
            if hasattr(self, "fps_text") and "Original" not in self.fps_text:
                match_fps = re.search(r"(\d+)", self.fps_text)
                if match_fps:
                    fps_arg = f"-r {match_fps.group(1)} "

            v_extra = (
                pro.preset_args(encoder, self.preset)
                or video_encoder_extra_args(encoder, self.encode_speed)
            )
            v_extra += pro.tune_args(encoder, self.tune) + pro.keyint_args(self.keyint_frames)
            _enc_chk, _dev_chk, _upl_chk, gpu_enc_args = self._resolve_encoder_device_setup(
                encoder
            )
            v_extra = f"{gpu_enc_args}{v_extra}"
            pix_args = pro.ten_bit_args(encoder) if self.ten_bit else ""
            inputs_str = " ".join(
                build_multi_trim_input_args(
                    mpd_path,
                    part_ranges,
                    input_fix="-fflags +igndts " if mpd_path.lower().endswith(".mpd") else "",
                    preserve_order=True,
                )
            )

            pre_cmds: list[str] = []
            if self.audio_only:
                graph, map_args = build_multi_trim_filter_complex(
                    part_ranges,
                    has_audio=True,
                    audio_only=True,
                    preserve_order=True,
                )
                fc_script = os.path.join(self.save_dir, f"temp_steempeg_fc_{idx}.txt")
                with open(fc_script, "w", encoding="utf-8") as handle:
                    handle.write(graph)
                script_files.append(fc_script)
                safe_fc = fc_script.replace("\\", "/")
                map_str = " ".join(map_args)
                cmd = (
                    f'"{self.ffmpeg_exe}" {inputs_str} '
                    f'-/filter_complex "{safe_fc}" {map_str} '
                    f'-vn {base_audio} -y "{temp_out}"'
                )
            else:
                scale_filter, rate_args, want_two_pass = self._multi_trim_video_profile(
                    encoder, upload
                )
                graph, map_args = build_multi_trim_filter_complex(
                    part_ranges,
                    has_audio=include_audio,
                    audio_only=False,
                    video_post_filter=scale_filter,
                    preserve_order=True,
                )
                fc_script = os.path.join(self.save_dir, f"temp_steempeg_fc_{idx}.txt")
                with open(fc_script, "w", encoding="utf-8") as handle:
                    handle.write(graph)
                script_files.append(fc_script)
                safe_fc = fc_script.replace("\\", "/")
                map_str = " ".join(map_args)

                pass2_extra = ""
                if want_two_pass:
                    if pro.two_pass_runs_twice(encoder):
                        log_prefix = pro.two_pass_log_prefix(self.save_dir, idx)
                        two_pass_logs.append(log_prefix)
                        v_only_graph, v_only_maps = build_multi_trim_filter_complex(
                            part_ranges,
                            has_audio=False,
                            audio_only=False,
                            video_post_filter=scale_filter,
                            preserve_order=True,
                        )
                        fc_p1 = os.path.join(self.save_dir, f"temp_steempeg_fc_{idx}_p1.txt")
                        with open(fc_p1, "w", encoding="utf-8") as handle:
                            handle.write(v_only_graph)
                        script_files.append(fc_p1)
                        safe_fc_p1 = fc_p1.replace("\\", "/")
                        p1_map = " ".join(v_only_maps)
                        pre_cmds.append(
                            f'"{self.ffmpeg_exe}" {device_args}{inputs_str} '
                            f'-/filter_complex "{safe_fc_p1}" {p1_map} '
                            f"{fps_arg}{v_extra}{rate_args}{pix_args}"
                            f"{pro.two_pass_args(encoder, 1, log_prefix)}-an -f null -"
                        )
                        pass2_extra = pro.two_pass_args(encoder, 2, log_prefix)
                    else:
                        pass2_extra = pro.single_run_two_pass_args(encoder)

                cmd = (
                    f'"{self.ffmpeg_exe}" {device_args}{inputs_str} '
                    f'-/filter_complex "{safe_fc}" {map_str} '
                    f"{fps_arg}{v_extra}{rate_args}{pix_args}{pass2_extra}"
                    f'{base_audio} -y "{temp_out}"'
                )

            expected_dur = total_trim_duration_sec(part_ranges)
            runs = pre_cmds + [cmd]
            for step, run_cmd in enumerate(runs):
                try:
                    self._run_encoded_part(
                        run_cmd,
                        mpd=mpd_path,
                        temp_mp4=temp_out,
                        cwd=os.path.dirname(os.path.abspath(mpd_path)),
                        creation_flags=creation_flags,
                        part_index=idx,
                        expected_duration=expected_dur,
                        step=step,
                        steps=len(runs),
                        watch_copy=False,
                        lock_progress_duration=True,
                    )
                except Exception as exc:
                    if upload and f"-c:v {encoder} " in run_cmd and not self.is_cancelled:
                        raise _VaapiEncodeFailed(str(exc)) from exc
                    raise

            self._report_part_progress(idx, part_count, (idx + 1) * 100.0 / part_count)

    def _run_single_or_full_export(
        self,
        *,
        encoder: str,
        device_args: str,
        upload: str,
        ext: str,
        creation_flags: int,
        temp_files: list[str],
        two_pass_logs: list[str],
        repair_fallback: bool,
        watch_original_copy: bool,
    ) -> tuple[bool, bool]:
        """Return whether to watch for timeline errors and whether to remux."""
        watch_part = False
        needs_final_remux = False
        for idx, mpd in enumerate(self.mpd_paths):
            if self.is_cancelled:
                raise Exception("Render cancelled by user.")
            self._last_copy_probe_info = None

            temp_mp4 = os.path.join(self.save_dir, f"temp_steempeg_part_{idx}{ext}")
            temp_files.append(temp_mp4)
            safe_mpd = mpd.replace("\\", "/")

            fps_arg = ""
            if hasattr(self, "fps_text") and "Original" not in self.fps_text:
                match_fps = re.search(r"(\d+)", self.fps_text)
                if match_fps:
                    fps_arg = f"-r {match_fps.group(1)} "

            is_mpd = safe_mpd.lower().endswith(".mpd")
            check_mp4 = (
                (is_mpd or safe_mpd.lower().endswith(".mp4"))
                and len(self.mpd_paths) == 1
                and ext.lower() == ".mp4"
                and self._is_original_video_export()
            )
            input_fix = "-fflags +igndts " if is_mpd else ""
            copy_ts_fix = (
                f'-bsf:v "{DASH_COPY_TIMESTAMP_FILTER}" '
                if is_mpd
                else "-avoid_negative_ts make_zero "
            )

            trim_args = ""
            is_trim = self.trim_start_sec >= 0 and self.trim_duration_sec > 0
            if is_trim:
                trim_args = f"-ss {self.trim_start_sec:.3f} -t {self.trim_duration_sec:.3f} "
            trim_args = f"{trim_args}{input_fix}"

            if is_trim:
                copy_ts_fix = "-avoid_negative_ts make_zero "

            base_audio = build_audio_args(
                self.audio_format, self.audio_bitrate_kbps, self.mute_audio
            )
            enc = encoder
            v_extra = (
                pro.preset_args(enc, self.preset)
                or video_encoder_extra_args(enc, self.encode_speed)
            )
            v_extra += pro.tune_args(enc, self.tune) + pro.keyint_args(self.keyint_frames)
            _enc_chk, _dev_chk, _upl_chk, gpu_enc_args = self._resolve_encoder_device_setup(enc)
            v_extra = f"{gpu_enc_args}{v_extra}"
            pix_args = pro.ten_bit_args(enc) if self.ten_bit else ""
            pre_cmds: list[str] = []

            if self.audio_only:
                cmd = (
                    f'"{self.ffmpeg_exe}" {trim_args}-i "{safe_mpd}" '
                    f'-vn {base_audio} -y "{temp_mp4}"'
                )
            elif is_direct_copy_text(self.quality_text) and "Target File" not in self.quality_text:
                if is_trim and not is_mpd and not fps_arg:
                    audio_flag = "-c:v copy -an" if self.mute_audio else "-c copy"
                    cmd = (
                        f'"{self.ffmpeg_exe}" -ss {self.trim_start_sec:.3f} '
                        f'-i "{safe_mpd}" -t {self.trim_duration_sec:.3f} '
                        f'{audio_flag} -avoid_negative_ts make_zero -y "{temp_mp4}"'
                    )
                elif is_trim or repair_fallback or bool(fps_arg):
                    bitrate = self.video_bitrate or "12M"
                    cut_start = f"-ss {self.trim_start_sec:.3f} " if is_trim else ""
                    cut_length = f"-t {self.trim_duration_sec:.3f} " if is_trim else ""
                    cmd = (
                        f'"{self.ffmpeg_exe}" {device_args}{cut_start}{input_fix}'
                        f'-i "{safe_mpd}" {cut_length}'
                        f'-vf "scale=trunc(iw/2)*2:trunc(ih/2)*2{upload}" {fps_arg}{v_extra}'
                        f'-c:v {enc} -b:v {bitrate} {pix_args}{base_audio} -y "{temp_mp4}"'
                    )
                else:
                    needs_final_remux = is_mpd or (check_mp4 and self.smart_renderer)
                    if check_mp4 and is_mpd:
                        # Do the final timestamp shift here. -shortest must wait
                        # until after DASH timestamp normalization, if needed.
                        copy_ts_fix += "-avoid_negative_ts make_zero "
                    copy_input_fix = ""
                    if is_mpd:
                        from steempeg.core.dash.health import initial_decode_timeline_jump

                        if initial_decode_timeline_jump(os.path.dirname(mpd)) is not None:
                            copy_input_fix = "-fflags +igndts "
                    if self.mute_audio:
                        cmd = (
                            f'"{self.ffmpeg_exe}" {copy_input_fix}-i "{safe_mpd}" '
                            f'-c:v copy {copy_ts_fix}-an -y "{temp_mp4}"'
                        )
                    else:
                        cmd = (
                            f'"{self.ffmpeg_exe}" {copy_input_fix}-i "{safe_mpd}" '
                            f'-c copy {copy_ts_fix}-y "{temp_mp4}"'
                        )
            elif "Target File Size" in self.quality_text:
                bitrate_val = _bitrate_to_kbps(self.video_bitrate)
                bitrate_k = f"{bitrate_val}k"
                bufsize = f"{bitrate_val * 2}k"
                if self.target_scale_h > 0:
                    scale_filter = f"scale=-2:min(ih\\,{self.target_scale_h})"
                else:
                    scale_filter = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
                video = (
                    f'{device_args}{trim_args}-i "{safe_mpd}" '
                    f'-vf "{scale_filter}{upload}" {fps_arg}{v_extra}'
                    f"-c:v {enc} -b:v {bitrate_k} -maxrate {bitrate_k} "
                    f"-bufsize {bufsize} {pix_args}"
                )
                if self.two_pass and pro.supports_two_pass(enc):
                    if pro.two_pass_runs_twice(enc):
                        log_prefix = pro.two_pass_log_prefix(self.save_dir, idx)
                        two_pass_logs.append(log_prefix)
                        pre_cmds.append(
                            f'"{self.ffmpeg_exe}" {video}'
                            f"{pro.two_pass_args(enc, 1, log_prefix)}-an -f null -"
                        )
                        video += pro.two_pass_args(enc, 2, log_prefix)
                    else:
                        video += pro.single_run_two_pass_args(enc)
                cmd = f'"{self.ffmpeg_exe}" {video}{base_audio} -y "{temp_mp4}"'
            else:
                match = re.search(r"^(\d+)p", self.quality_text)
                if match or is_original_reencode_text(self.quality_text):
                    scale_filter = (
                        f"scale=-2:{match.group(1)}" if match
                        else "scale=trunc(iw/2)*2:trunc(ih/2)*2"
                    )
                    if (
                        self.rate_control == pro.RATE_QUALITY
                        and pro.supports_constant_quality(enc)
                    ):
                        rate_args = pro.constant_quality_args(enc, self.quality_value)
                    else:
                        rate_args = f"-b:v {self.video_bitrate} "
                    cmd = (
                        f'"{self.ffmpeg_exe}" {device_args}{trim_args}-i "{safe_mpd}" '
                        f'-vf "{scale_filter}{upload}" {fps_arg}{v_extra}'
                        f'-c:v {enc} {rate_args}{pix_args}{base_audio} -y "{temp_mp4}"'
                    )
                elif bool(fps_arg):
                    bitrate = self.video_bitrate or "12M"
                    cmd = (
                        f'"{self.ffmpeg_exe}" {device_args}{trim_args}-i "{safe_mpd}" '
                        f'-vf "scale=trunc(iw/2)*2:trunc(ih/2)*2{upload}" {fps_arg}{v_extra}'
                        f'-c:v {enc} -b:v {bitrate} {pix_args}{base_audio} -y "{temp_mp4}"'
                    )
                else:
                    needs_final_remux = True
                    audio_flag = "-c:v copy -an" if self.mute_audio else "-c copy"
                    cmd = (
                        f'"{self.ffmpeg_exe}" {trim_args}-i "{safe_mpd}" '
                        f'{audio_flag} {copy_ts_fix}-y "{temp_mp4}"'
                    )

            if is_mpd:
                expected_duration = estimate_render_duration_sec(
                    mpd,
                    trim_duration_sec=self.trim_duration_sec if is_trim else -1.0,
                )
            else:
                try:
                    source_info = probe_media_streams(ffprobe_beside(self.ffmpeg_exe), mpd)
                    source_video = source_info.get("video") or {}
                    source_audio = source_info.get("audio") or {}
                    expected_duration = float(
                        source_video.get("duration")
                        or source_audio.get("duration")
                        or (source_info.get("format") or {}).get("duration")
                        or 0.0
                    )
                    if is_trim and self.trim_duration_sec > 0:
                        expected_duration = self.trim_duration_sec
                except (OSError, RuntimeError, TypeError, ValueError):
                    expected_duration = self.trim_duration_sec if is_trim else 0.0

            runs = pre_cmds + [cmd]
            watch_part = watch_original_copy and safe_mpd.lower().endswith(".mpd")
            for step, run_cmd in enumerate(runs):
                try:
                    self._run_encoded_part(
                        run_cmd,
                        mpd=mpd,
                        temp_mp4=temp_mp4,
                        cwd=os.path.dirname(mpd),
                        creation_flags=creation_flags,
                        part_index=idx,
                        expected_duration=expected_duration,
                        step=step,
                        steps=len(runs),
                        watch_copy=watch_part,
                    )
                except _OriginalCopyFailed:
                    raise
                except Exception as exc:
                    if upload and f"-c:v {enc} " in run_cmd and not self.is_cancelled:
                        raise _VaapiEncodeFailed(str(exc)) from exc
                    raise

            part_count = len(self.mpd_paths)
            if needs_final_remux and check_mp4:
                needs_final_remux = not self._can_publish_original_mp4(temp_mp4, expected_duration)
            self._report_part_progress(idx, part_count, (idx + 1) * 100.0 / part_count)
        return watch_part, needs_final_remux

    def _can_publish_original_mp4(self, part: str, expected_duration: float) -> bool:
        try:
            info = probe_media_streams(
                ffprobe_beside(self.ffmpeg_exe), part, run=self._run_smart_command
            )
        except (OSError, RuntimeError, ValueError):
            self._last_copy_probe_info = None
            self._check_cancelled()
            return False
        self._last_copy_probe_info = info
        if not _copy_timeline_ok(info, expected_duration):
            return False
        # This exact MP4 is moved unchanged. Keep the measurements for the
        # library so the UI doesn't rescan the source and open it twice again.
        self.copy_durations = (
            expected_duration, float(info["video"]["duration"]), float(info["format"]["duration"]),
        )
        return True

    def _resolve_encoder_device_setup(self, encoder: str) -> tuple[str, str, str, str]:
        """Resolve ``(encoder, pre_input_device_args, upload_filter, encoder_gpu_args)``."""
        from steempeg.core.hw_devices import ffmpeg_encoder_device_args

        pre_args, enc_gpu_args, explicit_vaapi = ffmpeg_encoder_device_args(
            encoder, self.encoder_device_id
        )
        device_args = pre_args
        upload = ""
        software_encoder = vaapi_software_encoder(encoder)
        if software_encoder and not self.audio_only and not self._is_original_video_export():
            device = explicit_vaapi or vaapi_device(encoder, self.ffmpeg_exe)
            if device:
                device_args = f'-vaapi_device "{device}" '
                upload = ",format=nv12,hwupload"
                logging.info("VAAPI export selected: %s on %s", encoder, device)
            else:
                logging.warning(
                    "VAAPI device unavailable for %s; using %s", encoder, software_encoder
                )
                encoder = software_encoder
                device_args = ""
                enc_gpu_args = ""
        return encoder, device_args, upload, enc_gpu_args

    def _run_export(self, encoder: str, *, repair_fallback=False) -> None:
        self._assert_output_distinct_from_sources()
        temp_files = []
        two_pass_logs: list[str] = []
        concat_file = None
        # Copied parts can inherit corrupt Steam timestamps. Keep the final
        # remux for suspect clocks and containers other than MP4.
        needs_final_remux = False
        watch_original_copy = not repair_fallback and self._smart_renderer_active()
        try:
            creation_flags = 0x08000000 if sys.platform == "win32" else 0
            encoder, device_args, upload, _gpu_args = self._resolve_encoder_device_setup(encoder)
            # Get the target extension (.mp4, .mp3, .aac) from the final output file
            _, ext = os.path.splitext(self.output_file)

            script_files: list[str] = []
            if len(self.trim_ranges) >= 2:
                watch_part = False
                self._run_multi_trim_export(
                    encoder=encoder,
                    device_args=device_args,
                    upload=upload,
                    ext=ext,
                    creation_flags=creation_flags,
                    temp_files=temp_files,
                    script_files=script_files,
                    two_pass_logs=two_pass_logs,
                )
            else:
                watch_part, needs_final_remux = self._run_single_or_full_export(
                    encoder=encoder,
                    device_args=device_args,
                    upload=upload,
                    ext=ext,
                    creation_flags=creation_flags,
                    temp_files=temp_files,
                    two_pass_logs=two_pass_logs,
                    repair_fallback=repair_fallback,
                    watch_original_copy=watch_original_copy,
                )

            # Final check before gluing
            if self.is_cancelled:
                raise Exception("Render cancelled by user.")

            # --- FIX FOR 0 BYTES (BYPASS CONCAT FOR SINGLE FILES) ---
            # STAGE 2: Merging all rendered parts into one file
            if len(temp_files) == 1:
                # 99% of cases: No need to use the buggy 'concat' demuxer for a single file!
                self.progress_signal.emit("Finalizing...")
                if self._is_original_video_export():
                    logging.info("Original finalization: %s", "remux" if needs_final_remux else "move")

                if os.path.exists(self.output_file):
                    os.remove(self.output_file)

                if needs_final_remux:
                    # The setts pass fixes presentation timestamps but MKV/Matroska can
                    # still inherit a bogus segment Duration when audio track metadata is
                    # corrupt (Steam A/V offset clips). Align A/V start offsets and remux
                    # with -shortest so the container length follows the real video packets.
                    safe_in = temp_files[0].replace("\\", "/")
                    safe_out = self.output_file.replace("\\", "/")
                    if (
                        self._last_copy_probe_info is None
                        and not self.mute_audio
                        and self._is_original_video_export()
                    ):
                        try:
                            self._last_copy_probe_info = probe_media_streams(
                                ffprobe_beside(self.ffmpeg_exe),
                                temp_files[0],
                                run=self._run_smart_command,
                            )
                        except (OSError, RuntimeError, ValueError):
                            self._check_cancelled()
                    dead_opening_cut: float | None = None
                    if self._last_copy_probe_info and not self.mute_audio:
                        video_meta = self._last_copy_probe_info.get("video") or {}
                        audio_meta = self._last_copy_probe_info.get("audio") or {}
                        if video_meta and audio_meta:
                            try:
                                vs = float(video_meta["start_time"])
                                as_ = float(audio_meta["start_time"])
                                if math.isfinite(vs) and math.isfinite(as_) and (as_ - vs) > 0.1:
                                    dead_opening_cut = _detect_dead_opening_cut_sec(
                                        ffprobe_beside(self.ffmpeg_exe),
                                        temp_files[0],
                                        vs,
                                        as_,
                                        run=self._run_smart_command,
                                    )
                            except (KeyError, TypeError, ValueError):
                                dead_opening_cut = None
                    remux_cmd, remux_mode = _build_direct_copy_remux_cmd(
                        self.ffmpeg_exe,
                        safe_in,
                        safe_out,
                        probe_info=self._last_copy_probe_info,
                        mute_audio=bool(self.mute_audio),
                        audio_format=self.audio_format,
                        audio_bitrate_kbps=self.audio_bitrate_kbps,
                        dead_opening_cut_sec=dead_opening_cut,
                    )
                    if remux_mode != "copy_shortest":
                        logging.info("Direct Copy finalize remux (%s)", remux_mode)
                    remux = self._start_ffmpeg(
                        remux_cmd, cwd=self.save_dir, creation_flags=creation_flags
                    )
                    remux_tail = []
                    copy_error = None
                    for line in remux.stdout:
                        clean = line.strip()
                        if watch_part and copy_error is None and _COPY_TIMELINE_ERROR.search(clean):
                            copy_error = clean
                        if clean:
                            logging.debug(f"[FFmpeg] {clean}")
                            remux_tail.append(clean)
                            if len(remux_tail) > 5:
                                remux_tail.pop(0)
                    self._wait_ffmpeg(remux)
                    if self.is_cancelled:
                        self._remove_partial_output()
                        raise Exception("Render cancelled by user.")
                    if watch_part and (copy_error or remux.returncode != 0):
                        self._remove_partial_output()
                        raise _OriginalCopyFailed(copy_error or "\n".join(remux_tail))
                    if remux.returncode != 0:
                        # Header rewrite failed; fall back to the raw copied file so the
                        # user still gets a playable (if slightly mis-tagged) result.
                        logging.error("Finalize remux failed:\n" + "\n".join(remux_tail))
                        if not os.path.exists(self.output_file):
                            shutil.move(temp_files[0], self.output_file)
                    else:
                        try:
                            os.remove(temp_files[0])
                        except OSError:
                            pass
                else:
                    # Directly move/rename the perfectly rendered temp file to the final destination!
                    shutil.move(temp_files[0], self.output_file)

                if self.is_cancelled:
                    self._remove_partial_output()
                    self._check_cancelled()
                self.finished_signal.emit(True, "", self.output_file)
            else:
                self.progress_signal.emit("Merging all parts...")
                concat_file = os.path.join(self.save_dir, "temp_concat_list.txt")
                
                # Create a text file with a list of chunks for FFmpeg
                with open(concat_file, "w", encoding="utf-8") as f:
                    for tmp in temp_files:
                        safe_path = tmp.replace('\\', '/')
                        # concat list quoting: a ' inside '...' is written as '\''
                        safe_path = safe_path.replace("'", "'\\''")
                        f.write(f"file '{safe_path}'\n")

                # Run the merge without compression (-c copy)
                merge = self._start_ffmpeg(
                    f'"{self.ffmpeg_exe}" -f concat -safe 0 -i "{concat_file}" -c copy -y "{self.output_file}"',
                    cwd=self.save_dir,
                    creation_flags=creation_flags,
                )
                # The pipe must be drained, or ffmpeg blocks once it fills up.
                merge_tail = []
                for line in merge.stdout:
                    clean = line.strip()
                    if clean:
                        logging.debug(f"[FFmpeg] {clean}")
                        merge_tail.append(clean)
                        if len(merge_tail) > 5:
                            merge_tail.pop(0)
                self._wait_ffmpeg(merge)

                if self.is_cancelled:
                    self._remove_partial_output()
                    raise Exception("Render cancelled by user.")

                if merge.returncode == 0:
                    self.finished_signal.emit(True, "", self.output_file) # success
                else:
                    logging.error("Merge failed:\n" + "\n".join(merge_tail))
                    self.finished_signal.emit(False, "Merge failed.", "")

        finally:
            # STEP 3: CLEANING. Remove all temporary debris
            if concat_file and os.path.exists(concat_file):
                try: os.remove(concat_file)
                except: pass
            for tmp in temp_files:
                if os.path.exists(tmp):
                    try: os.remove(tmp)
                    except: pass
            for script_file in script_files:
                if os.path.exists(script_file):
                    try:
                        os.remove(script_file)
                    except OSError:
                        pass
            for log_prefix in two_pass_logs:
                pro.remove_two_pass_logs(log_prefix)

# BACKGROUND DOWNLOAD THREAD FOR UPDATER
