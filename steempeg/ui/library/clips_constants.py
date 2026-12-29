"""Shared roles, placeholders, and pure helpers for ``LibraryMixin`` sub-mixins."""
from __future__ import annotations

import math
import os

from PySide6.QtCore import Qt

_CLIP_HEALTH_ROLE = Qt.UserRole + 2

_CLIP_HEALTH_ISSUES_ROLE = Qt.UserRole + 3

_CLIP_CURED_ROLE = Qt.UserRole + 4

_CLIP_DURATION_PLACEHOLDERS = ("", "--:--", "—", "--")


def _format_library_duration_sec(seconds: float | None) -> str:
    """Format a duration in seconds identically to ``_parse_duration_from_mpd``."""
    if seconds is None:
        return ""
    try:
        val = float(seconds)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(val) or val <= 0.0:
        return ""
    total_s = int(val)
    if total_s <= 0:
        total_s = 1
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    if h == 0 and m == 0:
        return f"{s}s"
    if h == 0:
        return f"{m}m {s}s"
    return f"{h}h {m}m {s}s"


def _library_root_is_covered(path: str, roots) -> bool:
    """True when ``path`` is already one of ``roots``, sits inside one, or contains one."""
    key = os.path.normcase(os.path.normpath(path))
    for root in roots or []:
        if not root:
            continue
        other = os.path.normcase(os.path.normpath(root))
        if key == other:
            return True
        if key.startswith(other.rstrip(os.sep) + os.sep):
            return True
        if other.startswith(key.rstrip(os.sep) + os.sep):
            return True
    return False


def _merge_discovered_roots(*groups) -> list:
    """Joins discovered Steam folder lists in order, dropping paths already covered by an earlier one."""
    merged: list = []
    for group in groups:
        for path in group or []:
            if not _library_root_is_covered(path, merged):
                merged.append(os.path.normpath(path))
    return merged
