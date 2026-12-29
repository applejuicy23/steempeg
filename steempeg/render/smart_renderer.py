"""Smart Renderer helpers for selective DASH repair and frame-accurate original cuts."""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from steempeg.core.dash.health import initial_decode_timeline_jump
from steempeg.core.dash.repair import DASH_COPY_TIMESTAMP_FILTER
from steempeg.render.gpu_decode import ffprobe_beside
from steempeg.render.multi_trim import (
    compute_quantized_audio_ranges,
    normalize_sequence_ranges,
    probe_video_packets,
    slice_ranges_for_mpds,
    total_trim_duration_sec,
    validate_parts_for_stream_copy,
    verify_multi_trim_output,
)
from steempeg.render.original_cut import (
    OriginalExportError,
    SegmentCutResult,
    _TS_OFFSET,
    _build_codec_ts_args,
    _filter_decode_warnings,
    _make_cmd_progress,
    _resolve_hardware_encoder,
    _ts_concat_input,
    cut_original_segment,
    invoke_ffmpeg_run,
)
from steempeg.render.output_formats import build_audio_args


_MP4_COPY_AUDIO_CODECS = frozenset({"aac", "mp3", "alac", "ac3", "eac3", "opus"})


def _resolve_executable(exe: str) -> str:
    """Resolve an executable path or PATH command (Linux/Steam Deck system binaries)."""
    raw = str(exe or "").strip()
    if not raw:
        raise FileNotFoundError("Executable path is empty")
    found = shutil.which(raw)
    if found:
        return str(Path(found).resolve(strict=True))
    return str(Path(raw).resolve(strict=True))


class _SmoothProgress:
    """Thread-safe monotonic ``Rendering (XX.X%)`` progress emitter."""

    def __init__(self, emit, *, min_step: float = 0.2) -> None:
        self._emit = emit
        self._min_step = float(min_step)
        self._last_pct = -1.0
        self._lock = threading.Lock()

    def set_percent(self, pct: float, *, force: bool = False) -> None:
        if self._emit is None:
            return
        clamped = min(99.9, max(0.0, float(pct)))
        with self._lock:
            if not force and self._last_pct >= 0.0 and clamped < self._last_pct + self._min_step:
                return
            if clamped <= self._last_pct:
                return
            self._last_pct = clamped
            self._emit(f"Rendering ({clamped:.1f}%)")

    def subrange(self, lo: float, hi: float):
        def _update(frac: float) -> None:
            f = min(1.0, max(0.0, float(frac)))
            self.set_percent(lo + (hi - lo) * f)

        return _update


def _stage_mp4(source, work, ffmpeg, run, *, mute_audio, jump=None, on_progress=None):
    ffmpeg_prefix = [ffmpeg, "-nostdin", "-v", "error", "-y"]
    staged = work / "source.mp4"
    maps = ["-map", "0:v:0"] + ([] if mute_audio else ["-map", "0:a?"])
    input_args = ["-fflags", "+igndts"] if jump is not None else []
    if jump is not None:
        logging.info("Original: normalizing initial DASH timestamp jump of %.3fs", jump)
    # -shortest compares the broken input clocks before setts can normalize
    # them. On Steam captures with a large negative first DTS it can retain
    # just one video packet alongside the entire audio track.
    extra_copy = (
        ["-bsf:v", DASH_COPY_TIMESTAMP_FILTER, "-avoid_negative_ts", "make_zero"]
        if jump is not None
        else []
    )
    invoke_ffmpeg_run(
        run,
        [
            *ffmpeg_prefix, *input_args, "-i", str(source),
            *maps, "-c", "copy", *extra_copy, str(staged),
        ],
        on_progress=_make_cmd_progress(on_progress, 0.0, 1.0, expected_dur_sec=30.0),
    )
    if on_progress is not None:
        on_progress(1.0)
    return staged


def _probe_mpd_stream_offsets(
    ffprobe: str, mpd_path: Path, run
) -> tuple[Fraction | None, Fraction | None]:
    """Return ``(video_start_time, audio_start_time)`` for an MPD manifest."""
    try:
        info = json.loads(
            run(
                [
                    ffprobe, "-v", "error",
                    "-show_entries", "stream=codec_type,start_time",
                    "-of", "json",
                    str(mpd_path),
                ]
            )
        )
    except Exception:
        return None, None
    v_start: Fraction | None = None
    a_start: Fraction | None = None
    for s in info.get("streams") or []:
        st = s.get("start_time")
        if st in (None, "N/A", ""):
            continue
        if s.get("codec_type") == "video" and v_start is None:
            v_start = Fraction(str(st))
        elif s.get("codec_type") == "audio" and a_start is None:
            a_start = Fraction(str(st))
    return v_start, a_start


def repair_original_export(
    source, output, ffmpeg_exe, jump, *, mute_audio, run, progress, check_cancelled,
    preferred_encoder: str = "",
):
    """Encode the damaged opening and copy from the next independently decodable keyframe."""
    source, output = Path(source).resolve(strict=True), Path(output).absolute()
    ffmpeg = _resolve_executable(ffmpeg_exe)
    ffprobe = _resolve_executable(ffprobe_beside(ffmpeg))
    ff = [ffmpeg, "-nostdin", "-v", "error", "-y"]
    probe = [ffprobe, "-v", "error", "-select_streams", "v:0", "-of", "json"]
    ts = ["-output_ts_offset", "10", "-mpegts_copyts", "1", "-muxdelay", "0", "-f", "mpegts"]
    with TemporaryDirectory(prefix="steempeg-repair-", dir=output.parent) as directory:
        work = Path(directory)
        staged = _stage_mp4(source, work, ffmpeg, run, mute_audio=mute_audio, jump=jump)
        info = json.loads(run([*probe, "-show_entries",
                               "stream=codec_name,profile,pix_fmt,time_base,color_range,color_space,color_transfer,color_primaries:"
                               "packet=pts,dts,flags:format=duration", str(staged)]))
        video = info["streams"][0]
        packets = info["packets"]
        codec = str(video["codec_name"]).lower()
        if codec != "hevc" and not (
            codec == "h264"
            and video.get("profile") in {"Constrained Baseline", "Baseline", "Main", "High"}
        ):
            raise RuntimeError(f"Partial repair does not support {codec} {video.get('profile', '')}")
        hw_enc = _resolve_hardware_encoder(codec, preferred_encoder)

        base = Fraction(video["time_base"])
        first = min(packet["pts"] for packet in packets)
        # _stage_mp4 already collapsed the initial DTS gap; only re-encode the
        # damaged opening chunk (capped at 6s) up to the next clean keyframe.
        repair_span = min(float(jump), 6.0)
        first_safe = first + Fraction(str(repair_span)) / base
        split = next((packet for packet in packets
                      if packet["pts"] >= first_safe and "K" in packet.get("flags", "")), None)
        if split is None:
            fallback_safe = first + Fraction(1, 1) / base
            split = next(
                (
                    packet
                    for packet in packets
                    if packet["pts"] >= fallback_safe and "K" in packet.get("flags", "")
                ),
                None,
            ) or next(
                (
                    packet
                    for packet in packets
                    if packet["pts"] > first and "K" in packet.get("flags", "")
                ),
                None,
            )
        if split is None:
            raise RuntimeError("No keyframe after the damaged opening")
        split_pts = split["pts"]
        split_seconds = float(split_pts * base)
        head_count = sum(packet["pts"] < split_pts for packet in packets)
        tail_count = len(packets) - head_count
        minutes, seconds = divmod(round((split_pts - first) * base), 60)
        fixing_label = f"Fixing 0:00–{minutes}:{seconds:02d}"
        fixing_end = 100.0 * head_count / len(packets)
        copying_end = fixing_end + (99.9 - fixing_end) * 0.45
        merging_start = fixing_end + (99.9 - fixing_end) * 0.55

        def report(label, start_pct, end_pct, frames, total_frames):
            percent = start_pct + (end_pct - start_pct) * min(1, max(0, frames) / total_frames)
            progress(f"{label} ({min(percent, 99.9):.1f}%)")

        progress(f"{fixing_label} (0.0%)")
        logging.info("Original repair: encoding %d frames and copying %d frames",
                     head_count, tail_count)

        head, tail, combined = (work / name for name in ("head.ts", "tail.ts", "combined.ts"))
        # Shift the re-encoded DTS by the copied keyframe's reorder delay.
        delay = float((split_pts - split["dts"]) * base)

        def _head_cmd(use_hw: bool) -> list[str]:
            encoder = _build_codec_ts_args(
                video, preferred_encoder=preferred_encoder, use_hw=use_hw
            )
            return [
                *ff, "-copyts", "-i", str(staged), "-map", "0:v:0",
                "-vf", f"trim=end_pts={split_pts}",
                *encoder, "-fps_mode", "passthrough", "-enc_time_base:v", "demux",
                "-bsf:v", f"setts=dts=DTS-({delay})/TB", *ts, str(head),
            ]

        on_head_frame = lambda frame: report(fixing_label, 0.0, fixing_end, frame, head_count)
        if hw_enc is not None:
            try:
                run(_head_cmd(use_hw=True), on_frame=on_head_frame)
            except RuntimeError as exc:
                check_cancelled()
                logging.warning(
                    "Original repair: hardware encoder %s failed (%s); falling back to CPU",
                    hw_enc, exc,
                )
                run(_head_cmd(use_hw=False), on_frame=on_head_frame)
        else:
            run(_head_cmd(use_hw=False), on_frame=on_head_frame)
        report("Rendering", fixing_end, copying_end, 0, tail_count)
        run([*ff, "-copyts", "-seek_timestamp", "1", "-ss", f"{split_seconds:.6f}",
             "-i", str(staged), "-map", "0:v:0", "-c", "copy", "-copypriorss", "1",
             "-bsf:v", rf"noise=drop=lt(pts\,{split_pts})", *ts, str(tail)],
            on_frame=lambda frame: report("Rendering", fixing_end, copying_end, frame, tail_count))
        # Both streams carry their parameter sets in-band and share the same
        # clock. The healthy suffix needs its own codec headers after the seam.
        concat_input = _ts_concat_input([head, tail], combined, check_cancelled)
        report("Rendering", copying_end, merging_start, 1, 1)
        cut = work / "repaired.mp4"
        tag = "hev1" if codec == "hevc" else "avc3"
        run([*ff, "-copyts", "-itsoffset", "-10", "-i", concat_input, "-i", str(staged),
             "-map", "0:v:0", "-map", "1:a?", "-c", "copy", "-tag:v", tag,
             "-output_ts_offset", f"{-float(first * base):.6f}", "-movflags", "+faststart", str(cut)],
            on_frame=lambda frame: report("Rendering", merging_start, 99.9, frame, len(packets)))

        progress("Rendering (99.9%)")
        result = json.loads(run([*probe, "-show_entries", "packet=dts:format=duration", str(cut)]))
        dts = [packet["dts"] for packet in result["packets"]]
        if (len(dts) != len(packets) or any(a >= b for a, b in zip(dts, dts[1:]))
                or abs(float(result["format"]["duration"]) - float(info["format"]["duration"])) > 0.5):
            raise RuntimeError("The repaired file has unexpected frames or timestamps")
        for start in (0.0, max(0, split_seconds - float(first * base) - 1)):
            warnings = run([*ff, "-xerror", "-ss", f"{start:.6f}", "-i", str(cut),
                            "-t", "3", "-map", "0:v:0", "-fps_mode", "passthrough",
                            "-enc_time_base:v", "demux", "-f", "null", "-"])
            cleaned = _filter_decode_warnings(warnings or "")
            if cleaned:
                raise RuntimeError(cleaned)
        check_cancelled()
        os.replace(cut, output)


def _probe_original_source(
    ffprobe: str, staged: Path, run
) -> tuple[dict, dict | None, float]:
    """Probe staged video/audio stream metadata and duration without full-file keyframe scan."""
    info = json.loads(
        run(
            [
                ffprobe,
                "-v", "error",
                "-show_entries",
                (
                    "stream=index,codec_type,codec_name,codec_tag_string,profile,level,pix_fmt,"
                    "width,height,sample_aspect_ratio,time_base,r_frame_rate,avg_frame_rate,"
                    "start_time,duration,color_range,color_space,color_transfer,color_primaries:"
                    "stream_disposition=attached_pic:"
                    "stream_side_data=rotation:"
                    "format=duration,start_time"
                ),
                "-of", "json",
                str(staged),
            ]
        )
    )
    streams = info.get("streams") or []
    videos = [
        s for s in streams
        if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    if len(videos) != 1 or len(audios) > 1:
        raise OriginalExportError(
            "Original stream-copy export requires one video track and at most one audio track. "
            "Select a re-encoding preset (such as 1440p, 1080p, or 720p) to re-encode."
        )
    video = videos[0]
    codec = str(video.get("codec_name") or "").lower()
    if codec not in {"h264", "hevc"}:
        raise OriginalExportError(
            f"Original stream-copy export only supports H.264 and HEVC video (got '{codec}'). "
            "Select a re-encoding preset (such as 1440p, 1080p, or 720p) to re-encode."
        )
    if any(sd.get("rotation") for sd in (video.get("side_data_list") or [])):
        raise OriginalExportError(
            "Original stream-copy export does not support rotated video streams. "
            "Select a re-encoding preset to re-encode."
        )
    audio = audios[0] if audios else None
    fmt = info.get("format") or {}
    dur = float(fmt.get("duration") or video.get("duration") or 0.0)
    if fmt.get("start_time") not in (None, "N/A", ""):
        video["_format_start_time"] = fmt.get("start_time")
    return video, audio, dur


def export_original_trimmed(
    mpd_paths,
    output,
    ffmpeg_exe,
    ranges,
    *,
    repair_damage: bool,
    deep_verify: bool = False,
    mute_audio: bool,
    audio_format: str,
    audio_bitrate: str,
    preferred_encoder: str = "",
    run,
    progress,
    check_cancelled,
) -> dict:
    """Export 1 or more Trim ranges in Original mode with stream copy and optional local repair.

    Healthy interior GOPs are always stream-copied without full-clip re-encoding regardless of
    whether ``repair_damage`` (Smart Renderer) is enabled. When ``repair_damage=True``, each Trim
    is checked for damage and only damaged GOPs are locally decoded and repaired.
    """
    sources = [mpd_paths] if isinstance(mpd_paths, (str, os.PathLike)) else list(mpd_paths or [])
    if not sources:
        raise OriginalExportError("No source media files found for Original export.")

    output_path = Path(output).absolute()
    if output_path.suffix.lower() != ".mp4":
        raise OriginalExportError(
            f"Original trimmed export requires an MP4 container (got '{output_path.suffix}'). "
            "Switch Container to MP4 or select a re-encoding preset."
        )
    if not mute_audio and audio_format not in {"AAC", "Copy"}:
        raise OriginalExportError(
            f"Original trimmed export needs AAC or Copy audio inside MP4 (got '{audio_format}'). "
            "Switch Audio Format or select a re-encoding preset."
        )

    for src in sources:
        resolved_src = Path(src).resolve(strict=True)
        same_target = output_path.exists() and output_path.samefile(resolved_src)
        if output_path == resolved_src or same_target:
            raise OriginalExportError("Original export output path refers to the source file.")

    norm_ranges = normalize_sequence_ranges(ranges)
    if not norm_ranges:
        raise OriginalExportError("Original trimmed export requires at least one valid trim range.")

    ffmpeg = _resolve_executable(ffmpeg_exe)
    ffprobe = _resolve_executable(ffprobe_beside(ffmpeg))
    ff = [ffmpeg, "-nostdin", "-v", "error", "-y"]

    sliced = slice_ranges_for_mpds(
        [str(s) for s in sources], norm_ranges, ffprobe_exe=ffprobe, preserve_order=True
    )
    if not sliced:
        raise OriginalExportError("No valid trim ranges overlap the source recording.")

    with TemporaryDirectory(prefix="steempeg-original-trim-", dir=output_path.parent) as directory:
        work = Path(directory)
        staged_sources: list[dict] = []
        staged_by_src: dict[str, int] = {}
        bounds_by_src: dict[str, tuple[float, float]] = {}
        for raw_src, local_ranges in sliced:
            lo = min(float(ls) for ls, _ in local_ranges)
            hi = max(float(le) for _, le in local_ranges)
            prev_b = bounds_by_src.get(raw_src)
            bounds_by_src[raw_src] = (
                (min(prev_b[0], lo), max(prev_b[1], hi)) if prev_b is not None else (lo, hi)
            )
        seg_jobs: list[dict] = []
        global_idx = 0
        smooth = _SmoothProgress(progress)
        has_mpd = any(Path(src_p).suffix.lower() == ".mpd" for src_p, _ in sliced)
        stage_hi = 32.0 if has_mpd else 5.0
        cut_lo = stage_hi
        cut_hi = 70.0

        for src_idx, (raw_src, local_ranges) in enumerate(sliced):
            check_cancelled()
            if raw_src in staged_by_src:
                cached_idx = staged_by_src[raw_src]
                v_off = staged_sources[cached_idx]["video_offset"]
                for ls, le in local_ranges:
                    s_abs = v_off + Fraction(str(ls))
                    e_abs = v_off + Fraction(str(le))
                    if s_abs < 0 or e_abs <= s_abs:
                        raise OriginalExportError("Cannot cut a negative or empty timestamp range.")
                    seg_jobs.append(
                        {
                            "global_idx": global_idx,
                            "src_idx": cached_idx,
                            "local_range": (float(ls), float(le)),
                            "abs_start": s_abs,
                            "abs_end": e_abs,
                        }
                    )
                    global_idx += 1
                continue

            src_path = Path(raw_src).resolve(strict=True)
            staged = src_path
            base_offset: Fraction | None = None
            audio_offset_override: Fraction | None = None
            src_lo = stage_hi * (src_idx / max(1, len(sliced)))
            src_hi = stage_hi * ((src_idx + 1) / max(1, len(sliced)))
            stage_cb = smooth.subrange(src_lo, src_hi)

            if src_path.suffix.lower() == ".mpd":
                logging.debug("Original export: staging DASH stream %s", src_path)
                src_work = work / f"src_{src_idx:03d}"
                src_work.mkdir(parents=True, exist_ok=True)
                # Like untrimmed Original, normalize the container clock even
                # with Smart Renderer off. Seeking before setts can put cuts
                # in a phantom gap. This step only copies packets.
                jump = initial_decode_timeline_jump(str(src_path.parent))
                min_s, max_e = bounds_by_src[raw_src]
                win_lo = max(0.0, min_s - 10.0)
                win_hi = max_e + 8.0
                maps = ["-map", "0:v:0"] + ([] if mute_audio else ["-map", "0:a?"])
                windowed_ok = False
                if jump is None:
                    win_mp4 = src_work / "window.mp4"
                    try:
                        if win_lo <= 0.0:
                            exp_dur = max(1.0, win_hi)
                            invoke_ffmpeg_run(
                                run,
                                [
                                    *ff, "-to", f"{win_hi:.6f}", "-i", str(src_path),
                                    *maps, "-c", "copy", str(win_mp4),
                                ],
                                on_progress=_make_cmd_progress(
                                    stage_cb, 0.0, 1.0,
                                    expected_frames=max(1, round(exp_dur * 60.0)),
                                    expected_dur_sec=exp_dur,
                                ),
                            )
                            vm, am, sd = _probe_original_source(ffprobe, win_mp4, run)
                            if sd >= max_e - 0.25:
                                staged = win_mp4
                                video_meta, audio_meta, staged_dur = vm, am, sd
                                windowed_ok = True
                        else:
                            mpd_v_start, mpd_a_start = _probe_mpd_stream_offsets(
                                ffprobe, src_path, run
                            )
                            if mpd_v_start is not None:
                                exp_dur = max(1.0, win_hi - win_lo)
                                invoke_ffmpeg_run(
                                    run,
                                    [
                                        *ff, "-ss", f"{win_lo:.6f}", "-to", f"{win_hi:.6f}",
                                        "-i", str(src_path), *maps, "-c", "copy", "-copyts",
                                        str(win_mp4),
                                    ],
                                    on_progress=_make_cmd_progress(
                                        stage_cb, 0.0, 1.0,
                                        expected_frames=max(1, round(exp_dur * 60.0)),
                                    ),
                                )
                                vm, am, sd = _probe_original_source(ffprobe, win_mp4, run)
                                v_orig = Fraction(str(vm.get("start_time") or "0"))
                                v_lim = v_orig + Fraction(str(sd))
                                need_s = mpd_v_start + Fraction(str(min_s))
                                need_e = mpd_v_start + Fraction(str(max_e)) - Fraction(1, 5)
                                if v_orig <= need_s and v_lim >= need_e:
                                    staged = win_mp4
                                    video_meta, audio_meta, staged_dur = vm, am, sd
                                    base_offset = mpd_v_start
                                    audio_offset_override = (
                                        (mpd_a_start - mpd_v_start)
                                        if mpd_a_start is not None
                                        else Fraction(0)
                                    )
                                    windowed_ok = True
                    except Exception as exc:
                        check_cancelled()
                        logging.debug("Windowed DASH stage fell back to full remux: %s", exc)
                if not windowed_ok:
                    try:
                        staged = _stage_mp4(
                            src_path, src_work, ffmpeg, run,
                            mute_audio=mute_audio, jump=jump, on_progress=stage_cb,
                        )
                    except Exception as exc:
                        check_cancelled()
                        raise OriginalExportError(
                            f"Could not remux DASH stream for Original export: {exc}. "
                            "Select a re-encoding preset if the manifest cannot be stream-copied."
                        ) from exc
                    video_meta, audio_meta, staged_dur = _probe_original_source(
                        ffprobe, staged, run
                    )
            else:
                jump = None
                video_meta, audio_meta, staged_dur = _probe_original_source(ffprobe, staged, run)
                stage_cb(1.0)

            codec = str(video_meta.get("codec_name") or "").lower()
            v_stream_start = Fraction(str(video_meta.get("start_time") or "0"))
            fmt_start = Fraction(str(video_meta.get("_format_start_time") or v_stream_start))
            video_offset = base_offset if base_offset is not None else v_stream_start
            if audio_offset_override is not None:
                audio_offset = audio_offset_override
            else:
                a_start = Fraction(str((audio_meta or {}).get("start_time") or "0"))
                audio_offset = a_start - video_offset
            audio_source_offset = video_offset - fmt_start
            audio_max_end = float(staged_dur)
            common_tag = "hev1" if codec == "hevc" else "avc1"
            staged_sources_idx = len(staged_sources)
            staged_by_src[raw_src] = staged_sources_idx
            staged_sources.append(
                {
                    "staged": staged,
                    "video_meta": video_meta,
                    "audio_meta": audio_meta,
                    "staged_dur": staged_dur,
                    "fmt_start": fmt_start,
                    "has_jump": jump is not None,
                    "audio_source_offset": audio_source_offset,
                    "audio_max_end": audio_max_end,
                    "codec": codec,
                    "video_offset": video_offset,
                    "audio_offset": audio_offset,
                    "tag": common_tag,
                }
            )
            for ls, le in local_ranges:
                s_abs = video_offset + Fraction(str(ls))
                e_abs = video_offset + Fraction(str(le))
                if s_abs < 0 or e_abs <= s_abs:
                    raise OriginalExportError("Cannot cut a negative or empty timestamp range.")
                seg_jobs.append(
                    {
                        "global_idx": global_idx,
                        "src_idx": staged_sources_idx,
                        "local_range": (float(ls), float(le)),
                        "abs_start": s_abs,
                        "abs_end": e_abs,
                    }
                )
                global_idx += 1

        seg_results: dict[int, SegmentCutResult] = {}
        logging.info(
            "Original export: %s %d segment(s) (encoder=%s)",
            "checking & cutting" if repair_damage else "cutting",
            len(seg_jobs),
            preferred_encoder or "cpu",
        )
        smooth.set_percent(cut_lo)

        seg_fracs = [0.0] * len(seg_jobs)
        seg_lock = threading.Lock()

        def _make_seg_progress(idx: int):
            def _update(frac: float) -> None:
                with seg_lock:
                    clamped = min(1.0, max(0.0, float(frac)))
                    if clamped > seg_fracs[idx]:
                        seg_fracs[idx] = clamped
                    avg = sum(seg_fracs) / max(1, len(seg_fracs))
                smooth.set_percent(cut_lo + (cut_hi - cut_lo) * avg)

            return _update

        def _do_cut(item: dict) -> SegmentCutResult:
            src_info = staged_sources[item["src_idx"]]
            g_idx = int(item["global_idx"])
            return cut_original_segment(
                staged=src_info["staged"],
                video_meta=src_info["video_meta"],
                staged_dur=src_info["staged_dur"],
                start_pts=item["abs_start"],
                end_pts=item["abs_end"],
                work=work,
                index=g_idx,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                tag=src_info["tag"],
                repair_damage=repair_damage,
                deep_verify=bool(deep_verify or src_info["has_jump"]),
                skip_mp4_mux=(len(seg_jobs) == 1),
                preferred_encoder=preferred_encoder,
                on_progress=_make_seg_progress(g_idx),
                run=run,
                check_cancelled=check_cancelled,
            )

        try:
            for item in seg_jobs:
                check_cancelled()
                res = _do_cut(item)
                seg_results[res.index] = res
        except OriginalExportError:
            raise
        except Exception as exc:
            check_cancelled()
            raise OriginalExportError(
                f"Original stream-copy export failed: {exc}. "
                "Choose a re-encoding preset (such as 1440p, 1080p, or 720p) to re-encode."
            ) from exc

        ordered_results = [seg_results[i] for i in range(len(seg_jobs))]
        ordered_parts = [r.part_path for r in ordered_results]
        part_probes = [
            r.part_probe
            if r.part_probe is not None
            else probe_video_packets(ffprobe, str(r.part_path), include_extradata=True)
            for r in ordered_results
        ]
        smooth.set_percent(70.5)
        if len(ordered_parts) >= 2:
            logging.debug("Original export: checking stream-copy compatibility")
            ok, reason, common_tag = validate_parts_for_stream_copy(
                part_probes, require_time_base="1/90000"
            )
            if not ok:
                raise OriginalExportError(
                    f"Original stream-copy cannot join these segments safely: {reason}. "
                    "Select a re-encoding preset to re-encode instead."
                )
        else:
            common_tag = staged_sources[0]["tag"]

        check_cancelled()
        smooth.set_percent(71.0)
        logging.debug("Original export: joining video & synced audio into %s", output_path)
        joined = work / "joined.mp4"
        all_have_audio = all(bool(staged_sources[j["src_idx"]]["audio_meta"]) for j in seg_jobs)
        has_audio = all_have_audio and not mute_audio

        direct_ts_mux = (
            len(ordered_results) == 1
            and ordered_results[0].ts_concat_input is not None
            and ordered_results[0].ts_first_pts is not None
        )
        if len(ordered_parts) >= 2:
            concat_list = work / "concat.txt"
            concat_list.write_text(
                "\n".join(
                    f"file '{p.as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'"
                    for p in ordered_parts
                ),
                encoding="utf-8",
            )
            video_inputs = ["-f", "concat", "-safe", "0", "-i", str(concat_list)]
        elif direct_ts_mux:
            first_pts = ordered_results[0].ts_first_pts
            assert first_pts is not None
            shift = -(_TS_OFFSET + float(first_pts))
            video_inputs = [
                "-copyts",
                "-itsoffset",
                f"{shift:.6f}",
                "-i",
                str(ordered_results[0].ts_concat_input),
            ]
        else:
            video_inputs = ["-i", str(ordered_parts[0])]

        expected_packets = sum(int(p["packets"]) for p in part_probes)
        expected_v_dur = sum(float(p["v_dur"]) for p in part_probes)

        if has_audio:
            copy_audio_cmd_parts: tuple[list[str], str] | None = None
            if direct_ts_mux and audio_format in {"Copy", "AAC"}:
                item0 = seg_jobs[0]
                s_info0 = staged_sources[item0["src_idx"]]
                a_meta0 = s_info0["audio_meta"] or {}
                a_codec0 = str(a_meta0.get("codec_name") or "").lower()
                a_tb_raw = a_meta0.get("time_base")
                q_row0 = compute_quantized_audio_ranges(
                    [item0["local_range"]],
                    [part_probes[0]],
                    source_video_offset=float(s_info0["video_offset"]),
                    source_duration=float(s_info0["fmt_start"]) + float(s_info0["audio_max_end"]),
                )[0]
                a_start0, a_end0, target_dur0 = q_row0
                silence0 = float(s_info0["audio_offset"]) - item0["local_range"][0]
                if (
                    a_codec0 in _MP4_COPY_AUDIO_CODECS
                    and a_tb_raw not in (None, "", "N/A", "0/0")
                    and silence0 <= 0.001
                    and (a_end0 - a_start0) >= (target_dur0 - 0.002)
                ):
                    a_tb = Fraction(str(a_tb_raw))
                    end_ticks = max(1, round(Fraction(str(target_dur0)) / a_tb))
                    fmt_start_f = float(s_info0["fmt_start"])
                    rel_seek = max(0.0, a_start0 - fmt_start_f - 1.0)
                    rel_end = max(rel_seek + 1.0, (a_end0 - fmt_start_f) + 2.0)
                    copy_audio_args = [
                        "-vn",
                        "-ss", f"{rel_seek:.6f}",
                        "-to", f"{rel_end:.6f}",
                        "-itsoffset", f"{-a_start0:.6f}",
                        "-i", str(s_info0["staged"]),
                    ]
                    copy_bsf = f"noise=drop=lt(pts\\,0)+gte(pts\\,{end_ticks})"
                    copy_audio_cmd_parts = (copy_audio_args, copy_bsf)

            if copy_audio_cmd_parts is not None:
                logging.info(
                    "Original export: single-trim audio stream copy enabled (codec=%s)",
                    a_codec0,
                )
                copy_audio_args, copy_bsf = copy_audio_cmd_parts
                join_cmd = [
                    *ff,
                    *video_inputs,
                    *copy_audio_args,
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "copy", "-tag:v", common_tag,
                    "-c:a", "copy",
                    "-bsf:a", copy_bsf,
                    str(joined),
                ]
            else:
                logging.debug(
                    "Original export: re-encoding audio via filter_complex "
                    "(format=%s, segments=%d)",
                    audio_format,
                    len(seg_jobs),
                )
                audio_inputs: list[str] = []
                for s_info in staged_sources:
                    audio_inputs += ["-i", str(s_info["staged"])]
                fc_parts: list[str] = []
                labels: list[str] = []
                for idx, item in enumerate(seg_jobs):
                    s_info = staged_sources[item["src_idx"]]
                    a_src_offset = (
                        float(s_info["video_offset"])
                        if direct_ts_mux
                        else float(s_info["audio_source_offset"])
                    )
                    a_src_dur = (
                        float(s_info["fmt_start"]) + float(s_info["audio_max_end"])
                        if direct_ts_mux
                        else float(s_info["audio_max_end"])
                    )
                    q_row = compute_quantized_audio_ranges(
                        [item["local_range"]],
                        [part_probes[idx]],
                        source_video_offset=a_src_offset,
                        source_duration=a_src_dur,
                    )[0]
                    a_start, a_end, target_dur = q_row
                    a_inp = 1 + int(item["src_idx"])
                    chain = (
                        f"[{a_inp}:a]atrim=start={a_start:.6f}:end={a_end:.6f},"
                        "asetpts=PTS-STARTPTS"
                    )
                    # atrim works on the input timeline, which already includes
                    # the audio start offset. Preserve any leading silence instead
                    # of advancing the soundtrack by that offset on every cut.
                    silence = float(s_info["audio_offset"]) - item["local_range"][0]
                    if silence > 0.001:
                        chain += f",adelay={round(silence * 1000)}:all=1"
                    if silence > 0.001 or (a_end - a_start) < (target_dur - 0.002):
                        chain += f",apad=whole_dur={target_dur:.6f}"
                        chain += f",atrim=duration={target_dur:.6f}"
                    chain += f"[a{idx}]"
                    fc_parts.append(chain)
                    labels.append(f"[a{idx}]")
                audio_fc = work / "audio_fc.txt"
                if len(labels) == 1:
                    audio_fc.write_text(fc_parts[0].replace("[a0]", "[aout]"), encoding="utf-8")
                else:
                    audio_fc.write_text(
                        ";".join(fc_parts)
                        + f";{''.join(labels)}concat=n={len(labels)}:v=0:a=1[aout]",
                        encoding="utf-8",
                    )
                eff_audio_fmt = "AAC" if audio_format == "Copy" else audio_format
                audio_args = build_audio_args(eff_audio_fmt, audio_bitrate, False).split()
                join_cmd = [
                    *ff,
                    *video_inputs,
                    *audio_inputs,
                    "-/filter_complex", str(audio_fc),
                    "-map", "0:v:0", "-map", "[aout]",
                    "-c:v", "copy", "-tag:v", common_tag,
                    *audio_args,
                    str(joined),
                ]
        else:
            join_cmd = [
                *ff,
                *video_inputs,
                "-map", "0:v:0",
                "-c:v", "copy", "-tag:v", common_tag,
                "-an",
                str(joined),
            ]
        invoke_ffmpeg_run(
            run,
            join_cmd,
            on_progress=_make_cmd_progress(
                smooth.subrange(71.0, 96.0),
                0.0,
                1.0,
                expected_frames=expected_packets,
                expected_dur_sec=expected_v_dur,
            ),
        )

        check_cancelled()
        smooth.set_percent(96.0)
        logging.debug("Original export: verifying output seams and sync")
        expected_req_dur = total_trim_duration_sec(norm_ranges)
        seam_times: list[float] = []
        acc = 0.0
        for i, p in enumerate(part_probes):
            seg_rel_s = seg_jobs[i]["local_range"][0]
            for rep_s, rep_e in ordered_results[i].repaired_intervals:
                seam_times.append(acc + max(0.0, rep_s - seg_rel_s))
                seam_times.append(acc + max(0.0, rep_e - seg_rel_s))
            acc += float(p["v_dur"])
            if i < len(part_probes) - 1:
                seam_times.append(acc)

        verify_stats = verify_multi_trim_output(
            joined,
            expected_packets=expected_packets,
            expected_v_dur=expected_v_dur,
            expected_requested_dur=expected_req_dur,
            seam_times=seam_times,
            has_audio=has_audio,
            ffmpeg_exe=ffmpeg,
            ffprobe_exe=ffprobe,
            run=run,
            verify_seams_if_empty=bool(repair_damage),
        )

        copied_frames = sum(r.copied_frames for r in ordered_results)
        edge_frames = sum(r.edge_frames for r in ordered_results)
        repaired_frames = sum(r.repaired_frames for r in ordered_results)
        damaged_gops = sum(r.damaged_gops for r in ordered_results)
        logging.info(
            "Original export OK (repair=%s): segments=%d copied=%d edge=%d repaired=%d "
            "damaged_gops=%d pkts=%d v_dur=%.3fs A-V=%+.1fms seams=%d",
            repair_damage,
            len(ordered_results),
            copied_frames,
            edge_frames,
            repaired_frames,
            damaged_gops,
            verify_stats["packets"],
            verify_stats["v_dur"],
            verify_stats["av_diff_ms"],
            verify_stats["seams_checked"],
        )

        check_cancelled()
        smooth.set_percent(99.9, force=True)
        os.replace(joined, output_path)
        return {
            **verify_stats,
            "repair_damage": bool(repair_damage),
            "segments": len(ordered_results),
            "copied_frames": copied_frames,
            "edge_frames": edge_frames,
            "repaired_frames": repaired_frames,
            "damaged_gops": damaged_gops,
            "modes": [r.mode for r in ordered_results],
        }
