"""The background render worker: a QThread that drives FFmpeg to produce the output clip.

Receives every render parameter (including the ffmpeg executable path) through its
constructor, so it carries no reference back to the application or its widgets. The
Qt-free command-building and execution logic will later move into render/command.py
and render/job.py; for now the whole worker lives here in the Qt layer.
"""
import logging
import os
import re
import shutil
import subprocess
import sys
from threading import Lock

import psutil

from PySide6.QtCore import QThread, Signal

from steempeg.core.capabilities import vaapi_device, vaapi_software_encoder
from steempeg.render.output_formats import build_audio_args, video_encoder_extra_args
from steempeg.render import pro_encoding as pro
from steempeg.render.gpu_decode import (
    ffprobe_beside,
    probe_nvdec_source,
    promote_nvdec_command,
)
from steempeg.core.dash.mpd import estimate_render_duration_sec
from steempeg.core.dash.repair import DASH_COPY_TIMESTAMP_FILTER


def _popen_cmdline(cmd: str | list[str], *, cwd: str | None, creation_flags: int, priority: str = "normal", **kwargs):
    """Run a Windows-style quoted command line on any OS.

    On Windows, ``Popen(string, shell=False)`` is a command line. On POSIX the
    same call treats the entire string as argv[0] and fails with ENOENT.
    """
    from steempeg.infra.render_priority import popen_render_command

    return popen_render_command(cmd, cwd=cwd, creation_flags=creation_flags,
                                priority=priority, **kwargs)


class _VaapiEncodeFailed(RuntimeError):
    pass


class _OriginalCopyFailed(RuntimeError):
    pass


_COPY_TIMELINE_ERROR = re.compile(
    r"non[- ]monoton\w*.*\bdts\b|\bdts\b.*out of order|corrupt(?:ed)? (?:input )?packet",
    re.IGNORECASE,
)


class RenderThread(QThread):
    progress_signal = Signal(str)  
    finished_signal = Signal(bool, str, str) 

    def __init__(self, mpd_paths, quality_text, output_file, ffmpeg_exe, save_dir, selected_encoder, video_bitrate, fps_text, audio_only, mute_audio, audio_format, audio_bitrate_kbps, target_scale_h=-1, trim_start_sec=-1.0, trim_duration_sec=-1.0, encode_speed="balanced", *, rate_control=pro.RATE_BITRATE, quality_value=-1, two_pass=False, ten_bit=False, preset="", tune="", keyint_frames=0, gpu_decode=False, process_priority="normal", smart_renderer=True):
        super().__init__()
        self.process_priority = process_priority
        self.smart_renderer = smart_renderer
        self._gpu_decode_enabled = bool(gpu_decode)
        self._nvdec_probed = False
        self._nvdec_color_suffix = ""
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
        self.current_process = None
        self._process_lock = Lock()
        self._can_pause_process = False
        self._process_has_children = False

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
            with self._process_lock:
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
    ) -> None:
        """Run one ffmpeg invocation for a part; raise on cancel / failure."""
        logging.debug(f"FFmpeg cmd for part {part_index} ({step + 1}/{steps}): {cmd}")
        process = self._start_ffmpeg(
            cmd, cwd=cwd, creation_flags=creation_flags, can_pause=True
        )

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
            if parsed_dur and parsed_dur > 0:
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
                        cpu_cmd, ten_bit=self.ten_bit, color_suffix=color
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
        )

    def cancel(self):
        """Record cancellation before touching the current FFmpeg process."""
        with self._process_lock:
            self.is_cancelled = True
            self._can_pause_process = False
            process = self.current_process
            has_children = self._process_has_children
            if process is not None and self.is_paused and process.poll() is None:
                try:
                    psutil.Process(process.pid).resume()
                except psutil.Error:
                    logging.debug("Could not resume FFmpeg PID %s before terminating it", process.pid)
        if process is not None:
            self._kill_ffmpeg(process, has_children=has_children)

    def _remove_partial_output(self):
        """Deletes the half-written output file left by a killed finalize step."""
        try:
            if self.output_file and os.path.exists(self.output_file):
                os.remove(self.output_file)
        except OSError as exc:
            logging.warning("Could not remove partial output %s: %s", self.output_file, exc)

    def toggle_pause(self):
        """Pause or resume the current encode, while it still accepts Pause."""
        with self._process_lock:
            process = self.current_process
            if self.is_cancelled or process is None or process.poll() is not None:
                return self.is_paused
            if not self.is_paused and not self._can_pause_process:
                return False

            paused = not self.is_paused
            try:
                target = psutil.Process(process.pid)
                if paused:
                    target.suspend()
                else:
                    target.resume()
            except psutil.Error:
                return self.is_paused
            self.is_paused = paused
            return paused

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
            if self._try_smart_renderer():
                return
            repair_jump = self._original_repair_jump()
            if repair_jump is not None and self._try_original_repair(repair_jump):
                return
            try:
                self._export_with_encoder_fallback(repair_fallback=repair_jump is not None)
            except _OriginalCopyFailed as exc:
                self._check_cancelled()
                logging.warning("Smart Renderer: Original copy reported a problem: %s", exc)
                repair_jump = self._original_repair_jump()
                if repair_jump is not None:
                    if self._try_original_repair(repair_jump):
                        return
                else:
                    self.progress_signal.emit("Recording problem detected. Re-encoding…")
                self._export_with_encoder_fallback(repair_fallback=True)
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

    def _run_smart_command(self, argv, *, env=None, on_frame=None):
        if on_frame is not None:
            argv = [argv[0], "-progress", "pipe:1", "-stats_period", "0.2", "-nostats", *argv[1:]]
        process = self._start_ffmpeg(
            argv, cwd=self.save_dir, creation_flags=0x08000000 if sys.platform == "win32" else 0,
            env=env, has_children=env is not None, can_pause=on_frame is not None,
        )
        try:
            if on_frame is None:
                output, _ = process.communicate()
            else:
                lines = []
                for line in process.stdout:
                    key, _, value = line.strip().partition("=")
                    if key == "frame" and value.isdecimal():
                        on_frame(int(value))
                    lines.append(line)
                output = "".join(lines)
        finally:
            self._wait_ffmpeg(process)
        self._check_cancelled()
        if process.returncode != 0:
            raise RuntimeError(output.strip()[-1000:] or f"Process exited with {process.returncode}")
        return output

    def _smart_renderer_active(self) -> bool:
        return (
            self.smart_renderer
            and not (self.trim_start_sec >= 0 and self.trim_duration_sec > 0)
            and "Original" in self.quality_text and "Target File" not in self.quality_text
            and "Original" in self.fps_text and not self.audio_only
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
                )
            except (OSError, RuntimeError, ValueError, KeyError, IndexError, TypeError) as exc:
                self._check_cancelled()
                logging.warning("Partial repair failed: %s", exc)
            else:
                self.finished_signal.emit(True, "", self.output_file)
                return True
        self.progress_signal.emit("Partial repair unavailable. Re-encoding the recording…")
        return False

    def _try_smart_renderer(self) -> bool:
        script = os.environ.get("STEEMPEG_SMART_RENDERER", "").strip()
        if not script:
            script = os.environ.get("STEEMPEG_SMART_TRIM", "").strip()
        if (
            not script or getattr(sys, "frozen", False)
            or len(self.mpd_paths) != 1
            or self.trim_start_sec < 0 or self.trim_duration_sec <= 0
            or "Original" not in self.quality_text or "Original" not in self.fps_text
            or self.audio_only or (not self.mute_audio and self.audio_format not in {"AAC", "Copy"})
            or os.path.splitext(self.output_file)[1].lower() != ".mp4"
        ):
            return False

        from steempeg.render.smart_renderer import smart_renderer

        self.progress_signal.emit("Preparing Smart Renderer…")
        try:
            smart_renderer(
                script, self.mpd_paths[0], self.output_file, self.ffmpeg_exe,
                self.trim_start_sec, self.trim_duration_sec,
                mute_audio=self.mute_audio, audio_format=self.audio_format,
                audio_bitrate=self.audio_bitrate_kbps, run=self._run_smart_command,
                progress=self.progress_signal.emit, check_cancelled=self._check_cancelled,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            self._check_cancelled()
            logging.info("Smart Renderer skipped: %s", exc)
            self.progress_signal.emit("Smart Renderer unavailable. Re-encoding…")
            return False
        self.finished_signal.emit(True, "", self.output_file)
        return True

    def _run_export(self, encoder: str, *, repair_fallback=False) -> None:
        temp_files = []
        two_pass_logs: list[str] = []
        concat_file = None
        # Tracks whether any part was produced via raw stream copy. Copied parts can
        # inherit a corrupt Steam decode timeline, so single-file output needs a final
        # remux pass (instead of a plain move) to rewrite clean container headers.
        self._stream_copy_used = False
        watch_original_copy = not repair_fallback and self._smart_renderer_active()
        try:
            creation_flags = 0x08000000 if sys.platform == "win32" else 0
            device_args = ""
            upload = ""
            software_encoder = vaapi_software_encoder(encoder)
            if software_encoder and not self.audio_only:
                device = vaapi_device(encoder, self.ffmpeg_exe)
                if device:
                    device_args = f'-vaapi_device "{device}" '
                    upload = ",format=nv12,hwupload"
                    logging.info("VAAPI export selected: %s on %s", encoder, device)
                else:
                    logging.warning("VAAPI device unavailable for %s; using %s", encoder, software_encoder)
                    encoder = software_encoder
            # Get the target extension (.mp4, .mp3, .aac) from the final output file
            _, ext = os.path.splitext(self.output_file)
            
            # STEP 1: Render each .mpd part
            for idx, mpd in enumerate(self.mpd_paths):
                if self.is_cancelled:
                    raise Exception("Render cancelled by user.")
                    
                # Use the correct extension for temporary files
                temp_mp4 = os.path.join(self.save_dir, f"temp_steempeg_part_{idx}{ext}")
                temp_files.append(temp_mp4)
                
                # Fix paths for FFmpeg (replace backslashes with forward slashes)
                safe_mpd = mpd.replace('\\', '/')

                fps_arg = ""
                if hasattr(self, 'fps_text') and "Original" not in self.fps_text:
                    match_fps = re.search(r'(\d+)', self.fps_text)
                    if match_fps:
                        fps_arg = f"-r {match_fps.group(1)} "

                # Some Steam DASH clips ship a corrupt decode timeline: the first
                # fragment carries a baseMediaDecodeTime that is offset by hundreds of
                # seconds from the rest (e.g. chunk-0 at 0s, chunk-1 at +944s). ffprobe
                # and the player hide this because they trust the presentation (PTS)
                # timeline, but a raw "-c copy" mux writes the broken DTS verbatim and
                # the muxer pads the gap, turning a 2-minute clip into a 15-minute file
                # with a frozen tail. +igndts tells ffmpeg to drop the source DTS and
                # regenerate a clean monotonic one from the (correct) PTS, which fixes
                # stream copy losslessly and is a harmless no-op for re-encodes.
                input_fix = "-fflags +igndts "

                # Companion fix for stream copy: a few Steam clips also carry one absurd
                # multi-hundred-second jump between the first fragment and the rest
                # (e.g. frame 0 at 0s, the rest anchored at +944s). The mp4 muxer turns
                # that single gap into an inflated track duration (a 2-minute clip
                # becomes a 15-minute file with a frozen tail). setts rewrites the
                # timestamps so any gap larger than 30s collapses to one normal frame
                # interval, while leaving real sub-30s gaps (legit capture stalls)
                # untouched. B-frame reorder is preserved because pts keeps its original
                # offset from dts. Applied to copy only; re-encode paths don't need it.
                copy_ts_fix = f'-bsf:v "{DASH_COPY_TIMESTAMP_FILTER}" '
                

                
                
                # --- FFMPEG COMMAND GENERATION ---
                
                # 0. Inject Trim Arguments BEFORE the input for maximum seeking speed!
                trim_args = ""
                is_trim = self.trim_start_sec >= 0 and self.trim_duration_sec > 0
                if is_trim:
                    trim_args = f"-ss {self.trim_start_sec:.3f} -t {self.trim_duration_sec:.3f} "
                trim_args = f"{trim_args}{input_fix}"

                # Trimmed stream-copy segments: the input -ss seek already lands past
                # the corrupt head fragment, so the video-only setts retimestamp isn't
                # needed. Worse, setts rewrites ONLY the video timeline (forces it to
                # start at 0) while the audio keeps its seek-relative timestamps, which
                # desynced the audio on trims ("кривой звук"). Drop setts for trims and
                # let avoid_negative_ts shift BOTH streams together so A/V stays in sync.
                if is_trim:
                    copy_ts_fix = "-avoid_negative_ts make_zero "
                
                # 1. Prepare the audio arguments
                base_audio = build_audio_args(
                    self.audio_format, self.audio_bitrate_kbps, self.mute_audio
                )
                enc = encoder
                v_extra = (
                    pro.preset_args(enc, self.preset)
                    or video_encoder_extra_args(enc, self.encode_speed)
                )
                v_extra += pro.tune_args(enc, self.tune) + pro.keyint_args(self.keyint_frames)
                pix_args = pro.ten_bit_args(enc) if self.ten_bit else ""
                # Pass-1 analysis runs (two-pass) go before ``cmd`` in this list.
                pre_cmds: list[str] = []

                # 2. Construct the final command based on video settings
                if self.audio_only:
                    cmd = f'"{self.ffmpeg_exe}" {trim_args}-i "{safe_mpd}" -vn {base_audio} -y "{temp_mp4}"'
                    
                elif "Original" in self.quality_text and "Target File" not in self.quality_text:
                    if is_trim or repair_fallback:
                        # Copy can only begin on a segment keyframe. Steam chunks are
                        # a few seconds, so the file would include that leading gap
                        # and run longer than the trim handles. Re-encode the window.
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
                        self._stream_copy_used = True
                        if self.mute_audio:
                            cmd = f'"{self.ffmpeg_exe}" {trim_args}-i "{safe_mpd}" {fps_arg}-c:v copy {copy_ts_fix}-an -y "{temp_mp4}"'
                        else:
                            cmd = f'"{self.ffmpeg_exe}" {trim_args}-i "{safe_mpd}" {fps_arg}-c copy {copy_ts_fix}-y "{temp_mp4}"'
                        
                elif "Target File Size" in self.quality_text:
                    bitrate_val = int(self.video_bitrate.replace('k', ''))
                    bufsize = f"{bitrate_val * 2}k" 
                    
                    if self.target_scale_h > 0:
                        scale_filter = f"scale=-2:min(ih\\,{self.target_scale_h})"
                    else:
                        scale_filter = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
                    
                    video = (
                        f'{device_args}{trim_args}-i "{safe_mpd}" -vf "{scale_filter}{upload}" {fps_arg}{v_extra}'
                        f"-c:v {enc} -b:v {self.video_bitrate} -maxrate {self.video_bitrate} "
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
                    match = re.search(r'^(\d+)p', self.quality_text)
                    if match:
                        target_height = match.group(1)
                        if (
                            self.rate_control == pro.RATE_QUALITY
                            and pro.supports_constant_quality(enc)
                        ):
                            rate_args = pro.constant_quality_args(enc, self.quality_value)
                        else:
                            rate_args = f"-b:v {self.video_bitrate} "
                        cmd = (
                            f'"{self.ffmpeg_exe}" {device_args}{trim_args}-i "{safe_mpd}" '
                            f'-vf "scale=-2:{target_height}{upload}" {fps_arg}{v_extra}'
                            f'-c:v {enc} {rate_args}{pix_args}{base_audio} -y "{temp_mp4}"'
                        )
                    else:
                        self._stream_copy_used = True
                        cmd = f'"{self.ffmpeg_exe}" {trim_args}-i "{safe_mpd}" {fps_arg}-c copy {copy_ts_fix}-y "{temp_mp4}"'

                expected_duration = estimate_render_duration_sec(
                    mpd,
                    trim_duration_sec=self.trim_duration_sec if is_trim else -1.0,
                )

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
                self._report_part_progress(idx, part_count, (idx + 1) * 100.0 / part_count)

            # Final check before gluing
            if self.is_cancelled:
                raise Exception("Render cancelled by user.")

            # --- FIX FOR 0 BYTES (BYPASS CONCAT FOR SINGLE FILES) ---
            # STAGE 2: Merging all rendered parts into one file
            if len(temp_files) == 1:
                # 99% of cases: No need to use the buggy 'concat' demuxer for a single file!
                self.progress_signal.emit("Finalizing...")

                if os.path.exists(self.output_file):
                    os.remove(self.output_file)

                if self._stream_copy_used:
                    # The setts pass fixes presentation timestamps but MKV/Matroska can
                    # still inherit a bogus segment Duration when audio track metadata is
                    # corrupt (Steam A/V offset clips). Remux with -shortest so the
                    # container length follows the real video packets, not INT64_MAX.
                    safe_in = temp_files[0].replace("\\", "/")
                    safe_out = self.output_file.replace("\\", "/")
                    remux_cmd = (
                        f'"{self.ffmpeg_exe}" -i "{safe_in}" '
                        f"-map 0:v:0 -map 0:a:0? -c copy -shortest "
                        f"-avoid_negative_ts make_zero -fflags +genpts "
                        f'-y "{safe_out}"'
                    )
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
            for log_prefix in two_pass_logs:
                pro.remove_two_pass_logs(log_prefix)

# BACKGROUND DOWNLOAD THREAD FOR UPDATER
