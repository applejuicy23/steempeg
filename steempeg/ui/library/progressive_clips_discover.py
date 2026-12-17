"""Shallow clip discovery for Progressive library launch — no ffprobe / DASH walk."""
from __future__ import annotations

import copy
import logging
import os
from typing import Dict, List

from PySide6.QtCore import QThread, Signal

from steempeg.library.clips_library_cache import (
    _lightweight_row_from_path,
    clips_from_library_cache,
)
from steempeg.library.scan import ScannedClip, discover_clip_paths

_BATCH = 64
_BATCH_YIELD_MS = 4


class ProgressiveClipsDiscoverWorker(QThread):
    """Emit lightweight ScannedClip batches from session cache and/or shallow roots."""

    batch_ready = Signal(object)  # list[ScannedClip]
    finished_ok = Signal(int)  # total rows emitted
    discover_failed = Signal(str)

    def __init__(
        self,
        library_roots: List[str],
        cache_dir: str,
        health_cache: Dict[str, dict],
        game_names_cache: Dict[str, str],
        *,
        prefer_session: bool = True,
        parent=None,
    ):
        super().__init__(parent)
        self._library_roots = list(library_roots)
        self._cache_dir = cache_dir
        self._health_cache = copy.deepcopy(health_cache or {})
        self._game_names_cache = dict(game_names_cache or {})
        self._prefer_session = bool(prefer_session)

    def run(self) -> None:
        try:
            rows = self._collect_rows()
            row_count = len(rows)
            total = 0
            batch: list[ScannedClip] = []
            for idx, row in enumerate(rows, 1):
                if self.isInterruptionRequested():
                    break
                batch.append(row)
                if len(batch) >= _BATCH:
                    self.batch_ready.emit(list(batch))
                    total += len(batch)
                    batch.clear()
                    # Let the UI thread drain placeholder inserts between bursts.
                    if idx < row_count:
                        self.msleep(_BATCH_YIELD_MS)
            if batch and not self.isInterruptionRequested():
                self.batch_ready.emit(list(batch))
                total += len(batch)
            self.finished_ok.emit(total)
        except Exception as exc:
            logging.exception("Progressive clips discover failed")
            self.discover_failed.emit(str(exc))

    def _collect_rows(self) -> list[ScannedClip]:
        roots = [r for r in self._library_roots if r]
        root_keys = {os.path.normcase(os.path.normpath(r)) for r in roots}
        seen: set[str] = set()
        out: list[ScannedClip] = []

        def _is_library_root(path: str) -> bool:
            return os.path.normcase(os.path.normpath(path)) in root_keys

        if self._prefer_session:
            from dataclasses import replace

            from steempeg.library.clips_library_cache import _health_from_cache_or_fs

            for row in clips_from_library_cache(
                self._cache_dir,
                library_roots=roots,
                require_exists=False,
            ):
                if _is_library_root(row.full_path):
                    continue
                key = os.path.normcase(row.full_path)
                if key in seen:
                    continue
                seen.add(key)
                # Session JSON may still say "healthy" from an older Progressive
                # default — refresh so Dead filter matches on-disk truth.
                level, issues = _health_from_cache_or_fs(
                    row.full_path, self._health_cache
                )
                if level != row.health_level or list(issues) != list(
                    row.health_issues or []
                ):
                    row = replace(row, health_level=level, health_issues=issues)
                out.append(row)

        # Same path filter as Refresh / Full — collect_clip_roots alone would
        # paint the library folder itself as an Unknown/FG card (SteamLibrary).
        try:
            paths, _dupes = discover_clip_paths(roots)
        except OSError:
            paths = []
        for path in paths:
            if self.isInterruptionRequested():
                break
            if _is_library_root(path):
                continue
            key = os.path.normcase(os.path.normpath(path))
            if key in seen:
                continue
            seen.add(key)
            row = _lightweight_row_from_path(
                path,
                cache_dir=self._cache_dir,
                health_cache=self._health_cache,
                game_names_cache=self._game_names_cache,
            )
            if row is not None:
                out.append(row)
        # Session cache order + late discovers can leave «old block then new».
        # Same Default key as the Sorting combo / apply_sorting.
        from steempeg.library.scan import clip_folder_default_sort_key

        out.sort(
            key=lambda r: (
                -float(clip_folder_default_sort_key(r.full_path)),
                os.path.normcase(os.path.normpath(str(r.full_path or ""))),
            )
        )
        return out
