"""Steam clip preview images: folder lookup and ffmpeg poster cache."""
from __future__ import annotations

import hashlib
import logging
import os
import subprocess
import sys
import tempfile
import time
from threading import Event

from steempeg.core.dash import discovery, repair
from steempeg.core.library_image_quality import library_image_quality
from steempeg.core.rendered_media import resolve_ffmpeg_exe
from steempeg.infra.logging import ffmpeg_cli_loglevel

_THUMB_NAMES = ("thumbnail.jpg", "thumbnail.jpeg", "thumbnail.png")
_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def find_clip_thumbnail(clip_path: str) -> str:
    """Return a preview image path for a clip folder, or '' if none found.

    Checks canonical Steam names in the clip root, then any image in the root,
    then one level of subfolders (some libraries nest thumbs).
    """
    if not clip_path or not os.path.isdir(clip_path):
        return ""

    clip_path = os.path.normpath(clip_path)

    for name in _THUMB_NAMES:
        candidate = os.path.join(clip_path, name)
        if os.path.isfile(candidate):
            return candidate

    subdirs: list[str] = []
    try:
        with os.scandir(clip_path) as it:
            for entry in it:
                name = entry.name
                if name.lower().endswith(_IMAGE_EXTS):
                    try:
                        if entry.is_file():
                            return entry.path
                    except OSError:
                        pass
                try:
                    if entry.is_dir():
                        subdirs.append(entry.path)
                except OSError:
                    continue
    except OSError:
        return ""

    for sub in subdirs:
        for name in _THUMB_NAMES:
            candidate = os.path.join(sub, name)
            if os.path.isfile(candidate):
                return candidate
        try:
            with os.scandir(sub) as sub_it:
                for sub_entry in sub_it:
                    if sub_entry.name.lower().endswith(_IMAGE_EXTS):
                        try:
                            if sub_entry.is_file():
                                return sub_entry.path
                        except OSError:
                            pass
        except OSError:
            continue

    return ""


def find_clip_thumbnail_fast(clip_path: str) -> str:
    """UI-thread safe thumb probe — canonical Steam names only, no listdir/walk.

    Steam writes ``thumbnail.jpg`` in the clip root. Checking those three paths
    via ``isfile`` is enough for Progressive; full ``find_clip_thumbnail`` walks
    the folder and freezes marquees on cold HDDs.
    """
    if not clip_path:
        return ""
    clip_path = os.path.normpath(clip_path)
    for name in _THUMB_NAMES:
        candidate = os.path.join(clip_path, name)
        try:
            if os.path.isfile(candidate):
                return candidate
        except OSError:
            continue
    return ""


def probe_clip_poster_cache(cache_dir: str, clip_path: str) -> str:
    """Return an existing ffmpeg poster path without ``makedirs`` or folder walks.

    Tries path-only key first (Skip/Progressive), then mtime-keyed (Refresh).
    """
    if not cache_dir or not clip_path:
        return ""
    folder = os.path.join(cache_dir, "clip_posters")
    candidates = [clip_poster_cache_path_nostat(cache_dir, clip_path)]
    # mtime-keyed name — one ``stat`` of the clip folder, no listdir.
    try:
        key = hashlib.sha256(
            _clip_folder_identity(clip_path).encode("utf-8")
        ).hexdigest()[:20]
        candidates.append(os.path.join(folder, f"{key}-{library_image_quality().key}.jpg"))
    except OSError:
        pass
    for candidate in candidates:
        try:
            if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
                return candidate
        except OSError:
            continue
    return ""


def resolve_clip_thumbnail_ui_safe(
    clip_path: str, cache_dir: str | None = None
) -> str:
    """Progressive/Skip paint path: Steam thumb / rendered poster + poster cache, no folder walk."""
    if clip_path and os.path.isfile(clip_path):
        stem, _ = os.path.splitext(clip_path)
        for suffix in _IMAGE_EXTS:
            for prefix in (stem, stem + ".thumbnail"):
                candidate = prefix + suffix
                try:
                    if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
                        return candidate
                except OSError:
                    continue
        if cache_dir:
            try:
                from steempeg.core.rendered_media import file_identity

                key = hashlib.sha256(file_identity(clip_path).encode("utf-8")).hexdigest()[:20]
                cached = os.path.join(
                    cache_dir,
                    "rendered_posters",
                    f"{key}-{library_image_quality().key}.jpg",
                )
                if os.path.isfile(cached) and os.path.getsize(cached) > 0:
                    return cached
            except OSError:
                pass
        return ""
    thumb = find_clip_thumbnail_fast(clip_path)
    if thumb:
        return thumb
    if cache_dir:
        return probe_clip_poster_cache(cache_dir, clip_path)
    return ""


def _clip_folder_identity(clip_path: str) -> str:
    norm = os.path.normcase(os.path.normpath(clip_path))
    try:
        st = os.stat(clip_path)
        return f"{norm}|{st.st_mtime_ns}"
    except OSError:
        return norm


def clip_poster_cache_path(cache_dir: str, clip_path: str) -> str:
    key = hashlib.sha256(_clip_folder_identity(clip_path).encode("utf-8")).hexdigest()[:20]
    folder = os.path.join(cache_dir, "clip_posters")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, f"{key}-{library_image_quality().key}.jpg")


def clip_poster_cache_path_nostat(cache_dir: str, clip_path: str) -> str:
    """Poster path keyed only by folder path — no ``stat`` of the library root.

    Used by Skip restore so painting never wakes a sleeping drive. May miss
    posters written under the mtime-keyed name until Refresh/backfill.
    """
    norm = os.path.normcase(os.path.normpath(clip_path or ""))
    key = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:20]
    folder = os.path.join(cache_dir, "clip_posters")
    return os.path.join(folder, f"{key}-{library_image_quality().key}.jpg")


def _find_poster_mpd(clip_path: str) -> str:
    """Best playable manifest to sample a poster frame from."""
    mpds = discovery.find_mpd_paths(clip_path)
    if mpds:
        return mpds[0]

    if not os.path.isdir(clip_path):
        return ""

    for root, _dirs, files in os.walk(clip_path):
        if "session_fixed.mpd" in files:
            return os.path.join(root, "session_fixed.mpd")
        if "session_salvage.mpd" in files:
            return os.path.join(root, "session_salvage.mpd")
        if "session.mpd" in files:
            return repair.fix_steam_manifest(os.path.join(root, "session.mpd"))
    return ""


def extract_clip_poster_frame(
    clip_path: str, cache_dir: str, *, cancelled: Event | None = None,
) -> str:
    """Generate a cached JPEG poster from the clip manifest via ffmpeg."""
    if not clip_path or not cache_dir or (cancelled is not None and cancelled.is_set()):
        return ""

    out_path = clip_poster_cache_path(cache_dir, clip_path)
    if os.path.isfile(out_path) and os.path.getsize(out_path) > 0:
        return out_path
    fail_marker = f"{out_path}.failed"
    if os.path.isfile(fail_marker):
        return ""

    mpd_path = _find_poster_mpd(clip_path)
    if not mpd_path or not os.path.isfile(mpd_path):
        return ""

    fd, partial = tempfile.mkstemp(suffix=".jpg", dir=os.path.dirname(out_path))
    os.close(fd)
    try:
        for seek in ("1", "0"):
            if cancelled is not None and cancelled.is_set():
                return ""
            command = [
                resolve_ffmpeg_exe(),
                "-nostdin",
                "-y",
                "-hide_banner",
                "-loglevel",
                ffmpeg_cli_loglevel(),
                "-ss",
                seek,
            ]
            if cancelled is not None:
                command.extend(("-threads", "1"))
            command.extend(("-i", mpd_path, "-frames:v", "1", *library_image_quality().ffmpeg_args(), partial))
            try:
                if cancelled is None:
                    subprocess.run(command, check=True, timeout=25, creationflags=_NO_WINDOW)
                else:
                    with subprocess.Popen(command, creationflags=_NO_WINDOW) as process:
                        deadline = time.monotonic() + 25
                        while process.poll() is None:
                            if cancelled.wait(.05):
                                process.kill()
                                return ""
                            if time.monotonic() >= deadline:
                                process.kill()
                                raise subprocess.TimeoutExpired(command, 25)
                        if process.returncode:
                            raise subprocess.CalledProcessError(process.returncode, command)
                    if cancelled.is_set():
                        return ""
                if os.path.getsize(partial) > 0:
                    os.replace(partial, out_path)
                    return out_path
            except (OSError, subprocess.SubprocessError) as exc:
                with open(partial, "wb"):
                    pass
                logging.debug(
                    "Clip poster extract failed for %s (seek=%ss): %s", clip_path, seek, exc
                )
    finally:
        try:
            os.unlink(partial)
        except OSError:
            pass
    if cancelled is None or not cancelled.is_set():
        try:
            with open(fail_marker, "wb"):
                pass
        except OSError:
            pass
    return ""


def resolve_clip_thumbnail(
    clip_path: str,
    cache_dir: str | None = None,
    *,
    allow_generate: bool = False,
) -> str:
    """Folder thumbnail first, then cached/generated ffmpeg poster."""
    if clip_path and os.path.isfile(clip_path) and cache_dir:
        from steempeg.core.rendered_media import extract_poster_frame, poster_cache_path

        cached = poster_cache_path(cache_dir, clip_path)
        if os.path.isfile(cached) and os.path.getsize(cached) > 0:
            return cached
        if allow_generate:
            return extract_poster_frame(clip_path, cache_dir)
        return ""
    thumb = find_clip_thumbnail(clip_path)
    if thumb:
        return thumb
    if not cache_dir:
        return ""

    cached = clip_poster_cache_path(cache_dir, clip_path)
    if os.path.isfile(cached) and os.path.getsize(cached) > 0:
        return cached
    if not allow_generate:
        return ""
    return extract_clip_poster_frame(clip_path, cache_dir)
