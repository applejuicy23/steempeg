"""Smart Renderer helpers for selective DASH repair and edgecut exports."""

from __future__ import annotations

import json
import logging
import os
import sys
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from steempeg.core.dash.health import initial_decode_timeline_jump
from steempeg.core.dash.repair import DASH_COPY_TIMESTAMP_FILTER
from steempeg.render.gpu_decode import ffprobe_beside
from steempeg.render.output_formats import build_audio_args


def _stage_mp4(source, work, ffmpeg, run, *, mute_audio, jump=None):
    ffmpeg_prefix = [ffmpeg, "-nostdin", "-v", "error", "-y"]
    staged = work / "source.mp4"
    maps = ["-map", "0:v:0"] + ([] if mute_audio else ["-map", "0:a?"])
    input_args = ["-fflags", "+igndts"] if jump is not None else []
    copy_args = ["-bsf:v", DASH_COPY_TIMESTAMP_FILTER] if jump is not None else []
    run([*ffmpeg_prefix, *input_args, "-i", str(source), *maps,
         "-c", "copy", *copy_args, str(staged)])
    if jump is None:
        return staged
    logging.info("Smart Renderer: normalizing initial DASH timestamp jump of %.3fs", jump)
    normalized = work / "normalized.mp4"
    run([*ffmpeg_prefix, "-i", str(staged), *maps, "-c", "copy", "-shortest",
         "-avoid_negative_ts", "make_zero", "-fflags", "+genpts", str(normalized)])
    return normalized


def repair_original_export(source, output, ffmpeg_exe, jump, *, mute_audio, run, progress, check_cancelled):
    """Encode the damaged opening and copy from the next independently decodable keyframe."""
    source, output = Path(source).resolve(strict=True), Path(output).absolute()
    ffmpeg = str(Path(ffmpeg_exe).resolve(strict=True))
    ffprobe = str(Path(ffprobe_beside(ffmpeg)).resolve(strict=True))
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
        codec = video["codec_name"]
        if codec == "hevc":
            encoder = ["-c:v", "libx265", "-preset", "ultrafast", "-crf", "18",
                       "-x265-params", "bframes=0:log-level=error"]
        elif codec == "h264" and video["profile"] in {"Constrained Baseline", "Baseline", "Main", "High"}:
            profile = "baseline" if "Baseline" in video["profile"] else video["profile"].lower()
            encoder = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                       "-profile:v", profile, "-bf", "0"]
        else:
            raise RuntimeError(f"Partial repair does not support {codec} {video.get('profile', '')}")

        base = Fraction(video["time_base"])
        first = min(packet["pts"] for packet in packets)
        # Keep the entire reported problem range in the encoded prefix and
        # resume copying at a keyframe beyond it, never in the middle of a GOP.
        first_safe = first + Fraction(str(jump)) / base
        split = next((packet for packet in packets
                      if packet["pts"] >= first_safe and "K" in packet.get("flags", "")), None)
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
        for option, key in (("-color_range", "color_range"), ("-colorspace", "color_space"),
                            ("-color_trc", "color_transfer"), ("-color_primaries", "color_primaries")):
            if video.get(key) not in (None, "unknown", "reserved"):
                encoder += [option, video[key]]

        head, tail, combined = (work / name for name in ("head.ts", "tail.ts", "combined.ts"))
        # Shift the re-encoded DTS by the copied keyframe's reorder delay.
        delay = float((split_pts - split["dts"]) * base)
        run([*ff, "-copyts", "-i", str(staged), "-map", "0:v:0",
             "-vf", f"trim=end_pts={split_pts}", "-pix_fmt", video["pix_fmt"],
             *encoder, "-fps_mode", "passthrough", "-enc_time_base:v", "demux",
             "-bsf:v", f"setts=dts=DTS-({delay})/TB", *ts, str(head)],
            on_frame=lambda frame: report(fixing_label, 0.0, fixing_end, frame, head_count))
        report("Rendering", fixing_end, copying_end, 0, tail_count)
        run([*ff, "-copyts", "-seek_timestamp", "1", "-ss", f"{split_seconds:.6f}",
             "-i", str(staged), "-map", "0:v:0", "-c", "copy", "-copypriorss", "1",
             "-bsf:v", rf"noise=drop=lt(pts\,{split_pts})", *ts, str(tail)],
            on_frame=lambda frame: report("Rendering", fixing_end, copying_end, frame, tail_count))
        # Both streams carry their parameter sets in-band and share the same
        # clock. The healthy suffix needs its own codec headers after the seam.
        total_bytes = head.stat().st_size + tail.stat().st_size
        report("Rendering", copying_end, merging_start, 0, total_bytes)
        with combined.open("wb") as dest:
            for part in (head, tail):
                with part.open("rb") as data:
                    while chunk := data.read(4 * 1024 * 1024):
                        check_cancelled()
                        dest.write(chunk)
                    report("Rendering", copying_end, merging_start, dest.tell(), total_bytes)
        cut = work / "repaired.mp4"
        tag = "hev1" if codec == "hevc" else "avc3"
        run([*ff, "-copyts", "-itsoffset", "-10", "-i", str(combined), "-i", str(staged),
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
            if warnings.strip():
                raise RuntimeError(warnings.strip())
        check_cancelled()
        os.replace(cut, output)


def smart_renderer(
    script, source, output, ffmpeg_exe, start, duration, *,
    mute_audio, audio_format, audio_bitrate, run, progress, check_cancelled,
):
    """Prepare the input, run edgecut, and publish only a verified result."""
    script = Path(script).resolve(strict=True)
    source = Path(source).resolve(strict=True)
    output = Path(output).absolute()
    if output == source or (output.exists() and output.samefile(source)):
        raise RuntimeError("Smart Renderer output refers to the source")

    ffmpeg = str(Path(ffmpeg_exe).resolve(strict=True))
    ffprobe = str(Path(ffprobe_beside(ffmpeg)).resolve(strict=True))
    ffmpeg_prefix = [ffmpeg, "-nostdin", "-v", "error", "-y"]
    with TemporaryDirectory(prefix="steempeg-smart-renderer-", dir=output.parent) as directory:
        work = Path(directory)
        staged = source
        is_dash = source.suffix.lower() == ".mpd"
        if is_dash or mute_audio:
            jump = initial_decode_timeline_jump(str(source.parent)) if is_dash else None
            staged = _stage_mp4(source, work, ffmpeg, run, mute_audio=mute_audio, jump=jump)

        streams = json.loads(run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name,start_time",
            "-of", "json", str(staged),
        ])).get("streams", [])
        video = [stream for stream in streams if stream["codec_type"] == "video"]
        audio = [stream for stream in streams if stream["codec_type"] == "audio"]
        if len(video) != 1 or video[0]["codec_name"] not in {"h264", "hevc"} or len(audio) > 1:
            raise RuntimeError("Smart Renderer requires one H.264 or HEVC video and at most one audio track")
        if audio and audio[0]["codec_name"] not in {"aac", "mp3"}:
            raise RuntimeError("Smart Renderer supports AAC and MP3 source audio")

        offset = Fraction(video[0].get("start_time", "0"))
        start_pts = offset + Fraction(str(start))
        end_pts = start_pts + Fraction(str(duration))
        if start_pts < 0:
            raise RuntimeError("Smart Renderer cannot seek to a negative timestamp")

        env = os.environ.copy()
        env["PATH"] = str(Path(ffmpeg).parent) + os.pathsep + env.get("PATH", "")
        env.update(TMP=str(work), TEMP=str(work), TMPDIR=str(work), PYTHONIOENCODING="utf-8")
        cut = work / "cut.mp4"
        progress("Smart Renderer: cutting and verifying…")
        log = run([sys.executable, str(script), "-v", str(staged), f"{float(start_pts):.6f}",
                   f"{float(end_pts):.6f}", str(cut)], env=env)
        logging.debug("Smart Renderer edgecut output:\n%s", log)

        if audio and audio_format == "AAC":
            progress("Smart Renderer: finalizing audio…")
            finalized = work / "final.mp4"
            audio_args = build_audio_args(audio_format, audio_bitrate, False).split()
            run([*ffmpeg_prefix, "-i", str(cut), "-map", "0:v:0", "-map", "0:a:0",
                 "-c:v", "copy", *audio_args, "-movflags", "+faststart", str(finalized)])
            cut = finalized

        if cut.stat().st_size == 0:
            raise RuntimeError("Smart Renderer produced an empty output")
        check_cancelled()
        os.replace(cut, output)
