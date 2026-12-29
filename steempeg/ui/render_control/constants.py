"""Shared constants and small helpers for ``steempeg.ui.render_control`` mixins."""
from __future__ import annotations

import os

_TRANSIENT_STATUS_MS = 3500

_DEFAULT_CLIP_SESSION = {
    "is_trim_mode": False,
    "trim_start_ms": 0,
    "trim_end_ms": 0,
    "trim_ranges": [],
    "trim_sequence": [],
    "active_segment_id": None,
    "zoom_level": 1.0,
    "scroll_x": 0,
    "container": "MP4",
    "codec_text": "H.265 (HEVC)",
    "audio_format": "AAC",
    "output_preset": "Custom",
    "audio_only": False,
    "mute_audio": False,
    "smart_renderer": True,
}

PAUSED_BADGE_TEXT = "Paused"

PAUSED_BADGE_COLOR = "#ffcc00"

CANCELED_BADGE_TEXT = "Canceled"

CANCELED_BADGE_COLOR = "#ff6b6b"  # distinct from Error #ff4444


def _render_history_file_has_batches(path: str) -> bool:
    """True when a render-history file exists and is larger than an empty list.

    ``{"batches": []}`` is a few dozen bytes. A real batch is much larger.
    The startup line is only for a file that can actually take a moment to read.
    """
    try:
        return os.path.isfile(path) and os.path.getsize(path) > 80
    except OSError:
        return False
