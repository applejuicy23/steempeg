"""Read the timeline and recording offsets stored in Steam's recording files."""

import os
import re
from pathlib import Path


_TIMELINE_ID = re.compile(r"timeline_\d+(?:_\d{8})?_\d{6}")
_MAX_METADATA_BYTES = 8 * 1024 * 1024


def _varint(data, pos):
    value = 0
    for shift in range(0, 70, 7):
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
    raise ValueError("Invalid varint")


def _fields(data):
    """Read the protobuf wire types used by Steam without generated classes."""
    pos = 0
    while pos < len(data):
        tag, pos = _varint(data, pos)
        number, wire = tag >> 3, tag & 7
        if not number:
            raise ValueError("Invalid field number")
        if wire == 0:
            value, pos = _varint(data, pos)
        else:
            if wire == 2:
                size, pos = _varint(data, pos)
            elif wire in (1, 5):
                size = 8 if wire == 1 else 4
            else:
                raise ValueError("Unsupported wire type")
            end = pos + size
            if end > len(data):
                raise ValueError("Truncated recording metadata")
            value, pos = data[pos:end], end
        yield number, wire, value


def _metadata_fields(path):
    with open(os.fspath(path), "rb") as handle:
        data = handle.read(_MAX_METADATA_BYTES + 1)
    if len(data) > _MAX_METADATA_BYTES:
        return []
    return list(_fields(data))


def saved_clip_timeline_window(
    clip_path: str | os.PathLike, timeline_name: str,
) -> tuple[int, int | None] | None:
    """Return the saved clip's start and duration in its first Steam timeline."""
    name = os.path.basename(timeline_name).removesuffix(".json")
    try:
        fields = _metadata_fields(Path(clip_path) / "clip.pb")
        offset = next((v for n, w, v in fields if (n, w) == (2, 0)), None)
        first = next((v for n, w, v in fields if (n, w) == (1, 2)), None)
        if offset is None or first is None:
            return None
        timeline = {(n, w): v for n, w, v in _fields(first)}
        # first_timeline_start_offset_ms applies only to the first timeline.
        if timeline.get((1, 2), b"").decode("ascii") != name:
            return None
        return offset, timeline.get((4, 0)) or None
    except (OSError, ValueError, IndexError):
        return None


def is_temporary_steam_clip(clip_path: str | os.PathLike | None) -> bool:
    """Return True when ``clip.pb`` marks the clip folder as temporary (field 8 == 1)."""
    if not clip_path:
        return False
    pb_path = Path(clip_path) / "clip.pb"
    if not pb_path.is_file():
        return False
    try:
        fields = _metadata_fields(pb_path)
    except (OSError, ValueError, IndexError):
        return False
    return any(
        number == 8 and wire == 0 and bool(value)
        for number, wire, value in fields
    )


def recording_timelines(path):
    """Return (timeline JSON basename, recording ID, zero offset) tuples.

    clip.pb and gamerecording.pb both store CGameRecordingTimelineMetadata
    as repeated field 1. Each recording contains its own timeline offset.
    """
    try:
        rows = []
        for number, wire, timeline in _metadata_fields(path):
            if (number, wire) != (1, 2):
                continue
            fields = list(_fields(timeline))
            name = next((v.decode("ascii") for n, w, v in fields if (n, w) == (1, 2)), "")
            if not _TIMELINE_ID.fullmatch(name):
                continue
            for n, w, value in fields:
                if (n, w) != (5, 2):
                    continue
                recording = {(n, w): v for n, w, v in _fields(value)}
                recording_id = recording.get((1, 2), b"").decode("ascii")
                if recording_id:
                    rows.append((name + ".json", recording_id, recording.get((10, 0))))
        return rows
    except (OSError, ValueError, IndexError):
        return []
