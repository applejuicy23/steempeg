"""Multi-Trim FFmpeg filter graph, stream probing, compatibility, and verification helpers.

Pure Python (no Qt) module shared by ``RenderThread`` (universal ``filter_complex``
Multi-Trim exports) and ``smart_renderer.hybrid_smart_renderer`` (stream-copy validation,
frame-quantized Mode B audio alignment, and post-join verification).
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable, Sequence

from steempeg.core.dash import discovery

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_H264_PROFILES = {
    "Baseline": "baseline",
    "Constrained Baseline": "baseline",
    "Main": "main",
    "High": "high",
    "High 10": "high10",
    "High 4:2:2": "high422",
    "High 4:4:4 Predictive": "high444",
}


def normalize_trim_ranges(
    ranges: Sequence[tuple[float, float]] | None,
) -> list[tuple[float, float]]:
    """Return finite, sorted, non-overlapping ``(start_sec, end_sec)`` intervals."""
    if not ranges:
        return []
    cleaned: list[tuple[float, float]] = []
    for item in ranges:
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            continue
        try:
            start = float(item[0])
            end = float(item[1])
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(start) and math.isfinite(end)):
            continue
        start = max(0.0, start)
        if end <= start:
            continue
        cleaned.append((start, end))
    if not cleaned:
        return []
    cleaned.sort(key=lambda pair: (pair[0], pair[1]))
    merged: list[tuple[float, float]] = []
    for start, end in cleaned:
        if merged:
            start = max(start, merged[-1][1])
        if end > start:
            merged.append((start, end))
    return merged


def total_trim_duration_sec(ranges: Sequence[tuple[float, float]]) -> float:
    """Return total duration in seconds across all normalized trim intervals."""
    return sum(max(0.0, float(end) - float(start)) for start, end in ranges)


def normalize_sequence_ranges(
    ranges: Sequence[tuple[float, float]] | None,
) -> list[tuple[float, float]]:
    """Return finite ``(start_sec, end_sec)`` intervals preserving sequence order and repeats."""
    if not ranges:
        return []
    cleaned: list[tuple[float, float]] = []
    for item in ranges:
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            continue
        try:
            start = float(item[0])
            end = float(item[1])
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(start) and math.isfinite(end)):
            continue
        start = max(0.0, start)
        if end <= start:
            continue
        cleaned.append((start, end))
    return cleaned


def separate_clip_output_path(base_output: str, index: int, total: int) -> str:
    """Return ``<stem>_part01<ext>`` for separate-clips Sequence Rendering export."""
    root, ext = os.path.splitext(str(base_output))
    width = max(2, len(str(max(1, int(total)))))
    return f"{root}_part{int(index):0{width}d}{ext}"


def slice_ranges_for_mpds(
    mpd_paths: Sequence[str],
    ranges: Sequence[tuple[float, float]],
    ffprobe_exe: str = "",
    *,
    preserve_order: bool = False,
) -> list[tuple[str, list[tuple[float, float]]]]:
    """Slice clip-timeline ranges into local intervals per MPD file."""
    norm_ranges = (
        normalize_sequence_ranges(ranges) if preserve_order else normalize_trim_ranges(ranges)
    )
    if not mpd_paths or not norm_ranges:
        return []
    if len(mpd_paths) == 1:
        return [(mpd_paths[0], norm_ranges)]

    spans: list[tuple[str, float, float]] = []
    cursor = 0.0
    for idx, path in enumerate(mpd_paths):
        dur = _mpd_duration_seconds(path, ffprobe_exe=ffprobe_exe)
        if dur is None or dur <= 0:
            if idx == len(mpd_paths) - 1 and not spans:
                return [(path, norm_ranges)]
            continue
        part_end = cursor + dur
        spans.append((path, cursor, part_end))
        cursor = part_end

    if not spans:
        return [(mpd_paths[0], norm_ranges)]

    if preserve_order:
        runs: list[tuple[str, list[tuple[float, float]]]] = []
        for s, e in norm_ranges:
            for path, p_start, p_end in spans:
                lo = max(s, p_start)
                hi = min(e, p_end)
                if hi > lo:
                    local_pair = (lo - p_start, hi - p_start)
                    if runs and runs[-1][0] == path:
                        runs[-1][1].append(local_pair)
                    else:
                        runs.append((path, [local_pair]))
        return runs or [(mpd_paths[0], norm_ranges)]

    out: list[tuple[str, list[tuple[float, float]]]] = []
    for path, p_start, p_end in spans:
        local: list[tuple[float, float]] = []
        for s, e in norm_ranges:
            lo = max(s, p_start)
            hi = min(e, p_end)
            if hi > lo:
                local.append((lo - p_start, hi - p_start))
        if local:
            out.append((path, local))
    return out or [(mpd_paths[0], norm_ranges)]


def _mpd_duration_seconds(path: str, *, ffprobe_exe: str = "") -> float | None:
    try:
        with open(path, encoding="utf-8") as handle:
            parsed = discovery.parse_duration_seconds(handle.read())
        if parsed and parsed > 0:
            return float(parsed)
    except OSError:
        pass
    if ffprobe_exe:
        try:
            streams = probe_media_streams(ffprobe_exe, path)
            dur = float(streams.get("format", {}).get("duration") or 0.0)
            if dur > 0:
                return dur
        except Exception:
            pass
    return None


def _default_probe_run(argv: Sequence[str]) -> str:
    res = subprocess.run(
        list(argv),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW,
    )
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "").strip()[-400:]
        raise RuntimeError(msg or f"ffprobe exited with {res.returncode}")
    return res.stdout or "{}"


def probe_media_streams(
    ffprobe_exe: str,
    media_path: str,
    run: Callable[[list[str]], str] | None = None,
) -> dict[str, Any]:
    """Probe video/audio stream metadata and container format via ``ffprobe``."""
    argv = [
        str(ffprobe_exe),
        "-v", "error",
        "-show_entries",
        (
            "stream=index,codec_type,codec_name,codec_tag_string,profile,level,pix_fmt,bit_rate,"
            "width,height,sample_aspect_ratio,time_base,r_frame_rate,avg_frame_rate,"
            "start_time,duration,field_order,color_range,color_space,color_transfer,"
            "color_primaries,extradata_size:"
            "stream_disposition=attached_pic:"
            "format=duration,start_time,bit_rate"
        ),
        "-of", "json",
        str(media_path),
    ]
    raw = run(argv) if run is not None else _default_probe_run(argv)
    data = json.loads(raw or "{}")
    streams = data.get("streams") or []
    videos = [
        s for s in streams
        if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    return {
        "streams": streams,
        "video_streams": videos,
        "audio_streams": audios,
        "video": videos[0] if videos else None,
        "audio": audios[0] if audios else None,
        "format": data.get("format") or {},
        "has_video": bool(videos),
        "has_audio": bool(audios),
    }


def _fraction_or_none(value: Any) -> Fraction | None:
    if value in (None, "", "N/A", "0/0"):
        return None
    try:
        frac = Fraction(str(value))
        return frac if frac > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def probe_video_packets(
    ffprobe_exe: str,
    media_path: str,
    run: Callable[[list[str]], str] | None = None,
    *,
    include_extradata: bool = False,
) -> dict[str, Any]:
    """Probe video packets, DTS monotonicity, exact duration, and optional extradata hash."""
    run_fn = run if run is not None else _default_probe_run
    stream_entries = (
        "stream=codec_name,codec_tag_string,profile,level,pix_fmt,width,height,"
        "sample_aspect_ratio,time_base,r_frame_rate,avg_frame_rate,start_time,duration,"
        "color_range,color_space,color_transfer,color_primaries,extradata_size"
    )
    if include_extradata:
        # -show_data hex-formats every packet payload even when the packet
        # field list excludes data. Only the codec configuration hash is used.
        argv = [
            str(ffprobe_exe),
            "-v", "error",
            "-select_streams", "v:0",
            "-show_entries",
            f"{stream_entries},extradata_hash:packet=pts,dts,duration,flags:format=duration",
            "-show_data_hash", "sha256",
            "-of", "json",
            str(media_path),
        ]
        data = json.loads(run_fn(argv) or "{}")
        streams = data.get("streams") or []
        if not streams:
            raise RuntimeError(f"No video stream in {media_path}")
        v = streams[0]
        fmt_dict = data.get("format") or {}
        raw_packets = data.get("packets") or []
        pkt_rows = [
            (
                pkt.get("pts"),
                pkt.get("dts"),
                pkt.get("duration"),
                pkt.get("flags"),
                pkt.get("pts_time"),
            )
            for pkt in raw_packets
        ]
    else:
        hdr_argv = [
            str(ffprobe_exe),
            "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", f"{stream_entries}:format=duration",
            "-of", "json",
            str(media_path),
        ]
        hdr = json.loads(run_fn(hdr_argv) or "{}")
        streams = hdr.get("streams") or []
        if not streams:
            raise RuntimeError(f"No video stream in {media_path}")
        v = streams[0]
        fmt_dict = hdr.get("format") or {}
        raw_pkts_out = run_fn(
            [
                str(ffprobe_exe),
                "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "packet=pts,dts,duration,flags",
                "-of", "csv=p=0",
                str(media_path),
            ]
        )
        pkt_rows = []
        stripped_pkts = (raw_pkts_out or "").lstrip()
        if stripped_pkts.startswith("{"):
            for pkt in (json.loads(stripped_pkts)).get("packets") or []:
                pkt_rows.append(
                    (
                        pkt.get("pts"),
                        pkt.get("dts"),
                        pkt.get("duration"),
                        pkt.get("flags"),
                        pkt.get("pts_time"),
                    )
                )
        else:
            for line in (raw_pkts_out or "").splitlines():
                line = line.strip()
                if not line:
                    continue
                cols = line.split(",")
                pkt_rows.append(
                    (
                        cols[0].strip() if len(cols) > 0 else None,
                        cols[1].strip() if len(cols) > 1 else None,
                        cols[2].strip() if len(cols) > 2 else None,
                        cols[3].strip() if len(cols) > 3 else "",
                        None,
                    )
                )

    tb = Fraction(v.get("time_base") or "1/90000")
    dts_list: list[int] = []
    pts_list: list[int] = []
    pts_times: list[float] = []
    key_pts_times: list[float] = []
    dur_ticks = 0
    have_all_pkt_durs = bool(pkt_rows)

    for pts, dts, p_dur, flags_raw, pts_time in pkt_rows:
        flags = str(flags_raw or "")
        if dts not in (None, "", "N/A"):
            dts_list.append(int(dts))
        if pts not in (None, "", "N/A"):
            pts_val = int(pts)
            pts_list.append(pts_val)
            pt_sec = float(pts_val * tb)
            pts_times.append(pt_sec)
            if "K" in flags:
                key_pts_times.append(pt_sec)
        elif pts_time not in (None, "", "N/A"):
            pt_sec = float(pts_time)
            pts_times.append(pt_sec)
            if "K" in flags:
                key_pts_times.append(pt_sec)
        if p_dur not in (None, "", "N/A") and int(p_dur) > 0:
            dur_ticks += int(p_dur)
        else:
            have_all_pkt_durs = False

    dts_backwards = sum(1 for a, b in zip(dts_list, dts_list[1:]) if b < a)
    dts_equal = sum(1 for a, b in zip(dts_list, dts_list[1:]) if b == a)

    stream_dur = _fraction_or_none(v.get("duration"))
    exact_v_dur: Fraction
    if stream_dur is not None:
        exact_v_dur = stream_dur
    elif have_all_pkt_durs and dur_ticks > 0:
        exact_v_dur = Fraction(dur_ticks) * tb
    elif len(pts_list) >= 2:
        pts_sorted = sorted(pts_list)
        last_step = min(b - a for a, b in zip(pts_sorted, pts_sorted[1:]) if b > a)
        exact_v_dur = Fraction((pts_sorted[-1] - pts_sorted[0]) + max(1, last_step)) * tb
    else:
        raw_dur = fmt_dict.get("duration") or "0"
        exact_v_dur = Fraction(str(raw_dur))

    return {
        "stream": v,
        "format": fmt_dict,
        "codec_name": v.get("codec_name") or "",
        "codec_tag": v.get("codec_tag_string") or "",
        "profile": v.get("profile") or "",
        "level": v.get("level"),
        "pix_fmt": v.get("pix_fmt") or "",
        "width": int(v.get("width") or 0),
        "height": int(v.get("height") or 0),
        "sar": v.get("sample_aspect_ratio") or "1:1",
        "time_base": v.get("time_base") or "",
        "r_frame_rate": v.get("r_frame_rate") or "",
        "avg_frame_rate": v.get("avg_frame_rate") or "",
        "color_range": v.get("color_range") or "unknown",
        "color_space": v.get("color_space") or "unknown",
        "color_transfer": v.get("color_transfer") or "unknown",
        "color_primaries": v.get("color_primaries") or "unknown",
        "extradata_size": int(v.get("extradata_size") or 0),
        "extradata_hash": v.get("extradata_hash") or "",
        "packets": len(pkt_rows),
        "dts_list": dts_list,
        "dts_backwards": dts_backwards,
        "dts_equal": dts_equal,
        "v_dur": float(exact_v_dur),
        "v_dur_frac": exact_v_dur,
        "first_pts": min(pts_times) if pts_times else 0.0,
        "key_pts_times": sorted(key_pts_times),
    }


def _quote_cmd_arg(value: str) -> str:
    val = str(value).replace('"', '\\"')
    if any(ch in val for ch in (' ', '\t', ';', '[', ']', '(', ')', ',', '&', '|')) or not val:
        return f'"{val}"'
    return val


def build_multi_trim_filter_complex(
    ranges: Sequence[tuple[float, float]],
    *,
    has_audio: bool,
    audio_only: bool,
    video_post_filter: str = "",
    preserve_order: bool = False,
) -> tuple[str, list[str]]:
    """Build FFmpeg ``filter_complex`` graph and ``-map`` args for trim intervals.

    Each input stream index ``i`` corresponds to a per-segment seeked input generated by
    ``build_multi_trim_input_args``. Keeping seek+margin per input avoids decoding long clips
    from 0 while ``trim`` / ``atrim`` guarantee frame-exact cuts across B-frames and GOPs.
    """
    norm = (
        normalize_sequence_ranges(ranges) if preserve_order else normalize_trim_ranges(ranges)
    )
    if not norm:
        raise ValueError("build_multi_trim_filter_complex requires at least one valid trim range")
    n = len(norm)
    parts: list[str] = []
    labels: list[str] = []

    if audio_only:
        if not has_audio:
            raise ValueError("Source clip has no audio track for audio-only export")
        for i, (start, end) in enumerate(norm):
            dur = end - start
            parts.append(f"[{i}:a]atrim=duration={dur:.6f},asetpts=PTS-STARTPTS[a{i}]")
            labels.append(f"[a{i}]")
        if n == 1:
            return parts[0], ["-map", "[a0]"]
        graph = ";".join(parts) + f";{''.join(labels)}concat=n={n}:v=0:a=1[aout]"
        return graph, ["-map", "[aout]"]

    include_audio = bool(has_audio)
    for i, (start, end) in enumerate(norm):
        dur = end - start
        parts.append(f"[{i}:v]trim=duration={dur:.6f},setpts=PTS-STARTPTS[v{i}]")
        labels.append(f"[v{i}]")
        if include_audio:
            parts.append(f"[{i}:a]atrim=duration={dur:.6f},asetpts=PTS-STARTPTS[a{i}]")
            labels.append(f"[a{i}]")

    if n == 1:
        v_label = "[v0]"
        if video_post_filter:
            parts.append(f"[v0]{video_post_filter}[vout]")
            v_label = "[vout]"
        maps = ["-map", v_label, "-map", "[a0]"] if include_audio else ["-map", v_label]
        return ";".join(parts), maps

    if include_audio:
        graph = ";".join(parts) + f";{''.join(labels)}concat=n={n}:v=1:a=1[vcat][aout]"
        if video_post_filter:
            graph += f";[vcat]{video_post_filter}[vout]"
            maps = ["-map", "[vout]", "-map", "[aout]"]
        else:
            maps = ["-map", "[vcat]", "-map", "[aout]"]
    else:
        graph = ";".join(parts) + f";{''.join(labels)}concat=n={n}:v=1:a=0[vcat]"
        if video_post_filter:
            graph += f";[vcat]{video_post_filter}[vout]"
            maps = ["-map", "[vout]"]
        else:
            maps = ["-map", "[vcat]"]
    return graph, maps


def build_multi_trim_input_args(
    source_path: str,
    ranges: Sequence[tuple[float, float]],
    *,
    input_fix: str = "-fflags +igndts ",
    margin_sec: float = 0.5,
    preserve_order: bool = False,
) -> list[str]:
    """Build per-segment ``-ss ... -t ... -i source`` argument strings."""
    safe_src = str(source_path).replace("\\", "/")
    out: list[str] = []
    fix = input_fix.strip()
    norm = (
        normalize_sequence_ranges(ranges) if preserve_order else normalize_trim_ranges(ranges)
    )
    for start, end in norm:
        dur = end - start
        chunk = [f"-ss {start:.6f}", f"-t {dur + margin_sec:.6f}"]
        if fix:
            chunk.append(fix)
        chunk.append(f'-i "{safe_src}"')
        out.append(" ".join(chunk))
    return out


def validate_parts_for_stream_copy(
    part_probes: Sequence[dict[str, Any]],
    *,
    require_time_base: str = "1/90000",
) -> tuple[bool, str, str]:
    """Validate that independently encoded/cut MP4 segments are safe for ``concat -c:v copy``.

    Returns ``(ok, reason, recommended_codec_tag)``.
    """
    if len(part_probes) < 2:
        return False, "Need at least 2 segments for hybrid join", ""

    ref = part_probes[0]
    codec = ref.get("codec_name", "")
    if codec not in {"h264", "hevc"}:
        return False, f"Unsupported hybrid video codec: {codec!r}", ""

    extradata_hashes = set()
    color_keys = ("color_range", "color_space", "color_transfer", "color_primaries")
    ref_colors = {
        k: ref.get(k, "unknown")
        for k in color_keys
        if ref.get(k) not in (None, "", "unknown", "reserved")
    }

    for idx, p in enumerate(part_probes):
        if int(p.get("packets", 0)) <= 0:
            return False, f"Segment {idx + 1} has zero video packets", ""
        if int(p.get("dts_backwards", 0)) > 0 or int(p.get("dts_equal", 0)) > 0:
            return False, f"Segment {idx + 1} has non-monotonic DTS", ""
        if float(p.get("v_dur", 0.0)) <= 0.0:
            return False, f"Segment {idx + 1} has invalid duration", ""
        if require_time_base and p.get("time_base") != require_time_base:
            return (
                False,
                f"Segment {idx + 1} time_base={p.get('time_base')} != {require_time_base}",
                "",
            )
        for field in ("codec_name", "pix_fmt", "width", "height"):
            if p.get(field) != ref.get(field):
                return (
                    False,
                    f"Segment {idx + 1} {field}={p.get(field)!r} != {ref.get(field)!r}",
                    "",
                )
        p_prof = _H264_PROFILES.get(str(p.get("profile") or ""), str(p.get("profile") or ""))
        r_prof = _H264_PROFILES.get(str(ref.get("profile") or ""), str(ref.get("profile") or ""))
        if p_prof != r_prof:
            return (
                False,
                f"Segment {idx + 1} profile={p.get('profile')!r} != {ref.get('profile')!r}",
                "",
            )
        if str(p.get("sar") or "1:1") != str(ref.get("sar") or "1:1"):
            return False, f"Segment {idx + 1} SAR mismatch", ""
        if p.get("level") and ref.get("level") and abs(int(p["level"]) - int(ref["level"])) > 2:
            return (
                False,
                f"Segment {idx + 1} level={p['level']} incompatible with {ref['level']}",
                "",
            )
        for k, ref_val in ref_colors.items():
            cur_val = p.get(k, "unknown")
            if cur_val not in (None, "", "unknown", "reserved") and cur_val != ref_val:
                return False, f"Segment {idx + 1} {k}={cur_val!r} != {ref_val!r}", ""
        if p.get("extradata_hash"):
            extradata_hashes.add(p["extradata_hash"])

    tags = {p.get("codec_tag") for p in part_probes if p.get("codec_tag")}
    if len(tags) != 1:
        return False, f"Mixed codec tags across segments: {sorted(tags)}", ""

    tag = next(iter(tags))
    # For HEVC, differing parameter sets require in-band hev1 (hvc1 keeps a single hvcC).
    # For H.264, avc1 preserves FFmpeg concat-demuxer packet continuity when parts also carry
    # repeat-headers / in-band SPS+PPS, whereas avc3 can truncate concat at boundaries.
    if len(extradata_hashes) > 1 and codec == "hevc":
        if tag not in {"hev1", "hvc1"}:
            return False, f"Unexpected HEVC tag {tag!r}", ""
        recommended = "hev1"
    else:
        recommended = tag
    return True, "", recommended


def compute_quantized_audio_ranges(
    ranges: Sequence[tuple[float, float]],
    part_probes: Sequence[dict[str, Any]],
    *,
    source_video_offset: float = 0.0,
    source_duration: float = 0.0,
    audio_offset: float = 0.0,
) -> list[tuple[float, float, float]]:
    """Align per-segment audio ``atrim`` spans to each video part's actual quantized duration.

    Over 20 mixed segments, raw selection endpoints ``[s_i, e_i]`` accumulate up to ~40-65 ms
    of video-vs-audio length drift because video parts snap to discrete frame boundaries.
    Using each video part's exact measured packet duration eliminates cumulative A/V drift.

    Returns ``[(audio_start, audio_end, target_dur), ...]``.
    """
    if len(ranges) != len(part_probes):
        raise ValueError("ranges and part_probes length mismatch")
    out: list[tuple[float, float, float]] = []
    for (req_start, _req_end), probe in zip(ranges, part_probes):
        v_dur = float(probe.get("v_dur") or 0.0)
        if v_dur <= 0:
            raise ValueError("Video part probe has non-positive duration")
        a_start = max(0.0, float(source_video_offset) + float(req_start) + float(audio_offset))
        a_end = a_start + v_dur
        if source_duration > 0 and a_end > source_duration:
            a_end = float(source_duration)
        out.append((a_start, a_end, v_dur))
    return out


def verify_multi_trim_output(
    output_path: Path | str,
    *,
    expected_packets: int,
    expected_v_dur: float,
    expected_requested_dur: float,
    seam_times: Sequence[float],
    has_audio: bool,
    ffmpeg_exe: str,
    ffprobe_exe: str,
    run: Callable[[list[str]], str],
    max_av_diff_sec: float = 0.08,
    verify_seams_if_empty: bool = True,
) -> dict[str, Any]:
    """Verify packet counts, DTS monotonicity, A/V sync, and decode cleanly around seams."""
    out = Path(output_path)
    if not out.is_file() or out.stat().st_size == 0:
        raise RuntimeError("Multi-Trim hybrid output is missing or empty")

    v_probe = probe_video_packets(ffprobe_exe, str(out), run=run)
    pkt_count = int(v_probe["packets"])
    if pkt_count != int(expected_packets):
        raise RuntimeError(
            f"Multi-Trim hybrid packet mismatch: got {pkt_count}, expected {expected_packets}"
        )
    if int(v_probe["dts_backwards"]) > 0 or int(v_probe["dts_equal"]) > 0:
        raise RuntimeError(
            f"Multi-Trim hybrid non-monotonic DTS: "
            f"backwards={v_probe['dts_backwards']}, equal={v_probe['dts_equal']}"
        )

    actual_v_dur = float(v_probe["v_dur"])
    if abs(actual_v_dur - float(expected_v_dur)) > 0.20:
        raise RuntimeError(
            f"Multi-Trim hybrid video duration mismatch: {actual_v_dur:.3f}s vs "
            f"{expected_v_dur:.3f}s"
        )
    max_req_tol = max(0.25, 0.06 * max(1, len(seam_times) + 1))
    if abs(actual_v_dur - float(expected_requested_dur)) > max_req_tol:
        raise RuntimeError(
            f"Multi-Trim hybrid requested duration mismatch: {actual_v_dur:.3f}s vs "
            f"{expected_requested_dur:.3f}s"
        )

    av_diff_sec = 0.0
    a_dur = 0.0
    if has_audio:
        streams = probe_media_streams(ffprobe_exe, str(out), run=run)
        if not streams.get("audio"):
            raise RuntimeError("Multi-Trim hybrid output is missing its audio track")
        a_dur = float((streams["audio"] or {}).get("duration") or 0.0)
        av_diff_sec = a_dur - actual_v_dur
        if abs(av_diff_sec) > max_av_diff_sec:
            raise RuntimeError(
                f"Multi-Trim hybrid A/V duration drift too large: {av_diff_sec * 1000:+.1f}ms"
            )

    # Check decoding around t=0 and every seam boundary in batches.
    deduped: list[float] = []
    if seam_times or verify_seams_if_empty:
        checkpoints = [0.0] + [max(0.0, float(t) - 0.5) for t in seam_times if float(t) > 0.25]
        for cp in checkpoints:
            if not deduped or abs(cp - deduped[-1]) >= 0.75:
                deduped.append(cp)

    for idx in range(0, len(deduped), 8):
        batch = deduped[idx : idx + 8]
        cmd = [str(ffmpeg_exe), "-nostdin", "-xerror", "-v", "error"]
        for cp in batch:
            cmd += ["-ss", f"{cp:.6f}", "-t", "1.000000", "-i", str(out)]
        for s_idx in range(len(batch)):
            cmd += [
                "-map", f"{s_idx}:v:0",
                "-fps_mode", "passthrough",
                "-enc_time_base:v", "demux",
                "-f", "null", "-",
            ]
        text = run(cmd)
        if text and text.strip():
            raise RuntimeError(f"Multi-Trim seam decode errors: {text.strip()[-400:]}")

    return {
        "packets": pkt_count,
        "v_dur": actual_v_dur,
        "a_dur": a_dur,
        "av_diff_ms": av_diff_sec * 1000.0 if has_audio else 0.0,
        "dts_backwards": int(v_probe["dts_backwards"]),
        "dts_equal": int(v_probe["dts_equal"]),
        "seams_checked": len(deduped),
    }


def build_short_segment_codec_args(
    video_meta: dict[str, Any],
    *,
    tag: str,
) -> list[str]:
    """Build FFmpeg encoder arguments matching source H.264/HEVC parameters for hybrid cuts."""
    codec = str(video_meta.get("codec_name") or "").lower()
    pix_fmt = str(video_meta.get("pix_fmt") or "yuv420p")
    if codec == "h264":
        args = [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "16",
            "-bf", "0",
            "-x264-params", "aud=1:repeat-headers=1",
            "-pix_fmt", pix_fmt,
        ]
        profile = str(video_meta.get("profile") or "")
        if profile in _H264_PROFILES:
            args += ["-profile:v", _H264_PROFILES[profile]]
    elif codec == "hevc":
        args = [
            "-c:v", "libx265",
            "-preset", "superfast",
            "-crf", "18",
            "-x265-params", "bframes=0:repeat-headers=1:log-level=error",
            "-pix_fmt", pix_fmt,
        ]
    else:
        raise RuntimeError(f"Unsupported codec for hybrid short cut: {codec!r}")

    for option, key in (
        ("-color_range", "color_range"),
        ("-colorspace", "color_space"),
        ("-color_trc", "color_transfer"),
        ("-color_primaries", "color_primaries"),
    ):
        val = video_meta.get(key)
        if val not in (None, "", "unknown", "reserved"):
            args += [option, str(val)]

    args += ["-video_track_timescale", "90000", "-tag:v", str(tag)]
    return args


def fps_arg_from_text(fps_text: str) -> str:
    """Parse ``-r N`` string when FPS is non-Original, else empty string."""
    if not fps_text or "Original" in fps_text:
        return ""
    match = re.search(r"(\d+)", fps_text)
    return f"-r {match.group(1)} " if match else ""
