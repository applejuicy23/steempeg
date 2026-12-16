"""Built-in edge-accurate stream-copy and local GOP repair for Original exports.

Supports single-Trim and Multi-Trim Original exports without requiring external helper
scripts or falling back to silent full-clip re-encoding:

- Healthy interior intervals between safe IDR/CRA keyframes are stream-copied directly.
- Trim boundaries inside a GOP locally re-encode only the edge frames (``head``/``tail``)
  or short intra-GOP ranges that contain fewer than two safe keyframes.
- When ``repair_damage=True`` (Smart Renderer ON), each Trim range is independently checked
  for packet anomalies and decode errors; only damaged GOPs inside a Trim are decoded and
  re-encoded, while all surrounding healthy GOPs remain stream-copied.
"""
from __future__ import annotations

import hashlib
import inspect
import logging
import os
import re
import subprocess
import sys
from bisect import bisect_right
from collections import deque
from dataclasses import dataclass, field
from fractions import Fraction
from math import ceil
from pathlib import Path
from typing import Any, Callable, Sequence

from steempeg.render.multi_trim import (
    _H264_PROFILES,
    probe_video_packets,
)

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_TS_OFFSET = 10
_EPSILON = Fraction(1, 1000)

# Only remember successful strict decodes, and only for byte-identical input
# to the same decoder. No paths, timestamps or library health labels as keys.
_CLEAN_SPANS: deque[tuple[str, bytes]] = deque(maxlen=128)

_IDR_NAL_TYPES = {"h264": {5}, "hevc": {19, 20}}
_CRA_NAL_TYPES = {"h264": set(), "hevc": {21}}
_BENIGN_DECODE_WARNING = re.compile(
    r"Referenced QT chapter track not found|"
    r"Application provided invalid, non monotonically increasing dts to muxer"
)


class OriginalExportError(RuntimeError):
    """Raised when an Original export cannot safely stream-copy or locally repair."""


@dataclass(frozen=True)
class _PacketInfo:
    pts: Fraction
    dts: Fraction | None
    is_key: bool
    flags: str


@dataclass
class SegmentCutResult:
    """Metadata and output path for one trimmed Original video segment (video-only MP4)."""

    index: int
    part_path: Path
    mode: str  # "stream_copy" | "repaired_partial" | "short_exact"
    copied_frames: int = 0
    edge_frames: int = 0
    repaired_frames: int = 0
    damaged_gops: int = 0
    repaired_intervals: list[tuple[float, float]] = field(default_factory=list)
    part_probe: dict[str, Any] | None = None
    ts_concat_input: str | None = None
    ts_first_pts: Fraction | None = None


def invoke_ffmpeg_run(
    run: Callable[..., str],
    argv: list[str],
    *,
    env: dict[str, str] | None = None,
    on_frame: Callable[[int], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> str:
    """Invoke ``run`` passing optional progress callbacks only when supported."""
    kwargs: dict[str, Any] = {}
    try:
        params = inspect.signature(run).parameters
        accepts_kwargs = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
        if env is not None and (accepts_kwargs or "env" in params):
            kwargs["env"] = env
        if on_frame is not None and (accepts_kwargs or "on_frame" in params):
            kwargs["on_frame"] = on_frame
        if on_progress is not None and (accepts_kwargs or "on_progress" in params):
            kwargs["on_progress"] = on_progress
    except (TypeError, ValueError):
        pass
    return run(argv, **kwargs) if kwargs else run(argv)


def _make_cmd_progress(
    on_progress: Callable[[float], None] | None,
    lo: float,
    hi: float,
    *,
    expected_frames: int = 0,
    expected_dur_sec: float = 0.0,
) -> Callable[[int, int], None] | None:
    """Adapt ``(frame, out_time_us)`` FFmpeg callbacks into ``[lo, hi]`` progress."""
    if on_progress is None:
        return None

    def _cb(frame: int, out_time_us: int) -> None:
        if expected_frames > 0 and frame > 0:
            frac = min(1.0, max(0.0, frame / expected_frames))
        elif expected_dur_sec > 0 and out_time_us > 0:
            frac = min(1.0, max(0.0, (out_time_us / 1_000_000.0) / expected_dur_sec))
        else:
            return
        on_progress(lo + (hi - lo) * frac)

    return _cb


def _sec_str(value: Fraction | float) -> str:
    return f"{float(value):.6f}"


def _seek_in_args(origin: Fraction, target: Fraction) -> list[str]:
    """Build input ``-ss`` args safe for both 0-based and shifted-origin MP4 files."""
    if origin == 0:
        return ["-seek_timestamp", "1", "-ss", _sec_str(target)]
    return ["-ss", _sec_str(max(Fraction(0), target - origin))]


def _to_split_args(origin: Fraction, end: Fraction | None) -> tuple[list[str], list[str]]:
    """Place ``-to`` before ``-i`` for 0-based inputs, or after ``-i`` for ``origin > 0``."""
    if end is None:
        return [], []
    arg = ["-to", _sec_str(end)]
    return (arg, []) if origin == 0 else ([], arg)


def _filter_decode_warnings(text: str) -> str:
    lines = [
        line.strip()
        for line in (text or "").splitlines()
        if line.strip() and not _BENIGN_DECODE_WARNING.search(line)
    ]
    return "\n".join(lines)


def _run_bytes(argv: Sequence[str], *, timeout: int = 60) -> tuple[int, bytes, str]:
    res = subprocess.run(
        list(argv),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        creationflags=_NO_WINDOW,
    )
    return res.returncode, res.stdout or b"", (res.stderr or b"").decode("utf-8", "replace")


def _probe_first_nal_type(
    ffmpeg: str,
    source: Path,
    codec: str,
    at: Fraction,
    *,
    origin: Fraction = Fraction(0),
    check_cancelled,
) -> int | None:
    """Return the first picture NAL unit type for the keyframe at ``at`` seconds."""
    check_cancelled()
    bsf = "h264_mp4toannexb" if codec == "h264" else "hevc_mp4toannexb"
    rc, data, _ = _run_bytes(
        [
            ffmpeg, "-nostdin", "-v", "error",
            *_seek_in_args(origin, at + _EPSILON),
            "-i", str(source),
            "-map", "0:v:0",
            "-c", "copy",
            "-copypriorss", "1",
            "-bsf:v", bsf,
            "-frames:v", "1",
            "-f", codec, "-",
        ],
        timeout=60,
    )
    check_cancelled()
    if rc != 0 and not data:
        return None
    pos = 0
    while (pos := data.find(b"\x00\x00\x01", pos) + 3) >= 3 and pos < len(data):
        header = data[pos]
        nal = (header & 0x1F) if codec == "h264" else ((header >> 1) & 0x3F)
        if (nal in (1, 5)) if codec == "h264" else (nal < 32):
            return nal
    return None


def _resolve_hardware_encoder(codec: str, preferred_encoder: str) -> str | None:
    """Map selected UI GPU encoder to a matching H.264/HEVC hardware encoder."""
    enc = (preferred_encoder or "").strip().lower()
    if not enc or enc in {"libx264", "libx265", "libaom-av1", "libsvtav1"}:
        return None
    if "_nvenc" in enc:
        return "h264_nvenc" if codec == "h264" else ("hevc_nvenc" if codec == "hevc" else None)
    if "_amf" in enc:
        return "h264_amf" if codec == "h264" else ("hevc_amf" if codec == "hevc" else None)
    if "_qsv" in enc:
        return "h264_qsv" if codec == "h264" else ("hevc_qsv" if codec == "hevc" else None)
    return None


def _build_codec_ts_args(
    video_meta: dict[str, Any], *, preferred_encoder: str = "", use_hw: bool = True
) -> list[str]:
    """Build encoder args for edge/repair MPEG-TS segments matching source video."""
    codec = str(video_meta.get("codec_name") or "").lower()
    raw_pix_fmt = str(video_meta.get("pix_fmt") or "yuv420p")
    hw_enc = _resolve_hardware_encoder(codec, preferred_encoder) if use_hw else None
    force_pc_range = False

    if hw_enc is not None:
        pix_fmt = "yuv420p" if raw_pix_fmt == "yuvj420p" else raw_pix_fmt
        force_pc_range = raw_pix_fmt == "yuvj420p"
        if hw_enc in {"h264_nvenc", "hevc_nvenc"}:
            args = [
                "-c:v", hw_enc,
                "-preset", "p1",
                "-rc", "vbr",
                "-cq", "16" if codec == "h264" else "18",
                "-b:v", "0",
                "-bf", "0",
                "-aud", "1",
                "-pix_fmt", pix_fmt,
            ]
        elif hw_enc in {"h264_amf", "hevc_amf"}:
            args = [
                "-c:v", hw_enc,
                "-quality", "speed",
                "-rc", "cqp",
                "-qp_i", "18",
                "-qp_p", "18",
                "-bf", "0",
                "-pix_fmt", pix_fmt,
            ]
        else:  # QSV
            args = [
                "-c:v", hw_enc,
                "-preset", "veryfast",
                "-global_quality", "18",
                "-bf", "0",
                "-pix_fmt", pix_fmt,
            ]
        if codec == "h264":
            profile = str(video_meta.get("profile") or "")
            if profile in _H264_PROFILES:
                args += ["-profile:v", _H264_PROFILES[profile]]
    elif codec == "h264":
        args = [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "16",
            "-bf", "0",
            "-x264-params", "aud=1:repeat-headers=1",
            "-pix_fmt", raw_pix_fmt,
        ]
        profile = str(video_meta.get("profile") or "")
        if profile in _H264_PROFILES:
            args += ["-profile:v", _H264_PROFILES[profile]]
    elif codec == "hevc":
        args = [
            "-c:v", "libx265",
            "-preset", "ultrafast",
            "-crf", "18",
            "-x265-params", "bframes=0:repeat-headers=1:log-level=error",
            "-pix_fmt", raw_pix_fmt,
        ]
    else:
        raise OriginalExportError(
            f"Original export does not support video codec '{codec}'. "
            "Select a re-encoding preset (such as 1440p, 1080p, or 720p) instead."
        )

    has_range = False
    for option, key in (
        ("-color_range", "color_range"),
        ("-colorspace", "color_space"),
        ("-color_trc", "color_transfer"),
        ("-color_primaries", "color_primaries"),
    ):
        val = video_meta.get(key)
        if val not in (None, "", "unknown", "reserved"):
            args += [option, str(val)]
            if key == "color_range":
                has_range = True
    if force_pc_range and not has_range:
        args += ["-color_range", "pc"]
    return args


def _run_encode_with_hw_fallback(
    build_cmd: Callable[[list[str]], list[str]],
    video_meta: dict[str, Any],
    preferred_encoder: str,
    run: Callable[..., str],
    check_cancelled,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> None:
    """Run local edge/repair encode on GPU first (if enabled), falling back to CPU."""
    codec = str(video_meta.get("codec_name") or "").lower()
    hw_enc = _resolve_hardware_encoder(codec, preferred_encoder)
    if hw_enc is not None:
        try:
            hw_args = _build_codec_ts_args(
                video_meta, preferred_encoder=preferred_encoder, use_hw=True
            )
            invoke_ffmpeg_run(run, build_cmd(hw_args), on_progress=on_progress)
            return
        except Exception as exc:
            check_cancelled()
            logging.debug("GPU local encode (%s) fell back to CPU: %s", hw_enc, exc)
    cpu_args = _build_codec_ts_args(video_meta, preferred_encoder="", use_hw=False)
    invoke_ffmpeg_run(run, build_cmd(cpu_args), on_progress=on_progress)


def _ts_output_args(out_path: Path, delay: Fraction | None) -> list[str]:
    args: list[str] = []
    if delay is not None:
        args += ["-fps_mode", "passthrough", "-enc_time_base:v", "demux"]
        if delay:
            args += ["-bsf:v", f"setts=dts=DTS-{float(delay)!r}/TB"]
    return [
        *args,
        "-output_ts_offset", str(_TS_OFFSET),
        "-mpegts_copyts", "1",
        "-muxdelay", "0",
        "-muxpreload", "0",
        "-f", "mpegts",
        str(out_path),
    ]


def _between_bsf(low: Fraction, high: Fraction | None, tb: Fraction) -> str:
    low_tick = ceil(low / tb)
    if high is None:
        return f"noise=drop=lt(pts\\,{low_tick})"
    high_tick = ceil(high / tb)
    return f"noise=drop=lt(pts\\,{low_tick})+gte(pts\\,{high_tick})"


def _probe_range_packets(
    ffprobe: str,
    staged: Path,
    video_index: int,
    tb: Fraction,
    origin: Fraction,
    s: Fraction,
    e: Fraction,
    run: Callable[[list[str]], str],
    check_cancelled,
) -> tuple[list[_PacketInfo], Fraction]:
    """Read packets in decode order covering ``[s, e)`` plus a preceding keyframe."""
    import json

    seek, preroll = s, Fraction(1)
    while True:
        check_cancelled()
        raw = run(
            [
                ffprobe, "-v", "error",
                "-select_streams", str(video_index),
                "-read_intervals", f"{_sec_str(seek)}%{_sec_str(e + 3)}",
                "-show_entries", "packet=pts,dts,flags",
                "-of", "csv=p=0",
                str(staged),
            ]
        )
        packets: list[_PacketInfo] = []
        stripped = (raw or "").lstrip()
        if stripped.startswith("{"):
            listed = (json.loads(stripped)).get("packets") or []
            for pkt in listed:
                if pkt.get("pts") in (None, "N/A"):
                    raise OriginalExportError(
                        "Source video contains packets without PTS timestamps."
                    )
                pts = Fraction(int(pkt["pts"])) * tb
                dts = (
                    Fraction(int(pkt["dts"])) * tb
                    if pkt.get("dts") not in (None, "N/A")
                    else None
                )
                flags = str(pkt.get("flags") or "")
                packets.append(_PacketInfo(pts=pts, dts=dts, is_key="K" in flags, flags=flags))
        else:
            for line in (raw or "").splitlines():
                line = line.strip()
                if not line:
                    continue
                cols = line.split(",")
                pts_raw = cols[0].strip() if len(cols) > 0 else ""
                if not pts_raw or pts_raw == "N/A":
                    raise OriginalExportError(
                        "Source video contains packets without PTS timestamps."
                    )
                dts_raw = cols[1].strip() if len(cols) > 1 else ""
                flags = cols[2].strip() if len(cols) > 2 else ""
                pts = Fraction(int(pts_raw)) * tb
                dts = Fraction(int(dts_raw)) * tb if dts_raw and dts_raw != "N/A" else None
                packets.append(_PacketInfo(pts=pts, dts=dts, is_key="K" in flags, flags=flags))
        if not packets or seek <= origin or any(p.is_key and p.pts <= s for p in packets):
            return packets, seek
        seek = max(origin, s - preroll)
        preroll *= 2


def _span_digest(path: Path, check_cancelled) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            check_cancelled()
            digest.update(chunk)
    return digest.digest()


def _check_decode_span(
    ffmpeg: str,
    staged: Path,
    video_index: int,
    lo: Fraction,
    hi: Fraction,
    tb: Fraction,
    run: Callable[[list[str]], str],
    check_cancelled,
    *,
    origin: Fraction = Fraction(0),
    probe_dir: Path | None = None,
    keep_probe_ts: Path | None = None,
    on_progress: Callable[[int, int], None] | None = None,
) -> bool:
    """Return True if ``[lo, hi)`` decodes cleanly with strict ``err_detect``."""
    check_cancelled()
    to_in, to_out = _to_split_args(origin, hi + 1)
    if probe_dir is not None:
        probe_ts = probe_dir / "probe_span.ts"
        try:
            run(
                [
                    ffmpeg, "-nostdin", "-v", "error", "-y",
                    "-copyts",
                    *_seek_in_args(origin, lo),
                    *to_in,
                    "-i", str(staged),
                    *to_out,
                    "-map", f"0:{video_index}",
                    "-c", "copy", "-copypriorss", "1",
                    "-bsf:v", _between_bsf(lo, hi, tb),
                    *_ts_output_args(probe_ts, None),
                ]
            )
            check_cancelled()
            cache_key = (ffmpeg, _span_digest(probe_ts, check_cancelled))
            if cache_key in _CLEAN_SPANS:
                if keep_probe_ts is not None:
                    os.replace(probe_ts, keep_probe_ts)
                return True
            # Inspect the full bitstream, but don't deblock the discarded
            # pictures. Encodes and final seam verification use normal decoding.
            out = invoke_ffmpeg_run(
                run,
                [
                    ffmpeg, "-nostdin", "-v", "error",
                    "-err_detect", "+crccheck+bitstream+buffer+explode",
                    "-skip_loop_filter", "all",
                    "-i", str(probe_ts),
                    "-map", "0:v:0",
                    "-fps_mode", "passthrough",
                    "-enc_time_base:v", "demux",
                    "-f", "null", "-",
                ],
                on_progress=on_progress,
            )
            check_cancelled()
            clean = not _filter_decode_warnings(out or "")
            if clean:
                _CLEAN_SPANS.append(cache_key)
                if keep_probe_ts is not None:
                    os.replace(probe_ts, keep_probe_ts)
            return clean
        except RuntimeError as exc:
            check_cancelled()
            return not _filter_decode_warnings(str(exc))
        finally:
            try:
                if probe_ts.exists():
                    probe_ts.unlink()
            except OSError:
                pass

    lo_tick = ceil(lo / tb)
    hi_tick = ceil(hi / tb)
    cmd = [
        ffmpeg, "-nostdin", "-v", "error",
        "-err_detect", "+crccheck+bitstream+buffer+explode",
        "-copyts",
        *_seek_in_args(origin, lo),
        *to_in,
        "-i", str(staged),
        *to_out,
        "-map", f"0:{video_index}",
        "-vf", f"select=gte(pts\\,{lo_tick})*lt(pts\\,{hi_tick})",
        "-fps_mode", "passthrough",
        "-enc_time_base:v", "demux",
        "-f", "null", "-",
    ]
    try:
        out = run(cmd)
    except RuntimeError as exc:
        check_cancelled()
        err = _filter_decode_warnings(str(exc))
        return not err
    check_cancelled()
    err = _filter_decode_warnings(out or "")
    return not err


def _gop_has_packet_anomaly(gop_packets: Sequence[_PacketInfo]) -> bool:
    prev_dts: Fraction | None = None
    for p in gop_packets:
        if "C" in p.flags or "c" in p.flags:
            return True
        if p.dts is not None:
            if prev_dts is not None and p.dts <= prev_dts:
                return True
            prev_dts = p.dts
    if len(gop_packets) >= 2:
        pts_sorted = sorted(p.pts for p in gop_packets)
        if any((b - a) > Fraction(1, 1) for a, b in zip(pts_sorted, pts_sorted[1:])):
            return True
    return False


def _localize_damaged_gops(
    *,
    ffmpeg: str,
    staged: Path,
    video_index: int,
    tb: Fraction,
    origin: Fraction = Fraction(0),
    gop_bounds: list[tuple[Fraction, Fraction]],
    packets: Sequence[_PacketInfo],
    probe_dir: Path,
    run: Callable[[list[str]], str],
    check_cancelled,
    whole_decode_failed: bool = False,
) -> set[int]:
    """Identify exact damaged GOP indices without re-encoding healthy GOPs."""
    damaged: set[int] = set()
    starts = [lo for lo, _ in gop_bounds]
    groups: list[list[_PacketInfo]] = [[] for _ in starts]
    for packet in packets:
        idx = bisect_right(starts, packet.pts) - 1
        if idx >= 0 and packet.pts < gop_bounds[idx][1]:
            groups[idx].append(packet)
    for idx, gop_pkts in enumerate(groups):
        if not gop_pkts or _gop_has_packet_anomaly(gop_pkts):
            damaged.add(idx)

    # First test whole unflagged span; when healthy and no packet anomalies, zero GOPs need repair.
    unknown_indices = [i for i in range(len(gop_bounds)) if i not in damaged]
    if not unknown_indices:
        return damaged

    def _probe_subset(indices: list[int]) -> None:
        if not indices:
            return
        # Contiguous slice shortcut: decode [first.lo, last.hi) in one shot.
        lo = gop_bounds[indices[0]][0]
        hi = gop_bounds[indices[-1]][1]
        # The caller already tried this exact span before bisecting.
        known_bad = whole_decode_failed and len(indices) == len(gop_bounds)
        if not known_bad and _check_decode_span(
            ffmpeg,
            staged,
            video_index,
            lo,
            hi,
            tb,
            run,
            check_cancelled,
            origin=origin,
            probe_dir=probe_dir,
        ):
            return
        if len(indices) == 1:
            damaged.add(indices[0])
            return
        mid = len(indices) // 2
        _probe_subset(indices[:mid])
        _probe_subset(indices[mid:])

    # Group contiguous unknown GOPs so already-flagged damaged GOPs don't taint neighbors.
    run_group: list[int] = []
    for idx in unknown_indices:
        if not run_group or idx == run_group[-1] + 1:
            run_group.append(idx)
        else:
            _probe_subset(run_group)
            run_group = [idx]
    if run_group:
        _probe_subset(run_group)
    return damaged


def _encode_short_segment(
    *,
    ffmpeg: str,
    staged: Path,
    video_meta: dict[str, Any],
    start_pts: Fraction,
    end_pts: Fraction,
    out_path: Path,
    tag: str,
    repair_damage: bool,
    deep_verify: bool = False,
    preferred_encoder: str = "",
    origin: Fraction = Fraction(0),
    seek_pts: Fraction | None = None,
    held_pts: Fraction | None = None,
    expected_frames: int = 0,
    on_progress: Callable[[float], None] | None = None,
    run: Callable[..., str],
    check_cancelled,
) -> bool:
    """Encode an intra-GOP short range (``< 2`` keyframes) to video-only 90k MP4."""
    check_cancelled()
    tb = Fraction(str(video_meta.get("time_base") or "1/90000"))
    v_idx = int(video_meta.get("index") or 0)
    had_damage = False
    if repair_damage and deep_verify:
        had_damage = not _check_decode_span(
            ffmpeg, staged, v_idx, start_pts, end_pts, tb, run, check_cancelled, origin=origin
        )
    err_flags = ["-err_detect", "ignore_err"] if repair_damage else []
    seek = seek_pts if seek_pts is not None else max(origin, start_pts - 5)
    to_in, to_out = _to_split_args(origin, end_pts + 1)
    first = start_pts if held_pts is None else held_pts
    vf = f"trim=start={float(first):.6f}:end={float(end_pts):.6f},"
    if held_pts is not None:
        vf += f"setpts=max(PTS\\,{ceil(start_pts / tb)}),"
    vf += "setpts=PTS-STARTPTS"
    timing_args = []
    if expected_frames == 1 and end_pts - start_pts > Fraction(1, 10):
        # A selection wholly inside a still has no following PTS from which
        # the MP4 muxer could infer the frame's intended display duration.
        timing_args = ["-bsf:v", f"setts=duration={_sec_str(end_pts - start_pts)}/TB"]
    elif held_pts is not None:
        timing_args = ["-fps_mode", "passthrough", "-enc_time_base:v", "demux"]

    def _build(c_args: list[str]) -> list[str]:
        return [
            ffmpeg, "-nostdin", "-v", "error", "-y",
            *err_flags,
            "-copyts",
            *_seek_in_args(origin, seek),
            *to_in,
            "-i", str(staged),
            *to_out,
            "-map", f"0:{v_idx}",
            "-vf", vf,
            *timing_args,
            *c_args,
            "-video_track_timescale", "90000",
            "-tag:v", tag,
            "-an",
            str(out_path),
        ]

    cmd_cb = _make_cmd_progress(
        on_progress,
        0.10,
        0.92,
        expected_frames=expected_frames,
        expected_dur_sec=float(end_pts - start_pts),
    )
    _run_encode_with_hw_fallback(
        _build,
        video_meta,
        preferred_encoder,
        run,
        check_cancelled,
        on_progress=cmd_cb,
    )
    check_cancelled()
    if not out_path.is_file() or out_path.stat().st_size == 0:
        raise OriginalExportError("Local short-segment encode produced an empty file.")
    return had_damage


def _ts_concat_input(parts: list[Path], combined: Path, check_cancelled) -> str:
    """Read TS parts on their shared clock without another full disk copy."""
    if len(parts) == 1:
        return str(parts[0])
    paths = [str(p) for p in parts]
    url = "concat:" + "|".join(paths)
    if len(url) < 24000 and all("|" not in p for p in paths):
        return url
    # Literal separators and very long command lines cannot use concat:.
    with combined.open("wb") as dest:
        for part in parts:
            with part.open("rb") as src:
                while chunk := src.read(4 * 1024 * 1024):
                    check_cancelled()
                    dest.write(chunk)
    return str(combined)


def _parse_ts_timing_rows(raw: str) -> list[tuple[Fraction, Fraction]]:
    import json

    stripped = (raw or "").lstrip()
    if stripped.startswith("{"):
        packets = (json.loads(stripped)).get("packets") or []
        return [
            (
                Fraction(pkt["pts_time"]) - _TS_OFFSET,
                Fraction(pkt["dts_time"]) - _TS_OFFSET,
            )
            for pkt in packets
            if pkt.get("pts_time") not in (None, "N/A")
            and pkt.get("dts_time") not in (None, "N/A")
        ]
    rows: list[tuple[Fraction, Fraction]] = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        cols = line.split(",")
        if len(cols) < 2:
            continue
        pts_s, dts_s = cols[0].strip(), cols[1].strip()
        if pts_s in ("", "N/A") or dts_s in ("", "N/A"):
            continue
        rows.append((Fraction(pts_s) - _TS_OFFSET, Fraction(dts_s) - _TS_OFFSET))
    return rows


def _probe_ts_timing(
    ffprobe: str,
    ts_path: Path,
    run: Callable[[list[str]], str],
    *,
    approx_end_sec: float | None = None,
) -> tuple[Fraction, Fraction, Fraction]:
    """Return ``(first_pts_minus_dts, first_dts, last_dts)`` in source seconds for a TS part."""
    base_cmd = [
        ffprobe, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "packet=pts_time,dts_time",
        "-of", "csv=p=0",
    ]
    first_raw = run([*base_cmd[:-2], "-read_intervals", "%+#1", *base_cmd[-2:], str(ts_path)])
    first_rows = _parse_ts_timing_rows(first_raw)
    if not first_rows:
        raise OriginalExportError(f"Copied TS chunk '{ts_path.name}' contains no video packets.")
    first_pts, first_dts = first_rows[0]
    if len(first_rows) > 1:
        return first_pts - first_dts, first_dts, first_rows[-1][1]

    last_rows: list[tuple[Fraction, Fraction]] = []
    if approx_end_sec is not None and approx_end_sec > 8.0:
        tail_seek = max(0.0, float(approx_end_sec) + _TS_OFFSET - 5.0)
        tail_raw = run(
            [*base_cmd[:-2], "-read_intervals", f"{tail_seek:.3f}%", *base_cmd[-2:], str(ts_path)]
        )
        last_rows = _parse_ts_timing_rows(tail_raw)
    if not last_rows:
        all_raw = run([*base_cmd, str(ts_path)])
        last_rows = _parse_ts_timing_rows(all_raw)
    if not last_rows:
        raise OriginalExportError(f"Copied TS chunk '{ts_path.name}' contains no video packets.")
    last_dts = last_rows[-1][1]
    return first_pts - first_dts, first_dts, last_dts


def _verify_segment_mp4(
    _ffmpeg: str,
    ffprobe: str,
    part_path: Path,
    run: Callable[[list[str]], str],
    check_cancelled,
) -> dict[str, Any]:
    """Verify packet count and strict DTS monotonicity of one segment MP4."""
    check_cancelled()
    probe = probe_video_packets(ffprobe, str(part_path), include_extradata=True, run=run)
    if int(probe["packets"]) <= 0:
        raise OriginalExportError(f"Cut segment '{part_path.name}' produced zero video frames.")
    if int(probe["dts_backwards"]) > 0 or int(probe["dts_equal"]) > 0:
        raise OriginalExportError(
            f"Non-monotonic DTS after cut in '{part_path.name}' "
            f"(backwards={probe['dts_backwards']}, equal={probe['dts_equal']})."
        )
    return probe


def cut_original_segment(
    *,
    staged: Path,
    video_meta: dict[str, Any],
    staged_dur: float,
    start_pts: Fraction,
    end_pts: Fraction,
    work: Path,
    index: int,
    ffmpeg: str,
    ffprobe: str,
    tag: str,
    repair_damage: bool,
    deep_verify: bool = False,
    skip_mp4_mux: bool = False,
    preferred_encoder: str = "",
    on_progress: Callable[[float], None] | None = None,
    run: Callable[..., str],
    check_cancelled,
) -> SegmentCutResult:
    """Cut one ``[start_pts, end_pts)`` range with stream copy and optional local GOP repair."""
    check_cancelled()
    codec = str(video_meta.get("codec_name") or "").lower()
    if codec not in _IDR_NAL_TYPES:
        raise OriginalExportError(
            f"Original stream-copy export only supports H.264 and HEVC (got '{codec}'). "
            "Select a re-encoding preset (such as 1440p, 1080p, or 720p) to re-encode."
        )

    v_idx = int(video_meta.get("index") or 0)
    tb = Fraction(str(video_meta.get("time_base") or "1/90000"))
    origin = Fraction(str(video_meta.get("start_time") or "0"))
    v_dur = Fraction(str(video_meta.get("duration") or staged_dur or "0"))
    limit = origin + v_dur
    if (
        start_pts < max(Fraction(0), origin)
        or end_pts <= start_pts
        or end_pts > limit + Fraction(1, 10)
    ):
        raise OriginalExportError(
            f"Trim range [{float(start_pts):.3f}s, {float(end_pts):.3f}s] is outside "
            f"source bounds [{float(origin):.3f}s, {float(limit):.3f}s]."
        )

    seg_dir = work / f"seg_{index:03d}"
    seg_dir.mkdir(parents=True, exist_ok=True)
    part_out = work / f"part_{index:03d}.mp4"

    packets, head_seek = _probe_range_packets(
        ffprobe, staged, v_idx, tb, origin, start_pts, end_pts, run, check_cancelled
    )
    frames = sorted(p.pts for p in packets if start_pts <= p.pts < end_pts)
    # Steam sometimes holds the splash frame for seconds. A cut inside
    # that interval must retain its remaining display time. Otherwise the
    # video starts at the next key and every subsequent seam moves earlier.
    held_pts = None
    if not frames or frames[0] - start_pts > Fraction(1, 10):
        held_pts = max((p.pts for p in packets if p.pts < start_pts), default=None)
        if held_pts is not None:
            frames.insert(0, start_pts)
    if not frames:
        raise OriginalExportError(
            f"No video frames found in trim range [{float(start_pts):.3f}s, {float(end_pts):.3f}s]."
        )

    if on_progress is not None:
        on_progress(0.04)

    key_indices = [i for i, p in enumerate(packets) if p.is_key and start_pts <= p.pts <= end_pts]
    nals: dict[int, int | None] = {}
    safe_nals = _IDR_NAL_TYPES[codec] | _CRA_NAL_TYPES[codec]

    def _nal(i: int) -> int | None:
        if i not in nals:
            nals[i] = _probe_first_nal_type(
                ffmpeg,
                staged,
                codec,
                packets[i].pts,
                origin=origin,
                check_cancelled=check_cancelled,
            )
        return nals[i]

    def _is_safe(i: int) -> bool:
        # A key with a multi-second reorder delay cannot follow a newly
        # encoded head with monotonic DTS. Include it in the local edge.
        if held_pts is not None and packets[i].dts is not None and packets[i].dts < start_pts:
            return False
        return _nal(i) in safe_nals

    reaches_eof = end_pts >= limit - Fraction(1, 20)
    first_i = next((i for i in key_indices if _is_safe(i)), None)
    last_i: int | None = None
    if first_i is not None:
        for i in reversed(key_indices):
            if i == first_i:
                last_i = first_i
                break
            if _is_safe(i):
                last_i = i
                break

    short_seek = max(
        origin,
        max((p.pts for p in packets if p.is_key and p.pts <= start_pts), default=origin)
        - _EPSILON,
    )
    use_to_eof = (
        first_i is not None
        and last_i == first_i
        and reaches_eof
        and packets[first_i].pts < end_pts
    )

    def _finish_short_cut() -> SegmentCutResult:
        had_dmg = _encode_short_segment(
            ffmpeg=ffmpeg,
            staged=staged,
            video_meta=video_meta,
            start_pts=start_pts,
            end_pts=end_pts,
            out_path=part_out,
            tag=tag,
            repair_damage=repair_damage,
            deep_verify=deep_verify,
            preferred_encoder=preferred_encoder,
            origin=origin,
            seek_pts=short_seek,
            held_pts=held_pts,
            expected_frames=len(frames),
            on_progress=on_progress,
            run=run,
            check_cancelled=check_cancelled,
        )
        vp = _verify_segment_mp4(ffmpeg, ffprobe, part_out, run, check_cancelled)
        if on_progress is not None:
            on_progress(1.0)
        n_pkts = int(vp["packets"])
        return SegmentCutResult(
            index=index,
            part_path=part_out,
            mode="repaired_partial" if had_dmg else "short_exact",
            copied_frames=0,
            edge_frames=0 if had_dmg else n_pkts,
            repaired_frames=n_pkts if had_dmg else 0,
            damaged_gops=1 if had_dmg else 0,
            repaired_intervals=[(float(start_pts - origin), float(end_pts - origin))]
            if had_dmg
            else [],
            part_probe=vp,
        )

    # Case C: short intra-GOP range (< 2 safe keyframes, or 1 keyframe not reaching EOF).
    if first_i is None or (first_i == last_i and not use_to_eof):
        return _finish_short_cut()

    first_pts_k1 = packets[first_i].pts
    first_is_cra = _nal(first_i) in _CRA_NAL_TYPES[codec]

    if use_to_eof:
        # Copy from k1 to EOF with no tail.
        k2_bound: Fraction | None = None
        raw_body = packets[first_i:]
        body_pkts = [p for p in raw_body if p.pts >= first_pts_k1] if first_is_cra else raw_body
        tail_frames = 0
    else:
        # Case A: >= 2 safe IDR/CRA keyframes inside [start_pts, end_pts].
        assert last_i is not None
        if first_pts_k1 >= end_pts:
            # All safe keys sit past frame range end; treat as intra-GOP short cut.
            return _finish_short_cut()

        k2_key_pts = packets[last_i].pts
        if _nal(last_i) in _CRA_NAL_TYPES[codec]:
            leading = [p.pts for p in packets[last_i:] if p.pts < k2_key_pts]
            k2_bound = min(leading) if leading else k2_key_pts
        else:
            k2_bound = k2_key_pts

        raw_body = packets[first_i:last_i]
        body_pkts = [p for p in raw_body if p.pts >= first_pts_k1] if first_is_cra else raw_body
        if (
            not body_pkts
            or not first_pts_k1 < k2_bound
            or any(not (first_pts_k1 <= p.pts < k2_bound) for p in body_pkts)
            or sum(1 for p in packets if first_pts_k1 <= p.pts < k2_bound) != len(body_pkts)
        ):
            raise OriginalExportError(
                f"Cannot isolate closed GOP boundaries for segment #{index + 1} "
                f"[{float(start_pts):.3f}s, {float(end_pts):.3f}s] (open GOP)."
            )
        tail_frames = sum(1 for pts in frames if pts >= k2_bound)

    head_frames = sum(1 for pts in frames if pts < first_pts_k1)

    damaged_gops: set[int] = set()
    reusable_body_ts = seg_dir / "body_000.ts"
    whole_hi = (max(p.pts for p in body_pkts) + Fraction(1, 2)) if use_to_eof else k2_bound
    packet_anomaly = False
    needs_gop_localization = False
    if repair_damage and body_pkts and whole_hi is not None:
        packet_anomaly = _gop_has_packet_anomaly(body_pkts)
        if packet_anomaly:
            needs_gop_localization = True
        elif deep_verify and not _check_decode_span(
            ffmpeg,
            staged,
            v_idx,
            first_pts_k1,
            whole_hi,
            tb,
            run,
            check_cancelled,
            origin=origin,
            probe_dir=seg_dir,
            keep_probe_ts=reusable_body_ts,
            on_progress=_make_cmd_progress(
                on_progress, 0.05, 0.25, expected_frames=len(body_pkts)
            ),
        ):
            needs_gop_localization = True

    if not needs_gop_localization:
        spans: list[tuple[str, Fraction, Fraction | None]] = [
            ("copy", first_pts_k1, None if use_to_eof else k2_bound)
        ]
    else:
        assert last_i is not None
        gop_keys = [
            i
            for i in key_indices
            if (i >= first_i if use_to_eof else first_i <= i <= last_i) and _is_safe(i)
        ]
        split_points: list[Fraction] = [first_pts_k1]
        iter_keys = gop_keys[1:] if use_to_eof else gop_keys[1:-1]
        for ki in iter_keys:
            kpts = packets[ki].pts
            if _nal(ki) in _CRA_NAL_TYPES[codec]:
                lead = [p.pts for p in packets[ki:] if p.pts < kpts]
                sp = min(lead) if lead else kpts
            else:
                sp = kpts
            if sp > split_points[-1] and (use_to_eof or sp < k2_bound):
                split_points.append(sp)
        split_points.append(whole_hi)

        gop_bounds: list[tuple[Fraction, Fraction]] = list(zip(split_points, split_points[1:]))
        damaged_gops = _localize_damaged_gops(
            ffmpeg=ffmpeg,
            staged=staged,
            video_index=v_idx,
            tb=tb,
            origin=origin,
            gop_bounds=gop_bounds,
            packets=body_pkts,
            probe_dir=seg_dir,
            run=run,
            check_cancelled=check_cancelled,
            whole_decode_failed=not packet_anomaly,
        )

        # Group contiguous healthy GOPs into stream-copy spans and damaged GOPs into repair spans.
        spans = []
        cur_kind: str | None = None
        cur_lo = first_pts_k1
        cur_hi: Fraction | None = first_pts_k1
        for gi, (glo, ghi) in enumerate(gop_bounds):
            kind = "repair" if gi in damaged_gops else "copy"
            is_last_eof = use_to_eof and gi == len(gop_bounds) - 1
            actual_hi = None if (is_last_eof and kind == "copy") else ghi
            if cur_kind is None:
                cur_kind, cur_lo, cur_hi = kind, glo, actual_hi
            elif kind == cur_kind:
                cur_hi = actual_hi
            else:
                spans.append((cur_kind, cur_lo, cur_hi))
                cur_kind, cur_lo, cur_hi = kind, glo, actual_hi
        if cur_kind is not None:
            spans.append((cur_kind, cur_lo, cur_hi))

    has_repair = any(kind == "repair" for kind, _, _ in spans)
    copy_lo = 0.25 if (deep_verify or needs_gop_localization) else 0.05
    if skip_mp4_mux and not has_repair:
        copy_hi = 0.85
        enc_lo, enc_hi = 0.85, 0.98
    elif skip_mp4_mux:
        copy_hi = 0.55
        enc_lo, enc_hi = 0.55, 0.98
    else:
        copy_hi = 0.50
        enc_lo, enc_hi = 0.50, 0.78

    if on_progress is not None:
        on_progress(copy_lo)

    # Build TS parts in chronological order. First emit all copy spans to inspect real DTS delay.
    span_ts_paths: list[Path | None] = [None] * len(spans)
    copy_timings: dict[int, tuple[Fraction, Fraction, Fraction]] = {}
    copied_frames = 0
    copy_indices = [si for si, (kind, _slo, _shi) in enumerate(spans) if kind == "copy"]
    copy_step_w = (copy_hi - copy_lo) / max(1, len(copy_indices))
    for step_idx, si in enumerate(copy_indices):
        _kind, slo, shi = spans[si]
        check_cancelled()
        span_cnt = sum(1 for p in body_pkts if slo <= p.pts and (shi is None or p.pts < shi))
        ts_path = seg_dir / f"body_{si:03d}.ts"
        if not (len(spans) == 1 and ts_path.is_file() and ts_path.stat().st_size > 0):
            to_in, to_out = _to_split_args(origin, shi + 1 if shi is not None else None)
            cmd = [
                ffmpeg, "-nostdin", "-v", "error", "-y",
                "-copyts",
                *_seek_in_args(origin, slo),
                *to_in,
                "-i", str(staged),
                *to_out,
                "-map", f"0:{v_idx}",
                "-c", "copy", "-copypriorss", "1",
                "-bsf:v", _between_bsf(slo, shi, tb),
                *_ts_output_args(ts_path, None),
            ]
            c_lo = copy_lo + step_idx * copy_step_w
            c_hi = c_lo + copy_step_w
            invoke_ffmpeg_run(
                run,
                cmd,
                on_progress=_make_cmd_progress(on_progress, c_lo, c_hi, expected_frames=span_cnt),
            )
        span_end_approx = float(
            shi if shi is not None else (max(p.pts for p in body_pkts) if body_pkts else end_pts)
        )
        copy_timings[si] = _probe_ts_timing(
            ffprobe, ts_path, run, approx_end_sec=span_end_approx
        )
        span_ts_paths[si] = ts_path
        copied_frames += span_cnt

    if on_progress is not None:
        on_progress(enc_lo)

    def _safe_repair_seek(target_pts: Fraction) -> Fraction:
        prev_keys = [p.pts for p in packets if p.is_key and p.pts <= target_pts]
        return max(origin, (max(prev_keys) if prev_keys else origin) - _EPSILON)

    # Plan proportional [enc_lo, enc_hi] progress across repair, head, and tail encodes.
    encode_tasks: list[tuple[str, int]] = []
    for si, (kind, slo, shi) in enumerate(spans):
        if kind == "repair":
            cnt = sum(1 for p in body_pkts if slo <= p.pts and (shi is None or p.pts < shi))
            encode_tasks.append((f"r:{si}", max(1, cnt)))
    if head_frames > 0:
        encode_tasks.append(("head", head_frames))
    if tail_frames > 0 and k2_bound is not None:
        encode_tasks.append(("tail", tail_frames))
    total_enc_weight = sum(w for _, w in encode_tasks) or 1
    enc_ranges: dict[str, tuple[float, float]] = {}
    cur_p = enc_lo
    for key, w in encode_tasks:
        nxt_p = cur_p + (enc_hi - enc_lo) * (w / total_enc_weight)
        enc_ranges[key] = (cur_p, nxt_p)
        cur_p = nxt_p

    # Emit repair spans inside body with strictly monotonic DTS between neighbors.
    repaired_frames = 0
    repaired_intervals: list[tuple[float, float]] = []
    for si, (kind, slo, shi) in enumerate(spans):
        if kind != "repair":
            continue
        check_cancelled()
        ts_path = seg_dir / f"repair_{si:03d}.ts"
        next_delay = copy_timings[si + 1][0] if (si + 1) in copy_timings else Fraction(0)
        if (si - 1) in copy_timings:
            prev_last_dts = copy_timings[si - 1][2]
            if slo - next_delay > prev_last_dts:
                dts_delay = next_delay
            else:
                dts_delay = max(Fraction(0), (slo - prev_last_dts) / 2)
        else:
            dts_delay = next_delay

        lo_tick = ceil(slo / tb)
        hi_expr = f"*lt(pts\\,{ceil(shi / tb)})" if shi is not None else ""
        r_seek = _safe_repair_seek(slo)

        def _build_repair_cmd(
            c_args: list[str],
            *,
            _r_seek=r_seek,
            _shi=shi,
            _lo_tick=lo_tick,
            _hi_expr=hi_expr,
            _ts_path=ts_path,
            _dts_delay=dts_delay,
        ) -> list[str]:
            to_in, to_out = _to_split_args(origin, _shi + 1 if _shi is not None else None)
            return [
                ffmpeg, "-nostdin", "-v", "error", "-y",
                "-err_detect", "ignore_err",
                "-copyts", "-noaccurate_seek",
                *_seek_in_args(origin, _r_seek),
                *to_in,
                "-i", str(staged),
                *to_out,
                "-map", f"0:{v_idx}",
                "-vf", f"select=gte(pts\\,{_lo_tick}){_hi_expr}",
                *c_args,
                *_ts_output_args(_ts_path, _dts_delay),
            ]

        rep_cnt = sum(1 for p in body_pkts if slo <= p.pts and (shi is None or p.pts < shi))
        r_lo, r_hi = enc_ranges.get(f"r:{si}", (enc_lo, enc_hi))
        _run_encode_with_hw_fallback(
            _build_repair_cmd,
            video_meta,
            preferred_encoder,
            run,
            check_cancelled,
            on_progress=_make_cmd_progress(on_progress, r_lo, r_hi, expected_frames=rep_cnt),
        )
        rep_end_approx = float(
            shi if shi is not None else (max(p.pts for p in body_pkts) if body_pkts else end_pts)
        )
        timing = _probe_ts_timing(
            ffprobe, ts_path, run, approx_end_sec=rep_end_approx
        )
        copy_timings[si] = timing
        span_ts_paths[si] = ts_path
        repaired_frames += rep_cnt
        end_rel = float((shi if shi is not None else limit) - origin)
        repaired_intervals.append((float(slo - origin), end_rel))

    ordered_ts: list[Path] = []
    edges: list[tuple[Path, Fraction, int, int, Fraction]] = []
    if head_frames > 0:
        check_cancelled()
        head_ts = seg_dir / "head.ts"
        head_delay = copy_timings[0][0] if 0 in copy_timings else Fraction(0)
        first_frame_tick = ceil((frames[0] if held_pts is None else held_pts) / tb)
        edges.append((head_ts, head_seek, first_frame_tick, head_frames, head_delay))
        ordered_ts.append(head_ts)

    ordered_ts.extend(p for p in span_ts_paths if p is not None)

    if tail_frames > 0 and k2_bound is not None:
        check_cancelled()
        tail_ts = seg_dir / "tail.ts"
        last_span_idx = len(spans) - 1
        last_delay, _, last_dts = copy_timings[last_span_idx]
        if k2_bound - last_delay > last_dts:
            tail_delay = last_delay
        else:
            tail_delay = max(Fraction(0), (k2_bound - last_dts) / 2)
        # A closed tail starts at an independently decodable keyframe. Seeking
        # just before the *previous* key decoded two extra GOPs for every cut.
        # CRA leading pictures still need the preceding GOP for their references.
        assert last_i is not None
        if k2_bound == packets[last_i].pts:
            tail_seek = k2_bound + _EPSILON
        else:
            tail_seek = max(
                origin,
                max((p.pts for p in packets if p.is_key and p.pts < k2_bound), default=origin)
                - _EPSILON,
            )
        tail_tick = ceil(k2_bound / tb)
        edges.append((tail_ts, tail_seek, tail_tick, tail_frames, tail_delay))
        ordered_ts.append(tail_ts)

    def _edge_command(batch, codec_args):
        cmd = [ffmpeg, "-nostdin", "-v", "error", "-y", "-copyts"]
        for _, seek, *_ in batch:
            cmd += ["-noaccurate_seek", *_seek_in_args(origin, seek), "-i", str(staged)]
        for input_idx, (path, _, tick, count, delay) in enumerate(batch):
            vf = f"select=gte(pts\\,{tick})"
            if held_pts is not None and path.name == "head.ts":
                vf += f",setpts=max(PTS\\,{ceil(start_pts / tb)})"
            cmd += [
                "-map", f"{input_idx}:{v_idx}",
                "-vf", vf,
                "-frames:v", str(count),
                *codec_args, *_ts_output_args(path, delay),
            ]
        return cmd

    # One FFmpeg process can read both boundaries concurrently. Keep all
    # process management and Qt callbacks on RenderThread. A GPU with just
    # one free session can still run the two encodes sequentially.
    if len(edges) == 2 and _resolve_hardware_encoder(codec, preferred_encoder):
        try:
            args = _build_codec_ts_args(video_meta, preferred_encoder=preferred_encoder)
            invoke_ffmpeg_run(
                run, _edge_command(edges, args),
                on_progress=_make_cmd_progress(
                    on_progress, enc_ranges["head"][0], enc_hi, expected_frames=head_frames
                ),
            )
            edges.clear()
        except RuntimeError as exc:
            check_cancelled()
            logging.debug("Retrying edge encodes separately: %s", exc)
    for edge in edges:
        check_cancelled()
        lo, hi = enc_ranges[edge[0].stem]
        _run_encode_with_hw_fallback(
            lambda args, item=edge: _edge_command([item], args),
            video_meta, preferred_encoder, run, check_cancelled,
            on_progress=_make_cmd_progress(on_progress, lo, hi, expected_frames=edge[3]),
        )

    if on_progress is not None:
        on_progress(enc_hi)

    combined_ts = _ts_concat_input(ordered_ts, seg_dir / "combined.ts", check_cancelled)
    mode = "repaired_partial" if damaged_gops else "stream_copy"

    if skip_mp4_mux:
        next_after = min((p.pts for p in packets if p.pts > frames[-1]), default=None)
        if next_after is not None and 0 < next_after - frames[-1] <= Fraction(1, 1):
            last_step = next_after - frames[-1]
        elif len(frames) >= 2:
            steps = [b - a for a, b in zip(frames[-10:], frames[-9:]) if b > a]
            last_step = min(steps) if steps else Fraction(1, 60)
        else:
            last_step = max(Fraction(1, 60), end_pts - frames[0])
        exact_v_dur = (frames[-1] - frames[0]) + last_step
        part_probe = {
            "packets": len(frames),
            "v_dur": float(exact_v_dur),
            "v_dur_frac": exact_v_dur,
            "dts_backwards": 0,
            "dts_equal": 0,
        }
        if on_progress is not None:
            on_progress(1.0)
        return SegmentCutResult(
            index=index,
            part_path=part_out,
            mode=mode,
            copied_frames=copied_frames,
            edge_frames=head_frames + tail_frames,
            repaired_frames=repaired_frames,
            damaged_gops=len(damaged_gops),
            repaired_intervals=repaired_intervals,
            part_probe=part_probe,
            ts_concat_input=combined_ts,
            ts_first_pts=frames[0],
        )

    mux_tag = tag or ("hev1" if codec == "hevc" else "avc1")
    invoke_ffmpeg_run(
        run,
        [
            ffmpeg, "-nostdin", "-v", "error", "-y",
            "-copyts", "-itsoffset", str(-_TS_OFFSET),
            "-i", str(combined_ts),
            "-map", "0:v:0",
            "-c:v", "copy",
            "-tag:v", mux_tag,
            "-output_ts_offset", _sec_str(-frames[0]),
            "-an",
            str(part_out),
        ],
        on_progress=_make_cmd_progress(
            on_progress, enc_hi, 0.98, expected_frames=len(frames)
        ),
    )

    try:
        vp = _verify_segment_mp4(ffmpeg, ffprobe, part_out, run, check_cancelled)
    except OriginalExportError as exc:
        # HEVC segments with newly encoded repair/edge parameter sets require hev1 over hvc1.
        if codec == "hevc" and mux_tag != "hev1":
            run(
                [
                    ffmpeg, "-nostdin", "-v", "error", "-y",
                    "-copyts", "-itsoffset", str(-_TS_OFFSET),
                    "-i", str(combined_ts),
                    "-map", "0:v:0",
                    "-c:v", "copy",
                    "-tag:v", "hev1",
                    "-output_ts_offset", _sec_str(-frames[0]),
                    "-an",
                    str(part_out),
                ]
            )
            vp = _verify_segment_mp4(ffmpeg, ffprobe, part_out, run, check_cancelled)
        else:
            raise exc

    if on_progress is not None:
        on_progress(1.0)

    mode = "repaired_partial" if damaged_gops else "stream_copy"
    return SegmentCutResult(
        index=index,
        part_path=part_out,
        mode=mode,
        copied_frames=copied_frames,
        edge_frames=head_frames + tail_frames,
        repaired_frames=repaired_frames,
        damaged_gops=len(damaged_gops),
        repaired_intervals=repaired_intervals,
        part_probe=vp,
    )
