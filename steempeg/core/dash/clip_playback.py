"""Present the selected Steam clip window on a zero-based playback clock."""

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from steempeg.core.dash.discovery import parse_duration_seconds


def saved_clip_playback_url(mpd_path: str, play_path: str, clip_path: str) -> str:
    """Hide the fragment preroll and tail from mpv's playback and seek clock."""
    manifest = Path(mpd_path)
    if manifest.name.lower() != "session_fixed.mpd" or not (Path(clip_path) / "clip.pb").is_file():
        return play_path

    try:
        original = ET.parse(manifest.with_name("session.mpd")).getroot()
        period = original.find("{*}Period")
        if period is None:
            return play_path
        start = period.get("start", "")
        if not re.fullmatch(r"PT(?:\d+H)?(?:\d+M)?(?:[\d.]+S)?", start):
            return play_path
        clip_start = parse_duration_seconds(f'mediaPresentationDuration="{start}"')
        duration = parse_duration_seconds(
            f'mediaPresentationDuration="{original.get("mediaPresentationDuration", "")}"'
        )
        if clip_start is None or not duration or not clip_start:
            return play_path

        repaired = ET.parse(manifest).getroot()
        anchors = [
            int(template.attrib["presentationTimeOffset"]) / int(template.attrib["timescale"])
            for template in repaired.iterfind(".//{*}SegmentTemplate")
            if "presentationTimeOffset" in template.attrib
        ]
    except (OSError, ET.ParseError, ValueError, KeyError, ZeroDivisionError):
        return play_path

    if not anchors:
        return play_path
    preroll = clip_start - min(anchors)
    if preroll < -0.05:
        return play_path
    # Native DASH exposes the recording's absolute timestamps to EDL. The
    # remux bridge rebases the first packet to zero.
    start = clip_start if play_path.lower().endswith(".mpd") else max(0.0, preroll)
    source = os.path.abspath(play_path).replace("\\", "/")
    return f"edl://%{len(source.encode('utf-8'))}%{source},{start:.6f},{duration:.6f}"
