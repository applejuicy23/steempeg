"""Library folder scan — pure Python, safe to run off the GUI thread."""
from __future__ import annotations

import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Set, Tuple

from steempeg.core import games
from steempeg.core.clip_identity import (
    dedupe_steam_session_folders,
    folder_has_video_chunks,
    is_same_steam_recording,
    is_steam_package_internal_child,
    nested_steam_session_folders,
    pick_best_session_folder,
    steam_session_key,
)
from steempeg.core.dash import health, repair
from steempeg.core.steam_recording_metadata import is_temporary_steam_clip
from steempeg.infra.locale_time import format_clip_date, format_clip_time


def clip_folder_recorded_at(clip_path: str | None) -> datetime | None:
    """UTC timestamp baked into a Steam clip folder name (``…_YYYYMMDD_HHMMSS``).

    Walks up a couple of parents so ``…/clip_…/vid`` still resolves.
    """
    if not clip_path:
        return None
    path = os.path.normpath(clip_path)
    for _ in range(4):
        folder = os.path.basename(path)
        parts = folder.split("_")
        if len(parts) >= 4 and parts[1].isdigit():
            try:
                dt = datetime.strptime(f"{parts[2]}_{parts[3]}", "%Y%m%d_%H%M%S")
                return dt.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
        parent = os.path.dirname(path)
        if not parent or parent == path:
            break
        path = parent
    return None


def clip_folder_default_sort_key(clip_path: str | None) -> float:
    """Stable newest-first key for Default sort / discovery.

    Prefer the Steam recording stamp in the folder name (does not drift when
    antivirus, posters, or Steam touch the directory). Fall back to filesystem
    mtime only for non-Steam / unstamped folders.
    """
    if not clip_path:
        return 0.0
    dt = clip_folder_recorded_at(clip_path)
    if dt is not None:
        return float(dt.timestamp())
    try:
        if os.path.exists(clip_path):
            return float(os.path.getmtime(clip_path))
    except OSError:
        pass
    return 0.0


@dataclass
class ScannedClip:
    full_path: str
    game_name: str
    rec_type: str
    date_display: str
    duration_str: str
    app_id: Optional[str]
    icon_disk_path: str
    use_unknown_icon: bool
    health_level: str
    health_issues: List[str] = field(default_factory=list)


@dataclass
class ScanFinishedStats:
    duplicate_count: int
    health_counts: Dict[str, int]
    library_roots: List[str]
    clip_count: int
    fast: bool


def folder_has_dash_recording(folder_path: str, max_depth: int = 4) -> bool:
    if not folder_path or not os.path.isdir(folder_path):
        return False
    base_depth = os.path.normpath(folder_path).count(os.sep)
    for root, dirs, files in os.walk(folder_path):
        depth = root.count(os.sep) - base_depth
        if depth > max_depth:
            dirs.clear()
            continue
        if any(name.endswith(".mpd") for name in files):
            return True
        if any("chunk-stream" in name for name in files):
            return True
    return False


def is_steam_clip_container_folder(folder_path: str) -> bool:
    if not folder_path:
        return False
    base = os.path.basename(folder_path).lower()
    if base.startswith(("clip_", "bg_", "fg_")):
        return False
    parts = base.split("_")
    if not (len(parts) == 3 and parts[0].isdigit() and len(parts[1]) == 8 and parts[2].isdigit()):
        return False
    if not os.path.isdir(folder_path):
        return False
    for sub in ("clips", "video"):
        sub_path = os.path.join(folder_path, sub)
        try:
            with os.scandir(sub_path) as it:
                for entry in it:
                    if entry.name.lower().startswith(("clip_", "bg_", "fg_")):
                        return True
        except OSError:
            continue
    return False


def is_clip_library_root(folder_path: str) -> bool:
    if not folder_path:
        return False
    base = os.path.basename(folder_path).lower()
    if base.startswith(("clip_", "bg_", "fg_")):
        return False
    if base in ("clips", "video", "gamerecordings"):
        return os.path.isdir(folder_path)
    found_any = False
    try:
        with os.scandir(folder_path) as it:
            for entry in it:
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                found_any = True
                if not entry.name.lower().startswith(("clip_", "bg_", "fg_")):
                    return False
    except OSError:
        return False
    return found_any


def looks_like_single_clip_folder(folder_path: str) -> bool:
    if is_steam_clip_container_folder(folder_path):
        return False
    if is_clip_library_root(folder_path):
        return False
    name = os.path.basename(folder_path).lower()
    if name.startswith(("clip_", "bg_", "fg_")):
        return True
    return folder_has_dash_recording(folder_path)


def collect_clip_roots(base_folder: str) -> Set[str]:
    if not base_folder or not os.path.exists(base_folder):
        return set()

    base_folder = os.path.normpath(base_folder)
    if os.path.basename(base_folder).lower() == "clips":
        parent = os.path.dirname(base_folder)
        if os.path.basename(parent).lower() == "gamerecordings":
            base_folder = parent

    base_name = os.path.basename(base_folder).lower()
    base_is_steam_package = base_name.startswith(("clip_", "bg_", "fg_"))

    roots: Set[str] = set()
    for sub in ("clips", "video"):
        sub_path = os.path.join(base_folder, sub)
        try:
            with os.scandir(sub_path) as it:
                for entry in it:
                    try:
                        if not entry.is_dir():
                            continue
                    except OSError:
                        continue
                    # clip_…/video/fg_… is package payload, not a second library card.
                    if base_is_steam_package and is_steam_package_internal_child(
                        base_name, entry.name.lower()
                    ):
                        continue
                    roots.add(entry.path)
        except OSError:
            continue

    if base_name not in ("gamerecordings", "clips", "video"):
        if looks_like_single_clip_folder(base_folder):
            roots.add(base_folder)
    try:
        with os.scandir(base_folder) as it:
            for entry in it:
                name_lower = entry.name.lower()
                if not name_lower.startswith(("clip_", "bg_", "fg_")):
                    continue
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                if base_is_steam_package and is_steam_package_internal_child(
                    base_name, name_lower
                ):
                    continue
                roots.add(entry.path)
    except OSError:
        pass
    return roots


def _path_under_any_root(path: str, roots: List[str]) -> bool:
    """True when ``path`` is equal to or nested under any library root.

    Expands Steam ``clips``/``video``/``gamerecordings`` aliases so FG/BG under
    sibling ``video`` still count as belonging to a ``…/clips`` library root.
    """
    if not roots:
        return True
    from steempeg.core.clip_identity import expand_library_root_aliases

    norm = os.path.normcase(os.path.normpath(path))
    for root in roots:
        if not root:
            continue
        for alias in expand_library_root_aliases(root):
            r = os.path.normcase(os.path.normpath(alias))
            if norm == r or norm.startswith(r + os.sep):
                return True
    return False


def discover_clip_paths(library_roots: List[str]) -> Tuple[List[str], int]:
    """Return sorted clip folder paths and duplicate count from session dedupe."""
    from steempeg.library.clip_discover_trace import ClipDiscoverTrace, tracing_enabled

    trace = ClipDiscoverTrace(list(library_roots)) if tracing_enabled() else None

    library_root_norms = {os.path.normpath(r) for r in library_roots}
    folders_to_check: Set[str] = set()
    for root in library_roots:
        found = collect_clip_roots(root)
        folders_to_check.update(found)
        if trace is not None:
            for path in found:
                trace.note_collected(path)

    clip_candidates = [
        p for p in folders_to_check if os.path.basename(p).lower().startswith("clip_")
    ]
    temp_set: Set[str] = set()
    if len(clip_candidates) >= 32:
        workers = min(8, max(2, os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for path, is_temp in zip(clip_candidates, ex.map(is_temporary_steam_clip, clip_candidates)):
                if is_temp:
                    temp_set.add(path)
    else:
        for path in clip_candidates:
            if is_temporary_steam_clip(path):
                temp_set.add(path)

    permanent_folders: Set[str] = set()
    for path in folders_to_check:
        if path in temp_set:
            if trace is not None:
                trace.note_filter_skip(path, "steam_temporary_clip")
            continue
        permanent_folders.add(path)

    sorted_folders = sorted(
        list(permanent_folders),
        key=lambda x: (
            -clip_folder_default_sort_key(x),
            os.path.normcase(os.path.normpath(x)),
        ),
    )
    sorted_folders, session_dupes = dedupe_steam_session_folders(
        sorted_folders, preferred_roots=list(library_roots), trace=trace
    )
    if trace is not None:
        trace.note_after_session_dedupe(sorted_folders, session_dupes)

    candidates: List[str] = []
    seen_clip_ids: Set[str] = set()
    duplicate_count = session_dupes

    for full_path in sorted_folders:
        if not os.path.exists(full_path):
            if trace is not None:
                trace.note_filter_skip(full_path, "path_missing")
            continue
        if os.path.normpath(full_path) in library_root_norms:
            if trace is not None:
                trace.note_filter_skip(full_path, "is_library_root_path")
            continue

        folder_name = os.path.basename(full_path).lower()
        if folder_name in ("gamerecordings", "clips", "video"):
            if trace is not None:
                trace.note_filter_skip(full_path, "steam_container_name")
            continue
        if is_steam_clip_container_folder(full_path):
            if trace is not None:
                trace.note_filter_skip(full_path, "steam_clip_container_folder")
            continue
        if is_clip_library_root(full_path):
            if trace is not None:
                trace.note_filter_skip(full_path, "looks_like_library_root")
            continue
        is_steam_name = folder_name.startswith(("clip_", "bg_", "fg_"))
        if not is_steam_name and not folder_has_dash_recording(full_path):
            if trace is not None:
                trace.note_filter_skip(full_path, "no_steam_name_and_no_dash")
            continue
        if "steempeg" in folder_name or folder_name in [
            "logs",
            "cache",
            "_update_extracted",
        ]:
            if trace is not None:
                trace.note_filter_skip(full_path, "steempeg_noise_folder")
            continue

        # Steam session siblings are already collapsed above (playable→one;
        # no-video dead packages may remain). Do not drop them again by key.
        if steam_session_key(folder_name):
            candidates.append(full_path)
            if trace is not None:
                trace.note_filter_keep(full_path, via="steam_session_key")
            continue
        if folder_name in seen_clip_ids:
            duplicate_count += 1
            if trace is not None:
                trace.note_basename_dupe(full_path, folder_name)
            continue
        seen_clip_ids.add(folder_name)
        candidates.append(full_path)
        if trace is not None:
            trace.note_filter_keep(full_path, via="unique_basename")

    if trace is not None:
        trace.note_final(candidates, duplicate_count)
        try:
            paths = trace.flush()
            if paths:
                logging.info("Compare traces in logs/: %s", paths[1])
        except Exception:
            logging.exception("Clip discover trace flush failed")

    return candidates, duplicate_count


def discover_clip_paths_from_health_cache(
    health_cache: Dict[str, dict],
    library_roots: List[str],
) -> Tuple[List[str], int]:
    """Reuse last-known clip paths from ``clip_health_cache`` (no folder walk).

    Only keeps paths that still exist and sit under the configured library roots.
    Session dedupe matches a live scan so Skip does not resurrect duplicate peers.
    """
    existing: List[str] = []
    for raw in health_cache.keys():
        path = os.path.normpath(str(raw or ""))
        if not path or not os.path.isdir(path):
            continue
        if not _path_under_any_root(path, library_roots):
            continue
        existing.append(path)

    sorted_folders = sorted(
        existing,
        key=lambda x: (
            -clip_folder_default_sort_key(x),
            os.path.normcase(os.path.normpath(x)),
        ),
    )
    sorted_folders, session_dupes = dedupe_steam_session_folders(
        sorted_folders, preferred_roots=list(library_roots)
    )

    candidates: List[str] = []
    seen_clip_ids: Set[str] = set()
    duplicate_count = session_dupes
    for full_path in sorted_folders:
        folder_name = os.path.basename(full_path).lower()
        if steam_session_key(folder_name):
            candidates.append(full_path)
            continue
        if folder_name in seen_clip_ids:
            duplicate_count += 1
            continue
        seen_clip_ids.add(folder_name)
        candidates.append(full_path)
    return candidates, duplicate_count


def _resolve_clip_health(
    full_path: str,
    health_cache: Dict[str, dict],
    *,
    fast: bool,
    force: bool = False,
    cache_lock: threading.Lock | None = None,
) -> health.ClipHealthReport:
    norm = os.path.normpath(full_path)
    try:
        mtime = os.path.getmtime(full_path)
    except OSError:
        mtime = 0.0

    if not force:
        if cache_lock is not None:
            with cache_lock:
                entry = health_cache.get(norm)
        else:
            entry = health_cache.get(norm)
        if entry and entry.get("mtime") == mtime:
            try:
                level = health.ClipHealth(entry["level"])
            except ValueError:
                level = health.ClipHealth.DEAD
            return health.ClipHealthReport(level, list(entry.get("issues") or []))

    report = health.assess_clip_health(full_path, probe=not fast)
    if cache_lock is not None:
        with cache_lock:
            if report.probe_failed:
                health_cache.pop(norm, None)
            else:
                health_cache[norm] = {
                    "mtime": mtime,
                    "level": report.level.value,
                    "issues": report.issues,
                }
    else:
        if report.probe_failed:
            health_cache.pop(norm, None)
            return report
        health_cache[norm] = {
            "mtime": mtime,
            "level": report.level.value,
            "issues": report.issues,
        }
    return report


def _find_mpd(full_path: str) -> Tuple[bool, bool, Optional[str]]:
    has_mpd = False
    has_chunks = False
    mpd_path = None
    if not full_path or not os.path.isdir(full_path):
        return False, False, None
    stack = [full_path]
    while stack:
        folder = stack.pop()
        folder_mpd = None
        subdirs: List[str] = []
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    name = entry.name
                    if name.endswith(".mpd"):
                        if folder_mpd is None:
                            folder_mpd = entry.path
                            has_mpd = True
                    elif "chunk-stream" in name:
                        has_chunks = True
                    else:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                subdirs.append(entry.path)
                        except OSError:
                            continue
        except OSError:
            continue
        if folder_mpd is not None:
            mpd_path = folder_mpd
            # Stop descending into chunk trees once a manifest is found.
            continue
        for sub in reversed(sorted(subdirs)):
            stack.append(sub)
    return has_mpd, has_chunks, mpd_path


def _parse_duration_from_mpd(mpd_path: Optional[str], *, dead: bool) -> str:
    if not mpd_path:
        return "—" if dead else "--:--"
    try:
        with open(mpd_path, "r", encoding="utf-8") as f:
            content = f.read()
        match = re.search(
            r'(?:mediaPresentationDuration|duration)="PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?"',
            content,
        )
        if not match:
            return "--:--"
        h = int(match.group(1)) if match.group(1) else 0
        m = int(match.group(2)) if match.group(2) else 0
        s = int(float(match.group(3))) if match.group(3) else 0
        if h == 0 and m == 0:
            return f"{s}s"
        if h == 0:
            return f"{m}m {s}s"
        return f"{h}h {m}m {s}s"
    except OSError:
        return "--:--"


def _resolve_game_name(
    app_id: str,
    game_names_cache: Dict[str, str],
    *,
    allow_network: bool = True,
    cache_lock: threading.Lock | None = None,
) -> str:
    if cache_lock is not None:
        with cache_lock:
            cached = game_names_cache.get(app_id)
    else:
        cached = game_names_cache.get(app_id)
    if cached is not None:
        return cached
    local = games.find_local_steam_game_name(app_id)
    if local:
        if cache_lock is not None:
            with cache_lock:
                game_names_cache[app_id] = local
        else:
            game_names_cache[app_id] = local
        return local
    if not allow_network:
        return f"Unknown Game ({app_id})"
    name = games.fetch_game_name(app_id)
    if name:
        if cache_lock is not None:
            with cache_lock:
                game_names_cache[app_id] = name
        else:
            game_names_cache[app_id] = name
        return name
    return f"Unknown Game ({app_id})"


def _resolve_icon_path(
    app_id: str,
    cache_dir: str,
    icons_cache: Dict[str, str] | None = None,
    *,
    allow_download: bool = True,
    cache_lock: threading.Lock | None = None,
) -> str:
    if icons_cache is not None:
        if cache_lock is not None:
            with cache_lock:
                if app_id in icons_cache:
                    return icons_cache[app_id]
        elif app_id in icons_cache:
            return icons_cache[app_id]

    icon_path = games.game_icon_cache_path(cache_dir, app_id, fallback=not allow_download)
    if os.path.isfile(icon_path) and os.path.getsize(icon_path) > 100:
        if icons_cache is not None:
            if cache_lock is not None:
                with cache_lock:
                    icons_cache[app_id] = icon_path
            else:
                icons_cache[app_id] = icon_path
        return icon_path
    if allow_download:
        games.download_icon(app_id, cache_dir)
        icon_path = games.game_icon_cache_path(cache_dir, app_id)
        if os.path.isfile(icon_path):
            if icons_cache is not None:
                if cache_lock is not None:
                    with cache_lock:
                        icons_cache[app_id] = icon_path
                else:
                    icons_cache[app_id] = icon_path
            return icon_path
    if icons_cache is not None:
        if cache_lock is not None:
            with cache_lock:
                icons_cache[app_id] = ""
        else:
            icons_cache[app_id] = ""
    return ""


def _get_app_id_lock(
    app_id: str,
    cache_lock: threading.Lock | None,
    app_id_locks: Dict[str, threading.Lock] | None,
) -> threading.Lock | None:
    if cache_lock is None or app_id_locks is None:
        return None
    with cache_lock:
        lock = app_id_locks.get(app_id)
        if lock is None:
            lock = threading.Lock()
            app_id_locks[app_id] = lock
        return lock


def scan_single_clip(
    full_path: str,
    *,
    cache_dir: str,
    health_cache: Dict[str, dict],
    game_names_cache: Dict[str, str],
    icons_cache: Dict[str, str] | None = None,
    fast: bool,
    allow_network: bool = True,
    force_health: bool | None = None,
    _cache_lock: threading.Lock | None = None,
    _app_id_locks: Dict[str, threading.Lock] | None = None,
) -> Optional[ScannedClip]:
    has_mpd, has_chunks, mpd_path = _find_mpd(full_path)

    if has_chunks and not has_mpd:
        if allow_network and repair.recover_orphaned_clip(full_path):
            has_mpd, has_chunks, mpd_path = _find_mpd(full_path)

    folder_name = os.path.basename(full_path)
    is_steam_name = folder_name.lower().startswith(("clip_", "bg_", "fg_"))

    # Empty non-Steam folders stay out. Steam clip_/bg_/fg_ trees with no
    # playable media still enter as Dead (Dead filter used to show 0).
    if not has_mpd and not has_chunks and not is_steam_name and not folder_has_video_chunks(full_path):
        return None

    eff_force = (not fast) if force_health is None else bool(force_health)
    health_report = _resolve_clip_health(
        full_path,
        health_cache,
        fast=fast,
        force=eff_force,
        cache_lock=_cache_lock,
    )
    duration_str = _parse_duration_from_mpd(
        mpd_path, dead=health_report.level == health.ClipHealth.DEAD
    )

    parts = folder_name.split("_")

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

        app_lock = _get_app_id_lock(app_id, _cache_lock, _app_id_locks)
        if app_lock is not None:
            with app_lock:
                raw_name = _resolve_game_name(
                    app_id,
                    game_names_cache,
                    allow_network=allow_network,
                    cache_lock=_cache_lock,
                )
                icon_disk_path = _resolve_icon_path(
                    app_id,
                    cache_dir,
                    icons_cache,
                    allow_download=allow_network,
                    cache_lock=_cache_lock,
                )
        else:
            raw_name = _resolve_game_name(
                app_id, game_names_cache, allow_network=allow_network
            )
            icon_disk_path = _resolve_icon_path(
                app_id,
                cache_dir,
                icons_cache,
                allow_download=allow_network,
            )
        game_name = f"   {raw_name}"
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

    date_display = f"{formatted_date}\n{formatted_time}" if formatted_time else formatted_date

    return ScannedClip(
        full_path=full_path,
        game_name=game_name,
        rec_type=rec_type,
        date_display=date_display,
        duration_str=duration_str,
        app_id=app_id,
        icon_disk_path=icon_disk_path,
        use_unknown_icon=use_unknown_icon,
        health_level=health_report.level.value,
        health_issues=list(health_report.issues),
    )


def run_library_scan(
    library_roots: List[str],
    *,
    cache_dir: str,
    health_cache: Dict[str, dict],
    game_names_cache: Dict[str, str],
    fast: bool,
    on_discovered: Callable[[int], None],
    on_clip: Callable[[ScannedClip, int, int], None],
    should_cancel: Callable[[], bool],
    from_cache: bool = False,
    known_paths: Set[str] | None = None,
    force_health: bool | None = None,
) -> ScanFinishedStats:
    """Scan all library roots; invoke callbacks for progress (no Qt).

    fast=True skips ffprobe during health checks only. Game names and icons are
    still fetched from Steam when missing from cache (first launch, new app id),
    unless ``from_cache`` is set (known health-cache paths only, no Steam).

    ``known_paths`` — when set, only emit clips whose path is not already known
    (Skip: quiet append of newly appeared folders after snapshot restore).
    Also skips inferior clip_/bg_/fg_ siblings of a known session, and still
    emits a better sibling (e.g. CLIP replacing an already-listed FG).
    """
    on_discovered(0)
    if from_cache:
        candidates, duplicate_count = discover_clip_paths_from_health_cache(
            health_cache, library_roots
        )
    else:
        candidates, duplicate_count = discover_clip_paths(library_roots)

    if known_paths is not None:
        known = {os.path.normcase(os.path.normpath(p)) for p in known_paths if p}
        known_by_session: Dict[str, str] = {}

        def _remember_session(key: str, path: str) -> None:
            existing = known_by_session.get(key)
            if existing is None:
                known_by_session[key] = path
                return
            best = pick_best_session_folder([existing, path])
            if best:
                known_by_session[key] = os.path.normpath(best)

        nested_copies: Dict[str, str] = {}
        for raw_path in known_paths:
            if not raw_path:
                continue
            path = os.path.normpath(raw_path)
            key = steam_session_key(os.path.basename(path))
            if not key:
                continue
            _remember_session(key, path)
            # CLIP packages claim nested FG/BG stamps so Skip won't re-add an
            # identical top-level copy (scraps still get their own card).
            for nested_key, nested_path in nested_steam_session_folders(path):
                nested_copies.setdefault(nested_key, nested_path)

        filtered: List[str] = []
        for path in candidates:
            norm = os.path.normcase(os.path.normpath(path))
            if norm in known:
                continue
            key = steam_session_key(os.path.basename(path))
            nested_path = nested_copies.get(key) if key else None
            if nested_path and is_same_steam_recording(path, nested_path):
                continue
            if key and key in known_by_session:
                best = pick_best_session_folder([known_by_session[key], path])
                if not best or os.path.normcase(os.path.normpath(best)) != norm:
                    # Known library entry already wins this session — skip.
                    continue
            filtered.append(path)
        candidates = filtered

    total = len(candidates)
    on_discovered(total)

    health_counts = {"healthy": 0, "issues": 0, "dead": 0}
    clip_count = 0
    icons_cache: Dict[str, str] = {}
    allow_network = not from_cache

    def _emit_row(row: ScannedClip | None) -> None:
        nonlocal clip_count
        if row is None:
            return
        if row.health_level == health.ClipHealth.HEALTHY.value:
            health_counts["healthy"] += 1
        elif row.health_level == health.ClipHealth.DEAD.value:
            health_counts["dead"] += 1
        else:
            health_counts["issues"] += 1
        clip_count += 1
        # Use clip_count (successful rows), not loop index — some candidates are skipped.
        on_clip(row, clip_count, total)

    if len(candidates) >= 4:
        cache_lock = threading.Lock()
        app_id_locks: Dict[str, threading.Lock] = {}
        workers = min(8, max(2, os.cpu_count() or 4))

        def _scan_one(path: str) -> Optional[ScannedClip]:
            if should_cancel():
                return None
            return scan_single_clip(
                path,
                cache_dir=cache_dir,
                health_cache=health_cache,
                game_names_cache=game_names_cache,
                icons_cache=icons_cache,
                fast=fast,
                allow_network=allow_network,
                force_health=force_health,
                _cache_lock=cache_lock,
                _app_id_locks=app_id_locks,
            )

        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = []
            for full_path in candidates:
                if should_cancel():
                    break
                futures.append((full_path, ex.submit(_scan_one, full_path)))
            for full_path, future in futures:
                if should_cancel():
                    for _p, pending in futures:
                        pending.cancel()
                    break
                try:
                    row = future.result()
                except Exception as exc:
                    logging.warning("Scan skipped %s: %s", full_path, exc)
                    continue
                _emit_row(row)
    else:
        for full_path in candidates:
            if should_cancel():
                break
            try:
                row = scan_single_clip(
                    full_path,
                    cache_dir=cache_dir,
                    health_cache=health_cache,
                    game_names_cache=game_names_cache,
                    icons_cache=icons_cache,
                    fast=fast,
                    allow_network=allow_network,
                    force_health=force_health,
                )
            except Exception as exc:
                logging.warning("Scan skipped %s: %s", full_path, exc)
                continue
            _emit_row(row)

    return ScanFinishedStats(
        duplicate_count=duplicate_count,
        health_counts=health_counts,
        library_roots=list(library_roots),
        clip_count=clip_count,
        fast=fast,
    )
