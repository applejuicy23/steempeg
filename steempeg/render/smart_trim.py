"""Smart Trim prototype, enabled by setting STEEMPEG_SMART_TRIM to edgecut.py."""

from __future__ import annotations

import json
import logging
import os
import sys
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from steempeg.render.gpu_decode import ffprobe_beside
from steempeg.render.output_formats import build_audio_args


def smart_trim(
    script, source, output, ffmpeg_exe, start, duration, *,
    mute_audio, audio_format, audio_bitrate, run, progress, check_cancelled,
):
    """Prepare the input, run edgecut, and publish only a verified result."""
    script = Path(script).resolve(strict=True)
    source = Path(source).resolve(strict=True)
    output = Path(output).absolute()
    if output == source or (output.exists() and output.samefile(source)):
        raise RuntimeError("Smart Trim output refers to the source")

    ffmpeg = str(Path(ffmpeg_exe).resolve(strict=True))
    ffprobe = str(Path(ffprobe_beside(ffmpeg)).resolve(strict=True))
    ffmpeg_prefix = [ffmpeg, "-nostdin", "-v", "error", "-y"]
    with TemporaryDirectory(prefix="steempeg-smart-trim-", dir=output.parent) as directory:
        work = Path(directory)
        staged = source
        if source.suffix.lower() == ".mpd" or mute_audio:
            staged = work / "source.mp4"
            maps = [] if mute_audio else ["-map", "0:a?"]
            run([*ffmpeg_prefix, "-i", str(source), "-map", "0:v:0", *maps,
                 "-c", "copy", str(staged)])

        streams = json.loads(run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name,start_time",
            "-of", "json", str(staged),
        ])).get("streams", [])
        video = [stream for stream in streams if stream["codec_type"] == "video"]
        audio = [stream for stream in streams if stream["codec_type"] == "audio"]
        if len(video) != 1 or video[0]["codec_name"] not in {"h264", "hevc"} or len(audio) > 1:
            raise RuntimeError("Smart Trim requires one H.264 or HEVC video and at most one audio track")
        if audio and audio[0]["codec_name"] not in {"aac", "mp3"}:
            raise RuntimeError("Smart Trim supports AAC and MP3 source audio")

        offset = Fraction(video[0].get("start_time", "0"))
        start_pts = offset + Fraction(str(start))
        end_pts = start_pts + Fraction(str(duration))
        if start_pts < 0:
            raise RuntimeError("Smart Trim cannot seek to a negative timestamp")

        env = os.environ.copy()
        env["PATH"] = str(Path(ffmpeg).parent) + os.pathsep + env.get("PATH", "")
        env.update(TMP=str(work), TEMP=str(work), TMPDIR=str(work), PYTHONIOENCODING="utf-8")
        cut = work / "cut.mp4"
        progress("Smart Trim: cutting and verifying…")
        log = run([sys.executable, str(script), "-v", str(staged), f"{float(start_pts):.6f}",
                   f"{float(end_pts):.6f}", str(cut)], env=env)
        logging.debug("Smart Trim edgecut output:\n%s", log)

        if audio and audio_format == "AAC":
            progress("Smart Trim: finalizing audio…")
            finalized = work / "final.mp4"
            audio_args = build_audio_args(audio_format, audio_bitrate, False).split()
            run([*ffmpeg_prefix, "-i", str(cut), "-map", "0:v:0", "-map", "0:a:0",
                 "-c:v", "copy", *audio_args, "-movflags", "+faststart", str(finalized)])
            cut = finalized

        if cut.stat().st_size == 0:
            raise RuntimeError("Smart Trim produced an empty output")
        check_cancelled()
        os.replace(cut, output)
