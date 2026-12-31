"""Background workers for Refresh ▾ extras (health recheck, Steam icons/names).

These used to run on the GUI thread with WaitCursor and froze the shell —
especially Portable when the Clips sheet was open.
"""
from __future__ import annotations

import copy
import logging
import os
from typing import Dict, List, Tuple

from PySide6.QtCore import QThread, Signal

from steempeg.core import games
from steempeg.core.dash import health
from steempeg.library.scan import _find_mpd, _parse_duration_from_mpd, _resolve_clip_health


class ClipHealthRecheckWorker(QThread):
    """Full ffprobe health pass for listed DASH clip folders."""

    progress = Signal(int, int)  # done, total
    finished_recheck = Signal(object)  # payload dict
    failed = Signal(str)

    def __init__(
        self,
        clip_paths: List[str],
        health_cache: Dict[str, dict],
        parent=None,
    ):
        super().__init__(parent)
        self._clip_paths = list(clip_paths)
        self._health_cache = copy.deepcopy(health_cache)

    @property
    def health_cache(self) -> Dict[str, dict]:
        return self._health_cache

    def run(self) -> None:
        try:
            results: Dict[str, Tuple[str, List[str]]] = {}
            counts = {
                health.ClipHealth.HEALTHY.value: 0,
                health.ClipHealth.DEGRADED.value: 0,
                health.ClipHealth.DEAD.value: 0,
                health.ClipHealth.CURED.value: 0,
            }
            total = len(self._clip_paths)
            for i, path in enumerate(self._clip_paths):
                if self.isInterruptionRequested():
                    break
                report = _resolve_clip_health(
                    path, self._health_cache, fast=False, force=True
                )
                level = report.level.value
                results[os.path.normpath(path)] = (level, list(report.issues))
                counts[level] = counts.get(level, 0) + 1
                self.progress.emit(i + 1, total)

            self.finished_recheck.emit(
                {
                    "results": results,
                    "counts": counts,
                    "checked": len(results),
                    "health_cache": self._health_cache,
                }
            )
        except Exception as exc:
            logging.exception("Clip health recheck worker failed")
            self.failed.emit(str(exc))


class RenderedHealthRecheckWorker(QThread):
    """Force-reprobe duration health for rendered output files off the UI thread."""

    progress = Signal(int, int)  # done, total
    finished_recheck = Signal(object)  # payload dict
    failed = Signal(str)

    def __init__(
        self,
        file_paths: List[str],
        cache_dir: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._file_paths = list(file_paths)
        self._cache_dir = cache_dir

    def run(self) -> None:
        from steempeg.core.rendered_health import assess_rendered_health
        from steempeg.core.rendered_media import (
            is_sane_media_duration,
            load_rendered_companion_meta,
        )

        try:
            results: Dict[str, object] = {}
            counts = {
                health.ClipHealth.HEALTHY.value: 0,
                health.ClipHealth.DEGRADED.value: 0,
                health.ClipHealth.CURED.value: 0,
                health.ClipHealth.DEAD.value: 0,
            }
            total = len(self._file_paths)
            for i, path in enumerate(self._file_paths):
                if self.isInterruptionRequested():
                    break
                expected = None
                meta = (
                    load_rendered_companion_meta(path, cache_dir=self._cache_dir) or {}
                )
                raw = meta.get("expected_duration_sec")
                if is_sane_media_duration(raw):
                    expected = float(raw)
                assessment = assess_rendered_health(
                    path,
                    expected_duration_sec=expected,
                    cache_dir=self._cache_dir,
                )
                results[os.path.normpath(path)] = assessment
                level = assessment.report.level.value
                counts[level] = counts.get(level, 0) + 1
                self.progress.emit(i + 1, total)

            self.finished_recheck.emit(
                {
                    "results": results,
                    "counts": counts,
                    "total": len(results),
                }
            )
        except Exception as exc:
            logging.exception("Rendered health recheck worker failed")
            self.failed.emit(str(exc))


class RenderedRemuxWorker(QThread):
    """Run ``ffmpeg -c copy -shortest`` and re-assess health off the UI thread."""

    finished_remux = Signal(object)  # payload dict
    failed = Signal(str)

    def __init__(
        self,
        file_path: str,
        ffmpeg_exe: str,
        cache_dir: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._file_path = file_path
        self._ffmpeg_exe = ffmpeg_exe
        self._cache_dir = cache_dir

    def run(self) -> None:
        from steempeg.core.rendered_health import (
            apply_assessment_to_companion,
            assess_rendered_health,
            remux_shortest,
        )
        from steempeg.core.rendered_media import (
            is_sane_media_duration,
            load_rendered_companion_meta,
        )

        try:
            ok = remux_shortest(self._file_path, ffmpeg_exe=self._ffmpeg_exe)
            if not ok:
                self.finished_remux.emit(
                    {
                        "ok": False,
                        "file_path": self._file_path,
                        "assessment": None,
                    }
                )
                return
            expected = None
            meta = (
                load_rendered_companion_meta(
                    self._file_path, cache_dir=self._cache_dir
                )
                or {}
            )
            raw = meta.get("expected_duration_sec")
            if is_sane_media_duration(raw):
                expected = float(raw)
            assessment = assess_rendered_health(
                self._file_path,
                expected_duration_sec=expected,
                cache_dir=self._cache_dir,
            )
            apply_assessment_to_companion(
                self._file_path,
                assessment,
                cured=True,
                cache_dir=self._cache_dir,
            )
            self.finished_remux.emit(
                {
                    "ok": True,
                    "file_path": self._file_path,
                    "assessment": assessment,
                }
            )
        except Exception as exc:
            logging.exception("Rendered remux worker failed")
            self.failed.emit(str(exc))


class ClipDurationBackfillWorker(QThread):
    """Parse MPD durations for Skip-restored rows that still show ``--:--``.

    No health / Steam / folder discovery — just duration strings for known paths.
    """

    duration_ready = Signal(str, str)  # clip_path, duration_str
    finished_backfill = Signal(int)  # updated count
    failed = Signal(str)

    def __init__(self, clip_paths: List[str], parent=None):
        super().__init__(parent)
        self._clip_paths = list(clip_paths)

    def run(self) -> None:
        try:
            import time

            updated = 0
            for path in self._clip_paths:
                if self.isInterruptionRequested():
                    break
                if not path or not os.path.isdir(path):
                    continue
                try:
                    _has_mpd, _has_chunks, mpd_path = _find_mpd(path)
                    dur = _parse_duration_from_mpd(mpd_path, dead=False)
                except Exception:
                    continue
                if not dur or dur in ("--:--", "—", "--"):
                    continue
                self.duration_ready.emit(os.path.normpath(path), dur)
                updated += 1
                # Small yield so Clips UI / marquees stay responsive on big sets.
                time.sleep(0.01)
            self.finished_backfill.emit(updated)
        except Exception as exc:
            logging.exception("Clip duration backfill failed")
            self.failed.emit(str(exc))


class SteamIconsRefreshWorker(QThread):
    """Re-download game icons from Steam CDN for the given app ids."""

    progress = Signal(int, int)
    finished_icons = Signal(object)  # {"updated": int, "total": int, "app_ids": [...]}
    failed = Signal(str)

    def __init__(self, app_ids: List[str], cache_dir: str, parent=None, *, prefer_network: bool = True):
        super().__init__(parent)
        self._app_ids = list(app_ids)
        self._cache_dir = cache_dir
        self._prefer_network = prefer_network

    def run(self) -> None:
        try:
            updated = 0
            total = len(self._app_ids)
            for i, app_id in enumerate(self._app_ids):
                if self.isInterruptionRequested():
                    break
                if games.download_icon(app_id, self._cache_dir, prefer_network=self._prefer_network):
                    updated += 1
                self.progress.emit(i + 1, total)
            self.finished_icons.emit(
                {
                    "updated": updated,
                    "total": total,
                    "app_ids": list(self._app_ids),
                }
            )
        except Exception as exc:
            logging.exception("Steam icons refresh worker failed")
            self.failed.emit(str(exc))


class SteamBannersRefreshWorker(QThread):
    """Re-download game hero banners from Steam CDN for the given app ids."""

    progress = Signal(int, int)
    finished_banners = Signal(object)  # {"updated": int, "total": int, "app_ids": [...]}
    failed = Signal(str)

    def __init__(self, app_ids: List[str], cache_dir: str, parent=None, *, prefer_network: bool = True):
        super().__init__(parent)
        self._app_ids = list(app_ids)
        self._cache_dir = cache_dir
        self._prefer_network = prefer_network

    def run(self) -> None:
        try:
            updated = 0
            total = len(self._app_ids)
            for i, app_id in enumerate(self._app_ids):
                if self.isInterruptionRequested():
                    break
                if games.download_banner(app_id, self._cache_dir, prefer_network=self._prefer_network):
                    updated += 1
                self.progress.emit(i + 1, total)
            self.finished_banners.emit(
                {
                    "updated": updated,
                    "total": total,
                    "app_ids": list(self._app_ids),
                }
            )
        except Exception as exc:
            logging.exception("Steam banners refresh worker failed")
            self.failed.emit(str(exc))


class SteamNamesRefreshWorker(QThread):
    """Re-fetch game display names from the Steam store API."""

    progress = Signal(int, int)
    finished_names = Signal(object)  # {"updated": int, "total": int, "names": {id: name}}
    failed = Signal(str)

    def __init__(self, app_ids: List[str], parent=None, *, prefer_network: bool = True):
        super().__init__(parent)
        self._app_ids = list(app_ids)
        self._prefer_network = bool(prefer_network)

    def run(self) -> None:
        try:
            names: Dict[str, str] = {}
            updated = 0
            total = len(self._app_ids)
            for i, app_id in enumerate(self._app_ids):
                if self.isInterruptionRequested():
                    break
                if self._prefer_network:
                    name = games.fetch_game_name(app_id) or games.find_local_steam_game_name(app_id)
                else:
                    name = games.find_local_steam_game_name(app_id) or games.fetch_game_name(app_id)
                if name:
                    names[app_id] = name
                    updated += 1
                self.progress.emit(i + 1, total)
            self.finished_names.emit(
                {
                    "updated": updated,
                    "total": total,
                    "names": names,
                }
            )
        except Exception as exc:
            logging.exception("Steam names refresh worker failed")
            self.failed.emit(str(exc))


class SteamRecordingRootsWorker(QThread):
    """Looks for Steam Game Recording folders on local drives without blocking launch."""

    found_roots = Signal(object)  # list[str]

    def run(self) -> None:
        """Runs the drive scan and emits every recording folder it finds."""
        from steempeg.core.steam_paths import discover_steam_recording_roots

        try:
            roots = discover_steam_recording_roots()
        except Exception:
            logging.exception("Steam recording roots scan failed")
            roots = []
        self.found_roots.emit(list(roots))
