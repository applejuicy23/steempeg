"""Screenshots scanning, light refresh, session prefetch/restore, thumb & name backfill, sorting, and filtering."""
from __future__ import annotations

import logging
import os
from PySide6.QtCore import Qt, QPoint, QSize, QTimer
from PySide6.QtWidgets import QAbstractItemView, QApplication, QListWidget, QListWidgetItem
from steempeg.library.screenshots_library_cache import save_screenshots_library_cache
from steempeg.ui.library.screenshot_photo import ScreenshotPhoto
from steempeg.ui.library.rendered_constants import (
    _SHOT_APP_ID_ROLE,
    _SHOT_GAME_ROLE,
    _SHOT_MTIME_ROLE,
    _SHOT_SOURCE_ROLE,
    _SHOT_THUMB_ROLE,
    _parse_screenshot_game_name,
)


class ScreenshotsScanMixin:
    """Mixin slice extracted from ``steempeg.ui.library.rendered_library.RenderedLibraryMixin``."""

    def choose_screenshots_folder(self) -> None:
        """Pick the folder used for Steempeg screenshots (Settings key)."""
        from PySide6.QtWidgets import QFileDialog
        from steempeg.ui.settings_prefs import (
            KEY_SCREENSHOTS_FOLDER,
            normalize_screenshots_folder,
            resolve_screenshots_folder,
        )

        settings = {}
        if hasattr(self, "load_user_settings"):
            settings = self.load_user_settings() or {}
        start = resolve_screenshots_folder(settings)
        folder = QFileDialog.getExistingDirectory(
            self.ui, "Select Screenshots Folder", start
        )
        if not folder:
            return
        folder = normalize_screenshots_folder(folder)
        if hasattr(self, "save_user_settings"):
            self.save_user_settings(KEY_SCREENSHOTS_FOLDER, folder)
        self.screenshots_dir = folder
        self.refresh_screenshots_library(force=True)
        self._sync_library_footer_for_mode()

    def refresh_screenshots_library(self, *, force: bool = True) -> None:
        """Rescan Screenshots: Steempeg folder now, Steam userdata in background.

        Never walks Steam on the UI thread — that blocked launch for 8k+ shots.
        Grid gets light placeholders; ``ScreenshotPhoto`` + thumbs only for the
        visible viewport (scroll-driven).
        """
        self._ensure_screenshots_widgets()
        folder = self._screenshots_folder_path()
        if not force and getattr(self, "_screenshots_scanned_folder", None) == folder:
            if self.grid_screenshots.count() > 0:
                # Tab flip only — filters already applied; re-walking 8k rows to
                # setHidden is pure UI lag.
                self._update_library_count_label()
                self._schedule_screenshots_viewport_refresh(50)
                return

        self._stop_steam_screenshots_scan()
        self._stop_screenshot_thumb_backfill()
        self._stop_screenshot_game_name_backfill()
        self._invalidate_screenshot_norm_app_id_map()
        self._pending_cached_screenshot_thumbs = []
        self._screenshot_thumb_chunk_scheduled = False
        self._screenshot_live_paths = set()
        self._screenshots_viewport_primed = False
        self._screenshots_games_catalog = None
        self._screenshots_session_painted = False
        self._screenshots_prefetch_payload = None
        self._screenshots_cache_empty = False
        self._screenshots_known_count = 0
        self._screenshots_unhidden_indices = None
        self._screenshots_filters_were_active = False
        self.grid_screenshots.clear()
        table = getattr(self, "table_screenshots", None)
        if table is not None:
            table.setRowCount(0)
        self._screenshot_items_by_path = {}
        self._screenshot_seen_paths = set()
        self._screenshots_last_reflow_w = None

        steempeg_rows = self._collect_steempeg_screenshot_rows(folder)
        steempeg_rows.sort(key=lambda t: float(t.get("mtime") or 0.0), reverse=True)
        self._paint_screenshot_rows(steempeg_rows, rebuild_index=True)

        self._screenshots_scanned_folder = folder
        if not hasattr(self, "_sort_applied_by_panel"):
            self._sort_applied_by_panel = {}
        if hasattr(self, "combo_sort"):
            self._sort_applied_by_panel["screenshots"] = self._screenshots_global_sort_index()
        if self._screenshots_global_sort_index() != 0:
            self.apply_screenshots_sorting()
        self._apply_screenshots_filters(refresh_viewport=False)
        self._update_library_count_label()
        # Progress stays on library Shots count — never the Render Settings status row.
        if steempeg_rows:
            self._screenshots_viewport_primed = True
            self._schedule_screenshots_viewport_refresh(0)
            self._schedule_screenshots_grid_reflow(0)
        else:
            self._screenshots_viewport_primed = False
        self._start_steam_screenshots_scan()

    def _paint_screenshot_rows(
        self, rows: list[dict], *, rebuild_index: bool = False
    ) -> None:
        """Append light QListWidget placeholders (no ScreenshotPhoto / QPixmap)."""
        grid = getattr(self, "grid_screenshots", None)
        if grid is None or not rows:
            if rebuild_index:
                self._rebuild_screenshot_path_index()
            return
        seen = getattr(self, "_screenshot_seen_paths", None)
        if not isinstance(seen, set):
            seen = set()
            self._screenshot_seen_paths = seen
        index = getattr(self, "_screenshot_items_by_path", None)
        if not isinstance(index, dict):
            index = {}
            self._screenshot_items_by_path = index

        # Grid mode: skip table inserts during bulk plant (huge hitch on 8k).
        sync_table = getattr(self, "_screenshots_view_mode", "grid") == "list"
        cell_size = self._screenshots_cell_qsize()
        self._screenshots_unhidden_indices = None

        grid.setUpdatesEnabled(False)
        grid.blockSignals(True)
        try:
            for row in rows:
                path = str(row.get("full_path") or "")
                if not path:
                    continue
                key = self._screenshot_path_key(path)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    mtime = float(row.get("mtime") or 0.0)
                except (TypeError, ValueError):
                    mtime = 0.0
                source = str(row.get("source") or "steempeg")
                raw_game = str(row.get("game_name") or "").strip()
                app_id = str(row.get("app_id") or "")
                if (
                    source.strip().lower() == "steam"
                    and raw_game
                    and not self._is_screenshot_placeholder_name(raw_game, app_id)
                ):
                    game = raw_game
                else:
                    game = raw_game or _parse_screenshot_game_name(path)
                    game, app_id = self._enrich_steempeg_screenshot_identity(
                        path, game, app_id, source=source
                    )
                item = self._make_screenshot_item(
                    path, mtime, game, source=source, app_id=app_id, cell_size=cell_size
                )
                grid.addItem(item)
                index[key] = item
                if sync_table:
                    self._append_screenshots_table_row_from_grid_item(item)
        finally:
            grid.blockSignals(False)
            grid.setUpdatesEnabled(True)
        if rebuild_index:
            self._rebuild_screenshot_path_index()

    def _stop_steam_screenshots_scan(self) -> None:
        self._steam_screenshots_light_mode = False
        self._steam_screenshots_light_changed = False
        worker = getattr(self, "_steam_screenshots_worker", None)
        if worker is None:
            if hasattr(self, "_maybe_finish_refresh_visual_feedback"):
                self._maybe_finish_refresh_visual_feedback()
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(2000)
        self._steam_screenshots_worker = None
        if hasattr(self, "_maybe_finish_refresh_visual_feedback"):
            self._maybe_finish_refresh_visual_feedback()

    def _remove_screenshot_paths_from_ui(self, paths) -> int:
        """Drop deleted screenshot tiles from grid/table without rebuilding surviving ones."""
        norm_keys = {self._screenshot_path_key(p) for p in (paths or []) if p}
        if not norm_keys:
            return 0
        grid = getattr(self, "grid_screenshots", None)
        removed = 0
        if grid is not None:
            seen = getattr(self, "_screenshot_seen_paths", None)
            index = getattr(self, "_screenshot_items_by_path", None)
            live = getattr(self, "_screenshot_live_paths", None)
            grid.setUpdatesEnabled(False)
            was_blocked = grid.blockSignals(True)
            try:
                for i in range(grid.count() - 1, -1, -1):
                    item = grid.item(i)
                    if item is None:
                        continue
                    path = str(item.data(Qt.ItemDataRole.UserRole) or "")
                    key = self._screenshot_path_key(path)
                    if key not in norm_keys:
                        continue
                    if grid.itemWidget(item) is not None:
                        self._dematerialize_screenshot_item(item)
                    grid.takeItem(i)
                    if isinstance(seen, set):
                        seen.discard(key)
                    if isinstance(index, dict):
                        index.pop(key, None)
                    if isinstance(live, set):
                        live.discard(key)
                    removed += 1
            finally:
                grid.blockSignals(was_blocked)
                grid.setUpdatesEnabled(True)
        table = getattr(self, "table_screenshots", None)
        if table is not None and table.rowCount() > 0:
            table.setUpdatesEnabled(False)
            try:
                for row in range(table.rowCount() - 1, -1, -1):
                    item = table.item(row, 0)
                    if item is None:
                        continue
                    path = str(item.data(Qt.ItemDataRole.UserRole) or "")
                    if self._screenshot_path_key(path) in norm_keys:
                        table.removeRow(row)
            finally:
                table.setUpdatesEnabled(True)
        if removed:
            self._screenshots_unhidden_indices = None
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
        return removed

    def _on_steam_screenshots_removed(self, paths: list) -> None:
        if not paths:
            return
        removed = self._remove_screenshot_paths_from_ui(paths)
        if removed:
            self._steam_screenshots_light_changed = True

    def light_refresh_screenshots_library(self, *, only_if_loaded: bool = False) -> None:
        """Diff local and Steam screenshots without clearing existing tiles or filters."""
        if (
            only_if_loaded
            and getattr(self, "_library_panel_mode", "") != "screenshots"
        ):
            grid = getattr(self, "grid_screenshots", None)
            if grid is None or (
                grid.count() == 0
                and not getattr(self, "_screenshots_session_painted", False)
            ):
                return

        self._ensure_screenshots_widgets()
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return
        if not getattr(self, "_refresh_visual_active", False) and hasattr(
            self, "_begin_refresh_visual_feedback"
        ):
            self._begin_refresh_visual_feedback(light=True)
        worker = getattr(self, "_steam_screenshots_worker", None)
        if worker is not None and worker.isRunning():
            self._schedule_screenshots_viewport_refresh(0)
            return

        folder = self._screenshots_folder_path()
        scanned_folder = getattr(self, "_screenshots_scanned_folder", None)
        if (
            (
                grid.count() == 0
                and not getattr(self, "_screenshots_session_painted", False)
            )
            or (scanned_folder and scanned_folder != folder)
        ):
            self.refresh_screenshots_library(force=True)
            return

        local_rows = self._collect_steempeg_screenshot_rows(folder)
        local_keys = {
            self._screenshot_path_key(str(r.get("full_path") or ""))
            for r in local_rows
            if r.get("full_path")
        }
        seen = getattr(self, "_screenshot_seen_paths", None)
        if not isinstance(seen, set):
            seen = set()
            self._screenshot_seen_paths = seen
        removed_local_paths: list[str] = []
        known_steam: set[str] = set()
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if not path:
                continue
            source = str(item.data(_SHOT_SOURCE_ROLE) or "steempeg").strip().lower()
            if source == "steam":
                known_steam.add(path)
            elif self._screenshot_path_key(path) not in local_keys:
                removed_local_paths.append(path)

        removed_local = (
            self._remove_screenshot_paths_from_ui(removed_local_paths)
            if removed_local_paths
            else 0
        )
        new_local = [
            row
            for row in local_rows
            if row.get("full_path")
            and self._screenshot_path_key(str(row["full_path"])) not in seen
        ]
        if new_local:
            self._paint_screenshot_rows(new_local, rebuild_index=False)

        self._screenshots_scanned_folder = folder
        self._start_steam_screenshots_scan(
            known_paths=known_steam,
            light_mode=True,
            light_changed=bool(removed_local or new_local),
        )
        self._schedule_screenshots_viewport_refresh(0)

    def _start_steam_screenshots_scan(
        self,
        *,
        known_paths: set[str] | None = None,
        light_mode: bool = False,
        light_changed: bool = False,
    ) -> None:
        self._stop_steam_screenshots_scan()
        self._steam_screenshots_light_mode = bool(light_mode)
        self._steam_screenshots_light_changed = bool(light_changed)
        from steempeg.ui.library.steam_screenshots_scan import SteamScreenshotsScanWorker

        worker = SteamScreenshotsScanWorker(
            game_names_cache=getattr(self, "game_names_cache", None) or {},
            known_paths=known_paths,
            parent=getattr(self, "ui", None),
        )
        self._steam_screenshots_worker = worker
        worker.removed_paths_ready.connect(self._on_steam_screenshots_removed)
        worker.batch_ready.connect(self._on_steam_screenshots_batch)
        worker.scan_failed.connect(self._on_steam_screenshots_scan_failed)
        worker.finished_ok.connect(self._on_steam_screenshots_scan_finished)
        worker.start()

    def _steam_entries_to_rows(self, entries: list[dict]) -> list[dict]:
        rows: list[dict] = []
        for entry in entries:
            path = str(entry.get("path") or entry.get("full_path") or "")
            if not path:
                continue
            app_id = str(entry.get("app_id") or "")
            raw_game = str(entry.get("game_name") or "").strip()
            if app_id and (
                not raw_game or self._is_screenshot_placeholder_name(raw_game, app_id)
            ):
                game = self._screenshot_game_name_for_app_id(app_id)
            else:
                game = raw_game or (
                    self._screenshot_game_name_for_app_id(app_id) if app_id else "Unknown"
                )
            try:
                mtime = float(entry.get("mtime") or 0.0)
            except (TypeError, ValueError):
                mtime = 0.0
            rows.append(
                {
                    "full_path": os.path.normpath(path),
                    "mtime": mtime,
                    "game_name": game,
                    "source": "steam",
                    "app_id": app_id,
                }
            )
        return rows

    def _on_steam_screenshots_batch(self, entries: list) -> None:
        if not isinstance(entries, list) or not entries:
            return
        rows = self._steam_entries_to_rows(entries)
        if getattr(self, "_steam_screenshots_light_mode", False) and rows:
            self._steam_screenshots_light_changed = True
        self._paint_screenshot_rows(rows, rebuild_index=False)
        self._screenshots_session_painted = True
        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        on_shots = str(getattr(self, "_library_panel_mode", "") or "") == "screenshots"
        if on_shots and not getattr(self, "_screenshots_viewport_primed", False):
            self._screenshots_viewport_primed = True
            self._schedule_screenshots_viewport_refresh(0)
            self._schedule_screenshots_grid_reflow(0)

    def _on_steam_screenshots_scan_failed(self, message: str) -> None:
        logging.warning("Steam screenshots scan failed: %s", message)
        self._steam_screenshots_worker = None
        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if hasattr(self, "_maybe_finish_refresh_visual_feedback"):
            self._maybe_finish_refresh_visual_feedback()

    def _on_steam_screenshots_scan_finished(self, total: int) -> None:
        worker = getattr(self, "_steam_screenshots_worker", None)
        if worker is not None:
            try:
                cache_changed = False
                for app_id, name in (worker.game_names_cache or {}).items():
                    aid = str(app_id)
                    if not aid or not name:
                        continue
                    if self._is_screenshot_placeholder_name(str(name), aid):
                        continue
                    cache = getattr(self, "game_names_cache", None)
                    if not isinstance(cache, dict):
                        cache = {}
                        self.game_names_cache = cache
                    if cache.get(aid) != name:
                        cache[aid] = str(name)
                        cache_changed = True
                if cache_changed:
                    self._invalidate_screenshot_game_lookup_memo()
                if hasattr(self, "save_json_cache"):
                    try:
                        self.save_json_cache()
                    except Exception:
                        pass
            except Exception:
                logging.debug("Steam screenshot name merge failed", exc_info=True)
        self._steam_screenshots_worker = None
        QTimer.singleShot(0, lambda n=int(total or 0): self._finish_steam_screenshots_merge(n))

    def _finish_steam_screenshots_merge(self, steam_total: int) -> None:
        if getattr(self, "_steam_screenshots_finish_busy", False):
            return
        self._steam_screenshots_finish_busy = True
        light_mode = bool(getattr(self, "_steam_screenshots_light_mode", False))
        light_changed = bool(getattr(self, "_steam_screenshots_light_changed", False))
        self._steam_screenshots_light_mode = False
        self._steam_screenshots_light_changed = False
        try:
            if light_mode and not light_changed:
                if hasattr(self, "_update_library_count_label"):
                    self._update_library_count_label()
                self._schedule_screenshots_viewport_refresh(0)
                return

            self._rebuild_screenshot_path_index()
            self._backfill_steempeg_screenshot_identities()
            if light_mode:
                self.apply_screenshots_sorting()
            self._apply_screenshots_filters(refresh_viewport=False)
            folder = self._screenshots_folder_path()
            self._screenshots_scanned_folder = folder
            self._screenshots_session_painted = True
            snapshot = self._collect_screenshot_grid_snapshot()
            self._screenshots_known_count = len(snapshot)
            self._persist_screenshots_library_snapshot(folder, snapshot)
            steem_n = sum(
                1
                for row in snapshot
                if str(row.get("source") or "").lower() != "steam"
            )
            steam_n = len(snapshot) - steem_n
            grid = getattr(self, "grid_screenshots", None)
            if grid is not None:
                from steempeg.ui.library.library_styles import (
                    sync_screenshots_vertical_scrollbar,
                )

                sync_screenshots_vertical_scrollbar(grid)
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            logging.info(
                "Screenshots refresh done: total=%d steempeg=%d steam=%d "
                "steam_emitted=%d light=%s",
                len(snapshot),
                steem_n,
                steam_n,
                steam_total,
                light_mode,
            )
            self._schedule_screenshots_viewport_refresh(0)
            self._schedule_screenshots_grid_reflow(0)
            self._schedule_screenshot_game_name_backfill()
            if not light_mode and self._screenshots_global_sort_index() != 0:
                self.apply_screenshots_sorting()
        finally:
            self._steam_screenshots_finish_busy = False
            if hasattr(self, "_maybe_finish_refresh_visual_feedback"):
                self._maybe_finish_refresh_visual_feedback()

    def _collect_screenshot_grid_snapshot(self) -> list[dict]:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return []
        out: list[dict] = []
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if not path:
                continue
            try:
                mtime = float(item.data(_SHOT_MTIME_ROLE) or 0.0)
            except (TypeError, ValueError):
                mtime = 0.0
            out.append(
                {
                    "full_path": path,
                    "mtime": mtime,
                    "game_name": str(item.data(_SHOT_GAME_ROLE) or ""),
                    "source": str(item.data(_SHOT_SOURCE_ROLE) or "steempeg"),
                    "app_id": str(item.data(_SHOT_APP_ID_ROLE) or ""),
                }
            )
        return out

    def _make_screenshot_item(
        self,
        path: str,
        mtime: float,
        game: str,
        *,
        source: str = "steempeg",
        app_id: str = "",
        cell_size: QSize | None = None,
    ) -> QListWidgetItem:
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, path)
        item.setData(_SHOT_MTIME_ROLE, float(mtime))
        item.setData(_SHOT_GAME_ROLE, game)
        item.setData(_SHOT_SOURCE_ROLE, (source or "steempeg").strip().lower() or "steempeg")
        item.setData(_SHOT_APP_ID_ROLE, str(app_id or ""))
        item.setToolTip(path)
        item.setSizeHint(cell_size if cell_size is not None else self._screenshots_cell_qsize())
        return item

    def _apply_screenshot_thumb(
        self, item: QListWidgetItem, thumb_path: str, *, animate: bool = False
    ) -> None:
        if not item or not thumb_path:
            return
        item.setData(_SHOT_THUMB_ROLE, thumb_path)
        grid = getattr(self, "grid_screenshots", None)
        photo = grid.itemWidget(item) if grid is not None else None
        if isinstance(photo, ScreenshotPhoto):
            photo.set_thumbnail(thumb_path, animate=animate)
            return

    def _persist_screenshots_library_snapshot(
        self, folder: str, files: list[dict]
    ) -> None:
        try:
            save_screenshots_library_cache(
                getattr(self, "cache_dir", None),
                folder=folder or "",
                files=files,
            )
        except Exception:
            logging.exception("Failed to save screenshots library snapshot")

    def _stop_screenshot_thumb_backfill(self, *, wait_ms: int = 3000) -> None:
        worker = getattr(self, "_screenshot_thumb_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            if wait_ms > 0:
                worker.wait(int(wait_ms))
        if worker.isRunning():
            # Still busy — leave the handle; finished_batch clears it.
            return
        self._screenshot_thumb_worker = None

    def _schedule_screenshot_thumb_backfill(
        self, entries: list[tuple[str, float]]
    ) -> None:
        cache_dir = getattr(self, "cache_dir", None)
        if not cache_dir or not entries:
            return
        if getattr(self, "_screenshots_scroll_active", False):
            # Scroll in progress — retry after idle debounce fires viewport refresh.
            return
        # Dedupe + keep only paths that still matter (visible / about to show).
        seen: set[str] = set()
        trimmed: list[tuple[str, float]] = []
        for path, mtime in entries:
            key = self._screenshot_path_key(path)
            if not key or key in seen:
                continue
            seen.add(key)
            trimmed.append((path, mtime))
        if not trimmed:
            return
        worker = getattr(self, "_screenshot_thumb_worker", None)
        if worker is not None and worker.isRunning():
            # Don't block the UI waiting on JPEG work — queue for when it exits.
            worker.requestInterruption()
            self._pending_viewport_backfill = trimmed
            return
        self._screenshot_thumb_worker = None
        from steempeg.ui.library.screenshot_thumb_backfill import (
            ScreenshotThumbBackfillWorker,
        )

        new_worker = ScreenshotThumbBackfillWorker(
            trimmed, cache_dir, parent=getattr(self, "ui", None)
        )
        self._screenshot_thumb_worker = new_worker
        new_worker.thumb_ready.connect(self._on_screenshot_thumb_ready)
        new_worker.finished_batch.connect(self._on_screenshot_thumb_backfill_finished)
        new_worker.start()

    def _on_screenshot_thumb_ready(self, file_path: str, thumb_path: str) -> None:
        if getattr(self, "_screenshots_scroll_active", False):
            # Stash path on the item for when scrolling stops; skip pixmap decode.
            index = getattr(self, "_screenshot_items_by_path", None)
            if isinstance(index, dict):
                item = index.get(self._screenshot_path_key(file_path))
                if item is not None:
                    item.setData(_SHOT_THUMB_ROLE, thumb_path)
            return
        self._apply_screenshot_thumb_by_path(file_path, thumb_path, animate=True)

    def _on_screenshot_thumb_backfill_finished(self) -> None:
        self._screenshot_thumb_worker = None
        pending = getattr(self, "_pending_viewport_backfill", None)
        if pending:
            self._pending_viewport_backfill = None
            if not getattr(self, "_screenshots_scroll_active", False):
                self._schedule_screenshot_thumb_backfill(list(pending))

    def _stop_screenshots_cache_prefetch(self) -> None:
        worker = getattr(self, "_screenshots_prefetch_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(1500)
        self._screenshots_prefetch_worker = None

    def _begin_screenshots_session_restore_async(self) -> bool:
        """Parse screenshots JSON off-UI; shelf plants only when Screenshots opens."""
        if getattr(self, "_screenshots_session_painted", False):
            return True
        if getattr(self, "_screenshots_prefetch_payload", None) is not None:
            if str(getattr(self, "_library_panel_mode", "") or "") == "screenshots":
                QTimer.singleShot(0, self._apply_screenshots_session_payload)
            return True
        worker = getattr(self, "_screenshots_prefetch_worker", None)
        if worker is not None and worker.isRunning():
            return True
        cache_dir = getattr(self, "cache_dir", "") or ""
        if not cache_dir:
            return False
        folder = self._screenshots_folder_path()
        from steempeg.ui.library.screenshots_cache_prefetch import (
            ScreenshotsCachePrefetchWorker,
        )

        self._stop_screenshots_cache_prefetch()
        worker = ScreenshotsCachePrefetchWorker(
            cache_dir, folder, parent=getattr(self, "ui", None)
        )
        self._screenshots_prefetch_worker = worker
        worker.finished_ok.connect(self._on_screenshots_cache_prefetch_ok)
        worker.failed.connect(self._on_screenshots_cache_prefetch_failed)
        worker.start()
        logging.info("Screenshots: JSON off-UI (lazy-on-tab-open full shelf)")
        return True

    def _on_screenshots_cache_prefetch_ok(self, payload) -> None:
        self._screenshots_prefetch_worker = None
        on_shots = str(getattr(self, "_library_panel_mode", "") or "") == "screenshots"
        if not isinstance(payload, dict):
            self._screenshots_cache_empty = True
            self._screenshots_prefetch_payload = None
            if on_shots:
                self.refresh_screenshots_library(force=True)
            return
        steempeg_n = len(payload.get("steempeg_rows") or [])
        steam_n = len(payload.get("steam_rows") or [])
        catalog = payload.get("games_catalog")
        if isinstance(catalog, dict) and catalog:
            self._screenshots_games_catalog = catalog
        try:
            self._screenshots_known_count = int(payload.get("known_count") or 0)
        except (TypeError, ValueError):
            self._screenshots_known_count = steempeg_n + steam_n
        if hasattr(self, "_update_library_count_label"):
            try:
                self._update_library_count_label()
            except Exception:
                pass
        if steempeg_n <= 0 and steam_n <= 0:
            self._screenshots_cache_empty = True
            self._screenshots_prefetch_payload = None
            if on_shots:
                logging.info("Screenshots: empty session cache — scanning folders")
                self.refresh_screenshots_library(force=True)
            return
        self._screenshots_cache_empty = False
        self._screenshots_prefetch_payload = payload
        if on_shots:
            QTimer.singleShot(0, self._apply_screenshots_session_payload)

    def _ensure_screenshots_shelf_for_tab(self) -> None:
        """Screenshots tab opened: plant full shelf once, load visible thumbs lazily."""
        if getattr(self, "_screenshots_session_painted", False):
            self._screenshots_viewport_primed = False
            self._schedule_screenshots_viewport_refresh(0)
            self._schedule_screenshots_grid_reflow(0)
            return
        if getattr(self, "_screenshots_prefetch_payload", None) is not None:
            self._apply_screenshots_session_payload()
            return
        worker = getattr(self, "_screenshots_prefetch_worker", None)
        if worker is not None and worker.isRunning():
            return
        if getattr(self, "_screenshots_cache_empty", False):
            self._screenshots_cache_empty = False
            self.refresh_screenshots_library(force=True)
            return
        self._begin_screenshots_session_restore_async()

    def _on_screenshots_cache_prefetch_failed(self, message: str) -> None:
        self._screenshots_prefetch_worker = None
        self._screenshots_cache_empty = True
        self._screenshots_prefetch_payload = None
        logging.warning("Screenshots session prefetch failed: %s", message)
        if str(getattr(self, "_library_panel_mode", "") or "") == "screenshots":
            self.refresh_screenshots_library(force=True)

    def _apply_screenshots_session_payload(self) -> bool:
        """UI-thread paint from off-UI prefetch payload (all placeholders at once)."""
        if getattr(self, "_screenshots_session_painted", False):
            return True
        payload = getattr(self, "_screenshots_prefetch_payload", None)
        if not isinstance(payload, dict):
            return False
        steempeg_rows = list(payload.get("steempeg_rows") or [])
        steam_rows = list(payload.get("steam_rows") or [])
        self._screenshots_prefetch_payload = None
        if not steempeg_rows and not steam_rows:
            self._screenshots_cache_empty = True
            if str(getattr(self, "_library_panel_mode", "") or "") == "screenshots":
                logging.info("Screenshots: empty payload — scanning folders")
                self.refresh_screenshots_library(force=True)
            return True

        folder = self._screenshots_folder_path()
        self._ensure_screenshots_widgets()
        self._stop_steam_screenshots_scan()
        self._stop_screenshot_thumb_backfill()
        self._stop_screenshot_game_name_backfill()
        self._pending_cached_screenshot_thumbs = []
        self._screenshot_thumb_chunk_scheduled = False
        self._screenshot_live_paths = set()
        self._screenshots_viewport_primed = False
        self._screenshots_cache_empty = False
        self._screenshots_unhidden_indices = None
        self._screenshots_filters_were_active = False
        self.grid_screenshots.clear()
        table = getattr(self, "table_screenshots", None)
        if table is not None:
            table.setRowCount(0)
        self._screenshot_items_by_path = {}
        self._screenshot_seen_paths = set()

        catalog = payload.get("games_catalog")
        if isinstance(catalog, dict) and catalog:
            self._screenshots_games_catalog = catalog
        all_rows = steempeg_rows + steam_rows
        self._screenshots_known_count = len(all_rows)
        self._paint_screenshot_rows(all_rows, rebuild_index=False)

        self._screenshots_scanned_folder = folder if steam_rows else None
        if not hasattr(self, "_sort_applied_by_panel"):
            self._sort_applied_by_panel = {}
        if hasattr(self, "combo_sort"):
            self._sort_applied_by_panel["screenshots"] = (
                self._screenshots_global_sort_index()
            )
        self._screenshots_session_painted = True
        if self._screenshots_global_sort_index() != 0:
            self.apply_screenshots_sorting()
        else:
            self._apply_screenshots_filters(refresh_viewport=False)
        from steempeg.ui.library.library_styles import (
            sync_screenshots_vertical_scrollbar,
        )

        sync_screenshots_vertical_scrollbar(self.grid_screenshots)
        self._update_library_count_label()
        logging.info(
            "Screenshots: planted %d total from snapshot (steempeg=%d steam=%d)",
            len(all_rows),
            len(steempeg_rows),
            len(steam_rows),
        )
        on_shots = str(getattr(self, "_library_panel_mode", "") or "") == "screenshots"
        if on_shots:
            self._screenshots_viewport_primed = True
            self._schedule_screenshots_viewport_refresh(0)
            self._schedule_screenshots_grid_reflow(0)
        else:
            self._screenshots_viewport_primed = False
        if steempeg_rows or steam_rows:
            QTimer.singleShot(200, self._schedule_screenshot_game_name_backfill)
        return True

    def _collect_unresolved_screenshot_app_ids(self) -> list[str]:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return []
        missing: set[str] = set()
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            app_id = str(item.data(_SHOT_APP_ID_ROLE) or "").strip()
            if not app_id:
                continue
            game = str(item.data(_SHOT_GAME_ROLE) or "").strip()
            if self._is_screenshot_placeholder_name(game, app_id):
                missing.add(app_id)
        return sorted(missing)

    def _stop_screenshot_game_name_backfill(self) -> None:
        worker = getattr(self, "_screenshot_names_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(1500)
        self._screenshot_names_worker = None

    def _schedule_screenshot_game_name_backfill(self) -> None:
        """Quiet Steam API fill for screenshot app ids missing from games.json."""
        if getattr(self, "_library_panel_mode", "") not in ("screenshots", "clips", "rendered"):
            # Still OK to run when screenshots tab exists after restore.
            pass
        worker = getattr(self, "_screenshot_names_worker", None)
        if worker is not None and worker.isRunning():
            return
        # Don't fight a manual Clips "Refresh game names" job.
        other = getattr(self, "_steam_names_worker", None)
        if other is not None and other.isRunning():
            QTimer.singleShot(1500, self._schedule_screenshot_game_name_backfill)
            return

        app_ids = self._collect_unresolved_screenshot_app_ids()
        if not app_ids:
            return

        from steempeg.ui.library.refresh_workers import SteamNamesRefreshWorker

        worker = SteamNamesRefreshWorker(app_ids, parent=getattr(self, "ui", None))
        self._screenshot_names_worker = worker
        worker.finished_names.connect(self._on_screenshot_game_names_finished)
        worker.failed.connect(self._on_screenshot_game_names_failed)
        worker.start()

    def _on_screenshot_game_names_failed(self, message: str) -> None:
        self._screenshot_names_worker = None
        logging.warning("Screenshot game-name backfill failed: %s", message)

    def _on_screenshot_game_names_finished(self, payload: dict) -> None:
        self._screenshot_names_worker = None
        names = (payload or {}).get("names") or {}
        if not names:
            return
        cache = getattr(self, "game_names_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self.game_names_cache = cache
        for app_id, name in names.items():
            aid = str(app_id)
            label = str(name or "").strip()
            if not aid or not label:
                continue
            cache[aid] = label
        self._invalidate_screenshot_game_lookup_memo()
        if hasattr(self, "save_json_cache"):
            try:
                self.save_json_cache()
            except Exception:
                pass
        updated = self.apply_screenshot_game_names(names)
        updated += self._backfill_steempeg_screenshot_identities()
        if updated and hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

    def apply_screenshot_game_names(self, names: dict) -> int:
        """Apply app_id→name map to screenshot cards + filter selection. Returns rows touched."""
        if not names:
            return 0
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return 0
        normalized = {
            str(aid): str(name).strip()
            for aid, name in names.items()
            if str(aid).strip() and str(name or "").strip()
        }
        if not normalized:
            return 0

        filters = getattr(self, "_screenshots_filter_games", None)
        touched = 0
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            app_id = str(item.data(_SHOT_APP_ID_ROLE) or "").strip()
            new_name = normalized.get(app_id)
            if not new_name:
                continue
            old_name = str(item.data(_SHOT_GAME_ROLE) or "").strip()
            if old_name == new_name:
                # Still refresh live icon if we now have a cache logo.
                photo = grid.itemWidget(item)
                if isinstance(photo, ScreenshotPhoto):
                    resolved_id = app_id or self._screenshot_app_id_for_game_label(
                        old_name or new_name, app_id=app_id
                    )
                    icon = self._screenshot_icon_path_for_app_id(resolved_id)
                    if icon:
                        photo.set_game_icon(icon)
                continue
            item.setData(_SHOT_GAME_ROLE, new_name)
            touched += 1
            if isinstance(filters, set) and old_name in filters:
                filters.discard(old_name)
                filters.add(new_name)
            photo = grid.itemWidget(item)
            if isinstance(photo, ScreenshotPhoto):
                photo.set_title(new_name)
                resolved_id = app_id or self._screenshot_app_id_for_game_label(new_name)
                icon = self._screenshot_icon_path_for_app_id(resolved_id)
                if icon:
                    photo.set_game_icon(icon)

        if touched:
            self._apply_screenshots_filters(refresh_viewport=False)
            menu = getattr(self, "screenshots_filter_menu", None)
            if menu is not None and menu.isVisible() and hasattr(menu, "gather_statistics"):
                menu.gather_statistics(self)
            folder = self._screenshots_folder_path()
            snapshot = self._collect_screenshot_grid_snapshot()
            self._persist_screenshots_library_snapshot(folder, snapshot)
            self._update_library_count_label()
        return touched

    def apply_screenshots_sorting(self):
        grid = getattr(self, "grid_screenshots", None)
        if grid is None or not hasattr(self, "combo_sort"):
            return
        if getattr(self, "_screenshots_sorting", False):
            return
        self._screenshots_sorting = True
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._apply_screenshots_sorting_body(grid)
        finally:
            QApplication.restoreOverrideCursor()
            self._screenshots_sorting = False

    def _apply_screenshots_sorting_body(self, grid: QListWidget) -> None:
        idx = self._screenshots_global_sort_index()

        # Keep a path near the current viewport so mid-library sorts don't jump to top.
        anchor_path = ""
        for item in self._screenshots_visible_items():
            anchor_path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if anchor_path:
                break

        # Drop only live photo widgets (cap ~96) — never walk all rows for this.
        live = getattr(self, "_screenshot_live_paths", None)
        if isinstance(live, set) and live:
            index = getattr(self, "_screenshot_items_by_path", None)
            if not isinstance(index, dict):
                self._rebuild_screenshot_path_index()
                index = getattr(self, "_screenshot_items_by_path", {}) or {}
            for key in list(live):
                item = index.get(key)
                if item is not None:
                    self._dematerialize_screenshot_item(item)
        self._screenshot_live_paths = set()

        n = grid.count()
        payload: list[tuple[QListWidgetItem, str, float, str, str]] = []
        payload_reserve = payload.append
        for i in range(n):
            item = grid.item(i)
            if item is None:
                continue
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            game = str(item.data(_SHOT_GAME_ROLE) or "")
            source = str(item.data(_SHOT_SOURCE_ROLE) or "steempeg")
            try:
                mtime = float(item.data(_SHOT_MTIME_ROLE) or 0.0)
            except (TypeError, ValueError):
                mtime = 0.0
            payload_reserve((item, path, mtime, game, source))

        def game_key(entry: tuple[QListWidgetItem, str, float, str, str]) -> str:
            return (entry[3] or "").lower()

        def date_key(entry: tuple[QListWidgetItem, str, float, str, str]) -> float:
            return float(entry[2] or 0.0)

        def default_key(entry: tuple[QListWidgetItem, str, float, str, str]) -> tuple:
            source_rank = 0 if (entry[4] or "steempeg").strip().lower() != "steam" else 1
            return (source_rank, -date_key(entry))

        if idx in (1, 2):
            payload.sort(key=game_key, reverse=(idx == 2))
        elif idx == 7:
            payload.sort(key=date_key)
        elif idx == 8:
            payload.sort(key=date_key, reverse=True)
        else:
            payload.sort(key=default_key)

        grid.setUpdatesEnabled(False)
        try:
            # takeItem(0) in a loop is O(n²) and freezes multi-k libraries.
            # Taking from the end is O(n); items stay owned by us until re-add.
            for i in range(n - 1, -1, -1):
                grid.takeItem(i)
            for item, _path, _mtime, _game, _source in payload:
                grid.addItem(item)
        finally:
            grid.setUpdatesEnabled(True)

        self._rebuild_screenshot_path_index()
        self._screenshot_seen_paths = set(
            (getattr(self, "_screenshot_items_by_path", None) or {}).keys()
        )
        self._screenshots_unhidden_indices = None
        if not hasattr(self, "_sort_applied_by_panel"):
            self._sort_applied_by_panel = {}
        self._sort_applied_by_panel["screenshots"] = idx
        self._apply_screenshots_filters(refresh_viewport=False)

        if anchor_path:
            key = self._screenshot_path_key(anchor_path)
            anchor_item = (getattr(self, "_screenshot_items_by_path", None) or {}).get(
                key
            )
            if anchor_item is not None and not anchor_item.isHidden():
                # PySide6 on Linux requires QModelIndex; QListWidgetItem is rejected.
                anchor_index = grid.indexFromItem(anchor_item)
                if anchor_index.isValid():
                    grid.scrollTo(
                        anchor_index,
                        QAbstractItemView.ScrollHint.PositionAtCenter,
                    )

        self._schedule_screenshots_viewport_refresh(0)

        self._rebuild_screenshots_table_from_grid()

    def _row_hidden_by_screenshots_filters(
        self, game_name: str, source: str = "steempeg", file_path: str = ""
    ) -> bool:
        games = getattr(self, "_screenshots_filter_games", None)
        folders = getattr(self, "_screenshots_filter_folders", None)
        tags = getattr(self, "_screenshots_filter_tags", None)
        if games is not None:
            raw = (game_name or "Unknown").strip() or "Unknown"
            game, _aid = self._resolve_screenshot_row_identity(
                raw, "", source=source
            )
            label = (game or raw).strip() or "Unknown"
            if label not in games and raw not in games:
                return True
        if folders is not None:
            src = (source or "steempeg").strip().lower() or "steempeg"
            if src not in folders:
                return True
        if tags is not None:
            tag_store = getattr(self, "tag_store", None)
            if tag_store is not None and not tag_store.item_matches_tag_filter(
                "screenshots", file_path, tags
            ):
                return True
        search_q = (
            self._search_query_for_scope("screenshots")
            if hasattr(self, "_search_query_for_scope")
            else ""
        )
        if search_q:
            tag_store = getattr(self, "tag_store", None)
            basename = os.path.basename(file_path) if file_path else ""
            if tag_store is not None:
                if not tag_store.item_matches_search(
                    "screenshots",
                    file_path,
                    search_q,
                    title=game_name,
                    extra_texts=[t for t in (basename, source) if t],
                ):
                    return True
            else:
                low_q = search_q.casefold()
                if (
                    low_q not in (game_name or "").casefold()
                    and low_q not in basename.casefold()
                ):
                    return True
        return False

    def _remap_screenshots_filter_game_names(self) -> None:
        """Keep persisted Games-filter keys in sync with canonical Steam names."""
        games = getattr(self, "_screenshots_filter_games", None)
        if not isinstance(games, set) or not games:
            return
        remapped: set[str] = set()
        changed = False
        for name in games:
            new_name, _aid = self._resolve_screenshot_row_identity(
                name, "", source="steempeg"
            )
            label = (new_name or name).strip() or name
            remapped.add(label)
            if label != name:
                changed = True
        if changed:
            self._screenshots_filter_games = remapped

    def _apply_screenshots_filters(self, *, refresh_viewport: bool = True) -> None:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return
        self._remap_screenshots_filter_game_names()
        games = getattr(self, "_screenshots_filter_games", None)
        folders = getattr(self, "_screenshots_filter_folders", None)
        tags = getattr(self, "_screenshots_filter_tags", None)
        search_q = (
            self._search_query_for_scope("screenshots")
            if hasattr(self, "_search_query_for_scope")
            else ""
        )
        if games is None and folders is None and tags is None and not search_q:
            if getattr(self, "_screenshots_filters_were_active", False):
                grid.setUpdatesEnabled(False)
                try:
                    for i in range(grid.count()):
                        item = grid.item(i)
                        if item is not None and item.isHidden():
                            item.setHidden(False)
                finally:
                    grid.setUpdatesEnabled(True)
                self._screenshots_filters_were_active = False
            self._screenshots_unhidden_indices = None
        else:
            unhidden: list[int] = []
            grid.setUpdatesEnabled(False)
            try:
                for i in range(grid.count()):
                    item = grid.item(i)
                    if item is None:
                        continue
                    game = str(item.data(_SHOT_GAME_ROLE) or "").strip() or "Unknown"
                    source = str(item.data(_SHOT_SOURCE_ROLE) or "steempeg")
                    fpath = str(item.data(Qt.ItemDataRole.UserRole) or "")
                    hidden = self._row_hidden_by_screenshots_filters(game, source, fpath)
                    if item.isHidden() != hidden:
                        item.setHidden(hidden)
                    if not hidden:
                        unhidden.append(i)
            finally:
                grid.setUpdatesEnabled(True)
            self._screenshots_unhidden_indices = unhidden
            self._screenshots_filters_were_active = True
        self._sync_screenshots_table_hidden_from_grid()
        self._update_library_count_label()
        if refresh_viewport:
            self._schedule_screenshots_viewport_refresh(16)

    def show_screenshots_filter_menu(self):
        from steempeg.ui.library.screenshots_filters import ScreenshotsFilterMenu

        if hasattr(self, "screenshots_filter_menu") and self.screenshots_filter_menu:
            self.screenshots_filter_menu.deleteLater()

        self.screenshots_filter_menu = ScreenshotsFilterMenu(self.ui)
        self.screenshots_filter_menu.gather_statistics(self)
        dense = (
            self._filter_menu_density()
            if hasattr(self, "_filter_menu_density")
            else getattr(self, "_ui_density", None)
        )
        if dense is not None and hasattr(self.screenshots_filter_menu, "apply_density"):
            self.screenshots_filter_menu.apply_density(dense)
        self._position_screenshots_filter_menu()
        self.btn_filter_pill.track_filter_popup(self.screenshots_filter_menu)
        self.screenshots_filter_menu.show()
        QTimer.singleShot(0, self._position_screenshots_filter_menu)

    def _position_screenshots_filter_menu(self):
        menu = getattr(self, "screenshots_filter_menu", None)
        if not menu or not hasattr(self, "btn_filter_pill"):
            return
        button_bottom_left = self.btn_filter_pill.mapToGlobal(
            QPoint(0, self.btn_filter_pill.height())
        )
        x_shift = menu.width() - self.btn_filter_pill.width()
        menu_y = button_bottom_left.y() + 5
        menu.move(button_bottom_left.x() - x_shift + 10, menu_y)

        floor_y = self._filter_popup_floor_y(menu_y) if hasattr(self, "_filter_popup_floor_y") else menu_y + 400
        menu.set_content_max_height(max(160, floor_y - menu_y - 8))
