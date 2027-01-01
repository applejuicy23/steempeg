"""Persist the Clips Manager row list between sessions (Skip / Smart Launch).

This is a UI snapshot — not a health recheck. Skip restores these rows as-is;
Smart Launch restores them when a cheap roots fingerprint still matches.
Refresh rebuilds them via a real folder scan.
"""
from __future__ import annotations

import hashlib
import os
import time
from datetime import datetime
from typing import Any

from steempeg.core import games
from steempeg.core.clip_identity import expand_library_root_aliases
from steempeg.core.dash import health as dash_health
from steempeg.core.games import game_icon_cache_path
from steempeg.core.steam_recording_metadata import is_temporary_steam_clip
from steempeg.infra import cache as json_cache
from steempeg.infra.locale_time import format_clip_date, format_clip_time
from steempeg.library.scan import (
    ScannedClip,
    clip_folder_default_sort_key,
    clip_folder_recorded_at,
    collect_clip_roots,
)

CACHE_FILENAME = "clips_library_cache.json"
CACHE_VERSION = 1
FINGERPRINT_VERSION = 1


def _root_mtime_ns(path: str) -> int:
    try:
        st = os.stat(path)
        return int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000)))
    except OSError:
        return 0


def compute_library_roots_fingerprint(library_roots: list[str] | None) -> dict[str, Any]:
    """Cheap change detector for Smart Launch — no ffprobe, no deep DASH walks.

    Per configured root: directory mtime + count/digest of shallow clip folder
    names from ``collect_clip_roots`` (listdir of root / clips / video only).
    """
    roots_out: list[dict[str, Any]] = []
    for raw in library_roots or []:
        root = os.path.normpath(str(raw or "").strip())
        if not root:
            continue
        if not os.path.isdir(root):
            roots_out.append(
                {
                    "path": os.path.normcase(root),
                    "mtime_ns": 0,
                    "count": 0,
                    "names_digest": "",
                }
            )
            continue
        names: list[str] = []
        try:
            for clip_path in sorted(collect_clip_roots(root)):
                names.append(os.path.basename(clip_path).lower())
        except OSError:
            names = []
        digest = hashlib.sha256("\0".join(names).encode("utf-8", "replace")).hexdigest()
        roots_out.append(
            {
                "path": os.path.normcase(root),
                "mtime_ns": _root_mtime_ns(root),
                "count": len(names),
                "names_digest": digest,
            }
        )
    roots_out.sort(key=lambda r: str(r.get("path") or ""))
    return {"version": FINGERPRINT_VERSION, "roots": roots_out}


def fingerprints_match(stored: object | None, live: object | None) -> bool:
    """True when both fingerprints describe the same library roots snapshot."""
    if not isinstance(stored, dict) or not isinstance(live, dict):
        return False
    if int(stored.get("version") or 0) != FINGERPRINT_VERSION:
        return False
    if int(live.get("version") or 0) != FINGERPRINT_VERSION:
        return False
    a = stored.get("roots")
    b = live.get("roots")
    if not isinstance(a, list) or not isinstance(b, list) or len(a) != len(b):
        return False
    for left, right in zip(a, b):
        if not isinstance(left, dict) or not isinstance(right, dict):
            return False
        if str(left.get("path") or "") != str(right.get("path") or ""):
            return False
        if int(left.get("mtime_ns") or 0) != int(right.get("mtime_ns") or 0):
            return False
        if int(left.get("count") or 0) != int(right.get("count") or 0):
            return False
        if str(left.get("names_digest") or "") != str(right.get("names_digest") or ""):
            return False
    return True


def library_fingerprint_unchanged(
    cache_dir: str | None,
    library_roots: list[str] | None,
) -> bool:
    """Compare live roots fingerprint to the one stored with the session snapshot."""
    payload = load_clips_library_cache(cache_dir)
    stored = payload.get("fingerprint")
    if not stored:
        return False
    live = compute_library_roots_fingerprint(library_roots)
    if not live.get("roots"):
        return False
    return fingerprints_match(stored, live)


def clips_library_cache_path(cache_dir: str | None) -> str:
    return os.path.join(cache_dir or "", CACHE_FILENAME)


def scanned_clip_to_dict(row: ScannedClip) -> dict[str, Any]:
    return {
        "full_path": row.full_path,
        "game_name": row.game_name,
        "rec_type": row.rec_type,
        "date_display": row.date_display,
        "duration_str": row.duration_str,
        "app_id": row.app_id,
        "icon_disk_path": row.icon_disk_path or "",
        "use_unknown_icon": bool(row.use_unknown_icon),
        "health_level": row.health_level,
        "health_issues": list(row.health_issues or []),
    }


def scanned_clip_from_dict(data: dict[str, Any] | None) -> ScannedClip | None:
    if not isinstance(data, dict):
        return None
    path = str(data.get("full_path") or "").strip()
    if not path:
        return None
    app_id = data.get("app_id")
    if app_id is not None:
        app_id = str(app_id).strip() or None
    return ScannedClip(
        full_path=os.path.normpath(path),
        game_name=str(data.get("game_name") or "   Unknown"),
        rec_type=str(data.get("rec_type") or "🎞️ FG"),
        date_display=str(data.get("date_display") or "Unknown"),
        duration_str=str(data.get("duration_str") or "--:--"),
        app_id=app_id,
        icon_disk_path=str(data.get("icon_disk_path") or ""),
        use_unknown_icon=bool(data.get("use_unknown_icon")),
        health_level=str(data.get("health_level") or "healthy"),
        health_issues=[str(x) for x in (data.get("health_issues") or [])],
    )


def load_clips_library_cache(cache_dir: str | None) -> dict[str, Any]:
    path = clips_library_cache_path(cache_dir)
    payload = json_cache.read_json(path, default={})
    if not isinstance(payload, dict):
        return {}
    return payload


def save_clips_library_cache(
    cache_dir: str | None,
    *,
    library_roots: list[str],
    clips: list[ScannedClip],
) -> None:
    if not cache_dir:
        return
    payload = {
        "version": CACHE_VERSION,
        "saved_at": time.time(),
        "library_roots": [os.path.normpath(r) for r in library_roots if r],
        "clips": [scanned_clip_to_dict(row) for row in clips],
    }
    json_cache.write_json(clips_library_cache_path(cache_dir), payload)


def clear_clips_library_cache(cache_dir: str | None) -> None:
    path = clips_library_cache_path(cache_dir)
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def clips_from_library_cache(
    cache_dir: str | None,
    *,
    library_roots: list[str] | None = None,
    require_exists: bool = True,
) -> list[ScannedClip]:
    """Return snapshot rows. Optionally drop missing folders / off-root paths."""
    payload = load_clips_library_cache(cache_dir)
    raw_clips = payload.get("clips")
    if not isinstance(raw_clips, list):
        return []

    roots = [
        os.path.normpath(alias)
        for r in (library_roots or [])
        if r
        for alias in expand_library_root_aliases(r)
    ]
    root_norms = {os.path.normcase(r) for r in roots}

    def _under_root(path: str) -> bool:
        if not root_norms:
            return True
        norm = os.path.normcase(os.path.normpath(path))
        for r in root_norms:
            if norm == r or norm.startswith(r + os.sep):
                return True
        return False

    out: list[ScannedClip] = []
    seen: set[str] = set()
    for entry in raw_clips:
        row = scanned_clip_from_dict(entry if isinstance(entry, dict) else None)
        if row is None:
            continue
        key = os.path.normcase(row.full_path)
        if key in seen:
            continue
        if require_exists:
            if not os.path.isdir(row.full_path):
                continue
            if (
                os.path.basename(row.full_path).lower().startswith("clip_")
                and is_temporary_steam_clip(row.full_path)
            ):
                continue
        if not _under_root(row.full_path):
            continue
        seen.add(key)
        out.append(row)
    return out


def _health_from_cache_or_fs(
    full_path: str,
    health_cache: dict[str, dict],
) -> tuple[str, list[str]]:
    """Prefer mtime-matched cache; else filesystem assess (no ffprobe).

    Progressive used to default missing cache → healthy, so Dead filter showed
    Apply Filters (0) while empty/corrupt Steam folders still sat on disk.
    """
    norm = os.path.normpath(full_path)
    try:
        mtime = os.path.getmtime(norm)
    except OSError:
        mtime = 0.0
    entry = health_cache.get(norm) or health_cache.get(full_path)
    if isinstance(entry, dict) and entry.get("mtime") == mtime and entry.get("level"):
        return (
            str(entry.get("level")),
            [str(x) for x in (entry.get("issues") or [])],
        )
    try:
        report = dash_health.assess_clip_health(norm, probe=False)
    except Exception:
        report = dash_health.ClipHealthReport(
            dash_health.ClipHealth.DEAD,
            ["Empty or unreadable folder"],
        )
    health_cache[norm] = {
        "mtime": mtime,
        "level": report.level.value,
        "issues": list(report.issues),
    }
    return report.level.value, list(report.issues)


def _lightweight_row_from_path(
    full_path: str,
    *,
    cache_dir: str,
    health_cache: dict[str, dict],
    game_names_cache: dict[str, str],
) -> ScannedClip | None:
    """Build a display row from folder name + caches — no MPD / ffprobe / Steam / disk."""
    if not full_path:
        return None
    folder_name = os.path.basename(full_path)
    parts = folder_name.split("_")
    norm = os.path.normpath(full_path)
    level, issues = _health_from_cache_or_fs(norm, health_cache)

    if len(parts) >= 4 and parts[1].isdigit():
        prefix = parts[0].lower()
        app_id = parts[1]
        if prefix == "clip":
            rec_type = "🎬 Clip"
        elif prefix == "bg":
            rec_type = "📼 BG"
        elif prefix == "fg":
            rec_type = "🎞️ FG"
        else:
            rec_type = "Unknown"
        raw_name = game_names_cache.get(app_id) or f"Unknown Game ({app_id})"
        game_name = f"   {raw_name}"
        icon_disk_path = game_icon_cache_path(cache_dir, app_id)
        if not (os.path.isfile(icon_disk_path) and os.path.getsize(icon_disk_path) > 100):
            icon_disk_path = ""
        use_unknown_icon = False
        try:
            dt_utc = clip_folder_recorded_at(full_path)
            if dt_utc is None:
                raise ValueError("no folder stamp")
            formatted_date = format_clip_date(dt_utc)
            formatted_time = format_clip_time(dt_utc)
        except Exception:
            try:
                formatted_date = format_clip_date(datetime.strptime(parts[2], "%Y%m%d"))
            except Exception:
                formatted_date = parts[2]
            try:
                formatted_time = format_clip_time(datetime.strptime(parts[3], "%H%M%S"))
            except Exception:
                formatted_time = ""
    else:
        rec_type = "🎞️ FG"
        game_name = "   Unknown"
        formatted_date = "Unknown"
        formatted_time = ""
        app_id = None
        icon_disk_path = ""
        use_unknown_icon = True

    date_display = (
        f"{formatted_date}\n{formatted_time}" if formatted_time else formatted_date
    )
    return ScannedClip(
        full_path=norm,
        game_name=game_name,
        rec_type=rec_type,
        date_display=date_display,
        duration_str="--:--",
        app_id=app_id,
        icon_disk_path=icon_disk_path,
        use_unknown_icon=use_unknown_icon,
        health_level=level,
        health_issues=issues,
    )


def seed_clips_from_health_cache(
    cache_dir: str | None,
    *,
    library_roots: list[str],
    health_cache: dict[str, dict],
    game_names_cache: dict[str, str],
) -> list[ScannedClip]:
    """Instant Skip seed when no session snapshot exists yet (no folder I/O)."""
    if not cache_dir:
        return []
    # String filter only — never ``isdir`` here (Skip must stay instantaneous).
    roots = [
        os.path.normpath(alias)
        for r in library_roots
        if r
        for alias in expand_library_root_aliases(r)
    ]
    root_norms = {os.path.normcase(r) for r in roots}

    def _under_root(path: str) -> bool:
        if not root_norms:
            return True
        norm = os.path.normcase(os.path.normpath(path))
        for r in root_norms:
            if norm == r or norm.startswith(r + os.sep):
                return True
        return False

    paths: list[str] = []
    seen: set[str] = set()
    for raw in health_cache.keys():
        path = os.path.normpath(str(raw or ""))
        if not path or not _under_root(path):
            continue
        key = os.path.normcase(path)
        if key in seen:
            continue
        seen.add(key)
        paths.append(path)

    rows: list[ScannedClip] = []
    for path in paths:
        row = _lightweight_row_from_path(
            path,
            cache_dir=cache_dir,
            health_cache=health_cache,
            game_names_cache=game_names_cache,
        )
        if row is not None:
            rows.append(row)
    return rows


def find_new_clip_rows_fast(
    library_roots: list[str] | None,
    known_keys: set[str],
    *,
    cache_dir: str | None,
    health_cache: dict[str, dict] | None = None,
    game_names_cache: dict[str, str] | None = None,
    max_new: int = 32,
) -> list[ScannedClip]:
    """Shallow ``os.scandir()`` diff to catch newly recorded clips before first paint.

    No deep DASH walk, no ffprobe, and no network calls — only folder names,
    cached health / local filesystem assessment, and local Steam ``.acf`` names.
    """
    roots = [r for r in (library_roots or []) if r]
    if not roots or max_new <= 0:
        return []
    root_keys = {os.path.normcase(os.path.normpath(r)) for r in roots}
    seen: set[str] = set()
    candidates: list[str] = []
    for root in roots:
        try:
            found = collect_clip_roots(root)
        except OSError:
            continue
        for path in found:
            norm = os.path.normpath(path)
            key = os.path.normcase(norm)
            if key in root_keys or key in known_keys or key in seen:
                continue
            seen.add(key)
            candidates.append(norm)
    if not candidates:
        return []

    candidates.sort(
        key=lambda p: (
            -float(clip_folder_default_sort_key(p)),
            os.path.normcase(p),
        )
    )

    hcache = health_cache if isinstance(health_cache, dict) else {}
    names_cache = game_names_cache if isinstance(game_names_cache, dict) else {}
    out: list[ScannedClip] = []
    for path in candidates:
        if len(out) >= max_new:
            break
        base = os.path.basename(path)
        if base.lower().startswith("clip_") and is_temporary_steam_clip(path):
            continue
        parts = base.split("_")
        if len(parts) >= 4 and parts[1].isdigit():
            aid = parts[1]
            cached = names_cache.get(aid)
            if not cached or games.is_unresolved_game_name(cached, aid):
                local = games.find_local_steam_game_name(aid)
                if local:
                    names_cache[aid] = local
        row = _lightweight_row_from_path(
            path,
            cache_dir=cache_dir or "",
            health_cache=hcache,
            game_names_cache=names_cache,
        )
        if row is not None:
            out.append(row)
    return out
