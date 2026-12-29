"""Shared constants, roles, styles, and pure helpers for ``RenderedLibraryMixin`` sub-mixins."""
from __future__ import annotations

import os
import re

from PySide6.QtCore import Qt

RENDERED_VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}

RENDERED_AUDIO_EXTS = {".mp3", ".wav", ".aac", ".flac", ".m4a", ".ogg", ".opus"}

RENDERED_ALL_EXTS = RENDERED_VIDEO_EXTS | RENDERED_AUDIO_EXTS

_RENDERED_TYPE_FILTER_ROLE = Qt.ItemDataRole.UserRole + 5

_RENDERED_GAME_FILTER_ROLE = Qt.ItemDataRole.UserRole + 6

_RENDERED_THUMB_ROLE = Qt.ItemDataRole.UserRole + 7

_RENDERED_ICON_ROLE = Qt.ItemDataRole.UserRole + 8

_HEALTH_SORT_INDICES = (5, 6)

_FOLDER_SORT_INDICES = (11, 12)

_TYPE_SORT_INDICES = (3, 4)

_DURATION_SORT_INDICES = (9, 10)

_SCREENSHOT_HIDDEN_SORT = (
    _TYPE_SORT_INDICES + _HEALTH_SORT_INDICES + _DURATION_SORT_INDICES + _FOLDER_SORT_INDICES
)

_SCREENSHOTS_SORT_DEFS: tuple[tuple[int, str, str], ...] = (
    (0, "defaultsort.png", "Default"),
    (1, "lettersort1.png", "Game Name (A - Z)"),
    (2, "lettersort2.png", "Game Name (Z - A)"),
    (7, "datesort1.png", "Date (Oldest First)"),
    (8, "datesort2.png", "Date (Newest First)"),
)

_FULL_SORT_DEFS: tuple[tuple[str, str], ...] = (
    ("defaultsort.png", "Default"),
    ("lettersort1.png", "Game Name (A - Z)"),
    ("lettersort2.png", "Game Name (Z - A)"),
    ("lettersort1.png", "Type (A - Z)"),
    ("lettersort2.png", "Type (Z - A)"),
    ("nohealth.png", "Bad health first"),
    ("health.png", "Good health first"),
    ("datesort1.png", "Date (Oldest First)"),
    ("datesort2.png", "Date (Newest First)"),
    ("durationsort1.png", "Duration (Shortest)"),
    ("durationsort2.png", "Duration (Longest)"),
    ("lettersort1.png", "Folder (A - Z)"),
    ("lettersort2.png", "Folder (Z - A)"),
)


def _screenshots_local_sort_index(global_idx: int) -> int:
    for i, (gidx, _icon, _label) in enumerate(_SCREENSHOTS_SORT_DEFS):
        if gidx == int(global_idx):
            return i
    return len(_SCREENSHOTS_SORT_DEFS) - 1


_SHOT_GAME_ROLE = Qt.ItemDataRole.UserRole + 1

_SHOT_MTIME_ROLE = Qt.ItemDataRole.UserRole + 2

_SHOT_SOURCE_ROLE = Qt.ItemDataRole.UserRole + 3  # "steam" | "steempeg"

_SHOT_APP_ID_ROLE = Qt.ItemDataRole.UserRole + 4

_SHOT_THUMB_ROLE = Qt.ItemDataRole.UserRole + 5  # cached thumb path (may be unset)

_GENERIC_SCREENSHOT_GAMES = frozenset({"clip", "unknown", "unknown game"})

_SHOT_VIEWPORT_OVERSCAN_TOP_PX = 360

_SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX = 540

_SHOT_KEEP_OVERSCAN_TOP_PX = 640

_SHOT_KEEP_OVERSCAN_BOTTOM_PX = 960

_SHOT_SCROLL_IDLE_MS = 60

_SHOT_MAX_LIVE_WIDGETS = 240

_RENDERED_VIEWPORT_OVERSCAN_PX = 220

_RENDERED_SCROLL_IDLE_MS = 120

_RENDERED_VIEWPORT_CHUNK = 4

_RENDERED_VIEWPORT_GAP_MS = 20

_RENDERED_IDLE_FILL_CHUNK = 1

_RENDERED_IDLE_FILL_GAP_MS = 120

_RENDERED_IDLE_FILL_START_MS = 520

_LIBRARY_TAB_INACTIVE = """
    QPushButton {
        background-color: #2d2d2d;
        color: #aaaaaa;
        border: 1px solid #353535;
        border-radius: 16px;
        font-weight: bold;
        font-size: 14px;
        padding: 8px 24px;
    }
    QPushButton:hover { color: #ffffff; border-color: #555555; }
"""

_LIBRARY_TAB_ACTIVE = """
    QPushButton {
        background-color: #2d2d2d;
        color: #ffffff;
        border: 1px solid #6b5a8e;
        border-radius: 16px;
        font-weight: bold;
        font-size: 14px;
        padding: 8px 24px;
    }
"""

_ADD_PANEL_BTN = """
    QPushButton {
        background-color: #2d2d2d;
        color: #ffffff;
        border: 1px solid #353535;
        border-radius: 16px;
        font-weight: 800;
        font-size: 18px;
        padding: 0px;
        min-width: 40px;
        max-width: 40px;
        min-height: 40px;
        max-height: 40px;
    }
    QPushButton:hover { background-color: #3a3a3a; border-color: #6b5a8e; }
"""

_LIBRARY_PANEL_DEFS = (
    ("clips", "📁  Clips Manager"),
    ("rendered", "🎬  Rendered videos"),
    ("screenshots", "📷  Screenshots"),
    # ("queue", "📋  Render Queue"),  # future
)

_SCREENSHOT_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _parse_screenshot_game_name(filename: str) -> str:
    """Game prefix from ``{Game}_{ms}ms_{YYYYMMDD}_{HHMMSS}[__clipfolder].ext`` names."""
    from steempeg.core.screenshot_clip_link import parse_steempeg_screenshot_name

    game, _pos_ms, _clip_folder = parse_steempeg_screenshot_name(filename)
    return game or os.path.splitext(os.path.basename(filename))[0]


def _normalize_screenshot_game_key(name: str) -> str:
    """Collapse filename-safe vs Steam display names for matching.

    ``Hatsune Miku_ Project DIVA Mega Mix+`` and
    ``Hatsune Miku: Project DIVA Mega Mix+`` become the same key.
    ``Tom & Jerry`` and ``Tom and Jerry`` also collapse together.
    """
    text = str(name or "").strip().casefold()
    if not text:
        return ""
    text = text.replace("&", " and ")
    text = text.replace("_", " ").replace("-", " ")
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def match_screenshot_game_in_cache(
    game_name: str, cache: dict | None
) -> tuple[str, str]:
    """Map a Steempeg screenshot game label to ``(app_id, canonical_name)``.

    Exact (casefold) first, then punctuation/underscore-normalized equality,
    then a conservative prefix/contains match for truncated names.
    Generic labels like ``Clip`` never match.
    """
    raw = str(game_name or "").strip()
    if not raw:
        return "", ""
    folded = raw.casefold()
    if folded in _GENERIC_SCREENSHOT_GAMES:
        return "", ""
    want = _normalize_screenshot_game_key(raw)
    if not want or want in _GENERIC_SCREENSHOT_GAMES:
        return "", ""

    exact_id = ""
    exact_name = ""
    norm_id = ""
    norm_name = ""
    fuzzy: list[tuple[int, str, str]] = []

    for app_id, cached_name in (cache or {}).items():
        aid = str(app_id or "").strip()
        label = str(cached_name or "").strip()
        if not aid or not label:
            continue
        if label.casefold() == folded:
            exact_id, exact_name = aid, label
            break
        got = _normalize_screenshot_game_key(label)
        if not got:
            continue
        if got == want:
            if not norm_id:
                norm_id, norm_name = aid, label
            continue
        shorter, longer = (want, got) if len(want) <= len(got) else (got, want)
        if len(shorter) < 12:
            continue
        if longer.startswith(shorter) or shorter in longer:
            fuzzy.append((abs(len(got) - len(want)), aid, label))

    if exact_id:
        return exact_id, exact_name
    if norm_id:
        return norm_id, norm_name
    if fuzzy:
        fuzzy.sort(key=lambda row: row[0])
        _delta, aid, label = fuzzy[0]
        return aid, label
    return "", ""


def _rendered_type_label(ext: str) -> str:
    ext = ext.lower()
    if ext in RENDERED_VIDEO_EXTS:
        return ext.lstrip(".").upper()
    if ext in RENDERED_AUDIO_EXTS:
        return ext.lstrip(".").upper()
    return ext.lstrip(".").upper() or "FILE"
