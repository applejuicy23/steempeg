"""Rendered videos shelf: scan, cache, poster backfill, viewport, filters, sorting, selection, context menu, delete."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
from PySide6.QtCore import Qt, QPoint, QTimer, QItemSelection, QItemSelectionModel
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QListWidgetItem, QMenu, QTableWidgetItem
from steempeg.core.games import game_icon_cache_path
from steempeg.core.rendered_media import (
    extract_poster_frame,
    parse_app_id_from_clip_folder,
    parse_app_id_from_name,
    rendered_library_title,
)
from steempeg.library.rendered_scan import ScannedRenderedFile
from steempeg.library.rendered_library_cache import (
    files_from_rendered_library_cache,
    save_rendered_library_cache,
)
from steempeg.ui.library.rendered_poster_backfill import RenderedPosterBackfillWorker
from steempeg.ui.library.rendered_scan_worker import RenderedScanWorker
from steempeg.ui.library.filters import clip_folder_sort_key
from steempeg.ui.library.grid_view import ClipCard
from steempeg.ui.message_dialog import (
    steempeg_confirm_delete,
    steempeg_information,
    steempeg_warning,
)
from steempeg.ui.library.rendered_constants import (
    RENDERED_VIDEO_EXTS,
    _FOLDER_SORT_INDICES,
    _HEALTH_SORT_INDICES,
    _RENDERED_GAME_FILTER_ROLE,
    _RENDERED_ICON_ROLE,
    _RENDERED_IDLE_FILL_CHUNK,
    _RENDERED_IDLE_FILL_GAP_MS,
    _RENDERED_IDLE_FILL_START_MS,
    _RENDERED_SCROLL_IDLE_MS,
    _RENDERED_THUMB_ROLE,
    _RENDERED_TYPE_FILTER_ROLE,
    _RENDERED_VIEWPORT_CHUNK,
    _RENDERED_VIEWPORT_GAP_MS,
    _RENDERED_VIEWPORT_OVERSCAN_PX,
)


class RenderedVideosMixin:
    """Mixin slice extracted from ``steempeg.ui.library.rendered_library.RenderedLibraryMixin``."""

    def _screenshots_folder_path(self) -> str:
        try:
            from steempeg.ui.settings_prefs import resolve_screenshots_folder

            settings = {}
            if hasattr(self, "load_user_settings"):
                settings = self.load_user_settings() or {}
            return resolve_screenshots_folder(settings)
        except Exception:
            from steempeg.infra.paths import get_save_directory

            return os.path.join(get_save_directory(), "Screenshots")

    def _seed_rendered_icons_cache(self) -> dict[str, str]:
        """Reuse game icons already fetched during the Clips Manager scan."""
        seeded: dict[str, str] = {}
        app_ids: set[str] = set()
        if hasattr(self, "_collect_library_app_ids"):
            app_ids.update(str(a) for a in self._collect_library_app_ids())
        if hasattr(self, "game_icons_cache"):
            app_ids.update(str(a) for a in self.game_icons_cache)
        for app_id in app_ids:
            path = game_icon_cache_path(self.cache_dir, app_id)
            if os.path.isfile(path) and os.path.getsize(path) > 100:
                seeded[app_id] = path
        return seeded

    def _collect_rendered_scan_roots(self) -> list[str]:
        roots: list[str] = []
        dest = (getattr(self, "custom_destination", "") or "").strip()
        if dest and os.path.isdir(dest):
            roots.append(os.path.normpath(dest))
        if hasattr(self, "get_save_directory"):
            default = os.path.join(self.get_save_directory(), "rendered_videos")
            if os.path.isdir(default):
                norm = os.path.normpath(default)
                if norm not in roots:
                    roots.append(norm)
        return roots

    def _stop_rendered_scan(self):
        worker = getattr(self, "_rendered_scan_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(5000)
        self._rendered_scan_worker = None

    def _stop_rendered_poster_backfill(self):
        worker = getattr(self, "_rendered_poster_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(3000)
        self._rendered_poster_worker = None

    def _finish_startup_library_scan_status(self, *, text: str = "Ready", state: str = "ready") -> None:
        """Drop startup scan flags; preload render history before the final Ready."""
        self._rendered_scan_active = False
        if hasattr(self, "_maybe_finish_refresh_visual_feedback"):
            self._maybe_finish_refresh_visual_feedback()
        was_startup = bool(getattr(self, "_startup_library_scan_active", False))
        if was_startup:
            self._startup_library_scan_active = False
        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if not hasattr(self, "update_status_indicator"):
            return
        # After clips+rendered, warm history in RAM off the UI thread.
        if was_startup and state == "ready" and hasattr(self, "preload_render_history"):
            self.preload_render_history(announce=True)
            return
        if was_startup or self._library_scan_status_active("rendered"):
            self.update_status_indicator(text, state)

    def _remove_rendered_paths_from_ui(self, paths) -> int:
        """Drop deleted rendered files from rows/table/grid without rebuilding surviving cards."""
        norm_keys = {
            os.path.normcase(os.path.normpath(p)) for p in (paths or []) if p
        }
        if not norm_keys or not hasattr(self, "table_rendered"):
            return 0

        if (
            hasattr(self, "_media_path_is_in_use")
            and any(self._media_path_is_in_use(p) for p in paths if p)
            and hasattr(self, "close_current_clip")
        ):
            self.close_current_clip()

        table = self.table_rendered
        rows_to_remove: list[int] = []
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.ItemDataRole.UserRole)
            if path and os.path.normcase(os.path.normpath(str(path))) in norm_keys:
                rows_to_remove.append(row)
        if not rows_to_remove:
            return 0

        rows = getattr(self, "_library_rendered_rows", None)
        if rows is not None:
            self._library_rendered_rows = [
                r
                for r in rows
                if os.path.normcase(os.path.normpath(r.full_path)) not in norm_keys
            ]

        saved_sel = getattr(self, "_saved_rendered_selection_path", "") or ""
        if saved_sel and os.path.normcase(os.path.normpath(saved_sel)) in norm_keys:
            self._saved_rendered_selection_path = ""

        table.setUpdatesEnabled(False)
        try:
            for row in reversed(rows_to_remove):
                table.removeRow(row)
        finally:
            table.setUpdatesEnabled(True)

        self._rendered_grid_anchor_index = -1

        grid = getattr(self, "grid_rendered", None)
        if grid is not None:
            row_by_key: dict[str, int] = {}
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if item is None:
                    continue
                path = item.data(Qt.ItemDataRole.UserRole)
                if path:
                    row_by_key[os.path.normcase(os.path.normpath(str(path)))] = row

            grid.setUpdatesEnabled(False)
            was_blocked = grid.blockSignals(True)
            try:
                for i in range(grid.count() - 1, -1, -1):
                    gitem = grid.item(i)
                    if gitem is None:
                        continue
                    gpath = gitem.data(Qt.ItemDataRole.UserRole + 1)
                    gkey = (
                        os.path.normcase(os.path.normpath(str(gpath)))
                        if gpath
                        else ""
                    )
                    card = grid.itemWidget(gitem)
                    if gkey in norm_keys:
                        if card is not None:
                            grid.removeItemWidget(gitem)
                            card.deleteLater()
                        grid.takeItem(i)
                    elif gkey in row_by_key:
                        new_row = row_by_key[gkey]
                        gitem.setData(Qt.ItemDataRole.UserRole, new_row)
                        if card is not None and hasattr(card, "row_idx"):
                            card.row_idx = new_row
            finally:
                grid.blockSignals(was_blocked)
                grid.setUpdatesEnabled(True)

            if hasattr(self, "sync_clip_card_edge_roles"):
                QTimer.singleShot(0, self.sync_clip_card_edge_roles)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        return len(rows_to_remove)

    def light_refresh_rendered_library(self) -> None:
        """Quickly sync new/removed rendered files and missing posters without clearing filters."""
        self._ensure_rendered_widgets()
        if not hasattr(self, "table_rendered"):
            return
        if getattr(self, "_rendered_scan_active", False):
            return
        worker = getattr(self, "_rendered_scan_worker", None)
        if worker is not None and worker.isRunning():
            return
        if not getattr(self, "_refresh_visual_active", False) and hasattr(
            self, "_begin_refresh_visual_feedback"
        ):
            self._begin_refresh_visual_feedback(light=True)

        rows = list(getattr(self, "_library_rendered_rows", None) or [])
        missing = [
            r.full_path
            for r in rows
            if getattr(r, "full_path", "") and not os.path.isfile(r.full_path)
        ]
        pruned = self._remove_rendered_paths_from_ui(missing) if missing else 0

        roots = self._collect_rendered_scan_roots()
        if not roots:
            if pruned:
                if hasattr(self, "_apply_rendered_filters"):
                    self._apply_rendered_filters()
                self._persist_rendered_library_snapshot()
                self._update_library_count_label()
            return

        known = {
            os.path.normcase(os.path.normpath(r.full_path))
            for r in (getattr(self, "_library_rendered_rows", None) or [])
            if getattr(r, "full_path", "")
        }
        self._rendered_output_meta_index = self._build_rendered_output_meta_index()
        self.table_rendered.setSortingEnabled(False)
        self._rendered_scan_active = True
        self._rendered_scan_append_new_only = True
        self._rendered_light_pruned = pruned
        self._rendered_scan_generation = getattr(self, "_rendered_scan_generation", 0) + 1
        generation = self._rendered_scan_generation

        new_worker = RenderedScanWorker(
            roots,
            self._rendered_output_meta_index,
            self.cache_dir,
            self.game_names_cache,
            icons_cache=self._seed_rendered_icons_cache(),
            friendly_repeats=self._friendly_repeat_render_titles(),
            known_paths=known,
            parent=getattr(self, "ui", None),
        )
        self._rendered_scan_worker = new_worker
        new_worker.discovering.connect(
            lambda total: self._on_rendered_scan_discovering(total, generation)
        )
        new_worker.file_ready.connect(
            lambda row, index, total: self._on_rendered_file_ready(row, index, total, generation)
        )
        new_worker.finished_scan.connect(
            lambda stats: self._on_rendered_scan_finished(stats, generation)
        )
        new_worker.scan_error.connect(
            lambda msg: self._on_rendered_scan_error(msg, generation)
        )
        new_worker.start()

    def scan_rendered_outputs(self):
        self._ensure_rendered_widgets()
        if not hasattr(self, "table_rendered"):
            if getattr(self, "_startup_library_scan_active", False):
                self._finish_startup_library_scan_status()
            return

        self._stop_rendered_scan()
        self._stop_rendered_poster_backfill()
        self._rendered_scan_append_new_only = False
        self._rendered_light_pruned = 0
        self._saved_rendered_selection_path = ""
        self._clear_rendered_selection_visual()

        self.table_rendered.setSortingEnabled(False)
        self.table_rendered.setRowCount(0)
        if hasattr(self, "grid_rendered"):
            self._rendered_grid_anchor_index = -1
            self.grid_rendered.clear()
        self._library_rendered_rows = []

        self._sync_library_scrollbars(force_hide=True)

        roots = self._collect_rendered_scan_roots()
        if not roots:
            self._finish_startup_library_scan_status()
            self._update_library_count_label()
            QTimer.singleShot(0, self._sync_library_scrollbars)
            return

        self._rendered_scan_active = True
        self._rendered_output_meta_index = self._build_rendered_output_meta_index()
        self._rendered_scan_generation = getattr(self, "_rendered_scan_generation", 0) + 1
        generation = self._rendered_scan_generation

        self._update_library_count_label()
        if hasattr(self, "update_status_indicator") and self._library_scan_status_active("rendered"):
            self.update_status_indicator("Searching rendered files…", "busy", scan_phase="search")

        worker = RenderedScanWorker(
            roots,
            self._rendered_output_meta_index,
            self.cache_dir,
            self.game_names_cache,
            icons_cache=self._seed_rendered_icons_cache(),
            friendly_repeats=self._friendly_repeat_render_titles(),
            parent=getattr(self, "ui", None),
        )
        self._rendered_scan_worker = worker
        worker.discovering.connect(
            lambda total: self._on_rendered_scan_discovering(total, generation)
        )
        worker.file_ready.connect(
            lambda row, index, total: self._on_rendered_file_ready(row, index, total, generation)
        )
        worker.finished_scan.connect(
            lambda stats: self._on_rendered_scan_finished(stats, generation)
        )
        worker.scan_error.connect(
            lambda msg: self._on_rendered_scan_error(msg, generation)
        )
        worker.start()

    def _on_rendered_scan_discovering(self, total: int, generation: int) -> None:
        if generation != getattr(self, "_rendered_scan_generation", 0):
            return
        if not hasattr(self, "update_status_indicator"):
            return
        if getattr(self, "_rendered_scan_append_new_only", False):
            if total <= 0:
                return
            if self._library_scan_status_active("rendered"):
                self.update_status_indicator(
                    f"Found {total} new rendered file(s)",
                    "busy",
                    scan_phase="search",
                )
            return
        if not self._library_scan_status_active("rendered"):
            return
        if total <= 0:
            self.update_status_indicator("Searching rendered files…", "busy", scan_phase="search")
        else:
            self.update_status_indicator(f"Found {total} files", "busy", scan_phase="search")

    def _on_rendered_file_ready(
        self, row: ScannedRenderedFile, index: int, total: int, generation: int
    ) -> None:
        if generation != getattr(self, "_rendered_scan_generation", 0):
            return
        self._library_rendered_rows.append(row)
        table_row = self._insert_rendered_file_row(row)
        if table_row >= 0:
            self._append_rendered_grid_card_for_row(table_row)
        label = row.display_title.strip() or os.path.basename(row.full_path)
        pct = int(100 * index / total) if total else 0
        if row.source_clip_name:
            status_line = f"Loading {index}/{total} — {label} · {row.source_clip_name} ({pct}%)"
        else:
            status_line = f"Loading {index}/{total} — {label} ({pct}%)"
        if hasattr(self, "update_status_indicator") and self._library_scan_status_active("rendered"):
            self.update_status_indicator(
                status_line,
                "busy",
                scan_phase="loading",
            )
        if hasattr(self, "_seed_rendered_health_cache_row"):
            self._seed_rendered_health_cache_row(row)
        self._update_library_count_label()

    def _on_rendered_scan_finished(self, stats, generation: int) -> None:
        if generation != getattr(self, "_rendered_scan_generation", 0):
            return

        append_only = bool(getattr(self, "_rendered_scan_append_new_only", False))
        pruned = int(getattr(self, "_rendered_light_pruned", 0) or 0)
        self._rendered_scan_append_new_only = False
        self._rendered_light_pruned = 0

        worker = getattr(self, "_rendered_scan_worker", None)
        if worker is not None:
            for app_id, name in worker.game_names_cache.items():
                if app_id not in self.game_names_cache:
                    self.game_names_cache[app_id] = name
            if worker.game_names_cache:
                self.save_json_cache()
        self._rendered_scan_worker = None

        if hasattr(self, "table_rendered"):
            self.table_rendered.setSortingEnabled(True)
            self.table_rendered.horizontalHeader().setSectionsClickable(False)
        changed = (
            not append_only
            or int(getattr(stats, "file_count", 0) or 0) > 0
            or pruned > 0
        )
        if changed:
            if hasattr(self, "apply_rendered_sorting"):
                self.apply_rendered_sorting()
            else:
                self._sync_rendered_grid_from_table()
            if hasattr(self, "_apply_rendered_filters"):
                self._apply_rendered_filters()
            self._persist_rendered_library_snapshot()
        self._schedule_rendered_viewport_refresh(0)
        self._schedule_rendered_poster_backfill()
        self._update_library_count_label()

        self._finish_startup_library_scan_status()

        if hasattr(self, "_save_rendered_health_cache") and getattr(
            self, "_rendered_health_cache_dirty", 0
        ):
            self._save_rendered_health_cache()
            self._rendered_health_cache_dirty = 0

        QTimer.singleShot(0, self._sync_library_scrollbars)

        if (
            getattr(self, "_library_panel_mode", "") == "rendered"
            and hasattr(self, "table_rendered")
            and self.table_rendered.selectionModel() is not None
            and not self.table_rendered.selectionModel().selectedRows()
            and getattr(self, "_rendered_media_path", None)
            and hasattr(self, "_highlight_rendered_path")
        ):
            self._highlight_rendered_path(self._rendered_media_path)

        logging.info(
            "Rendered scan: roots=%s files=%d append_only=%s pruned=%d",
            stats.scan_roots,
            stats.file_count,
            append_only,
            pruned,
        )

    def _persist_rendered_library_snapshot(self) -> None:
        """Write the current Rendered list for Skip startup restores."""
        try:
            save_rendered_library_cache(
                getattr(self, "cache_dir", None),
                scan_roots=self._collect_rendered_scan_roots()
                if hasattr(self, "_collect_rendered_scan_roots")
                else [],
                files=list(getattr(self, "_library_rendered_rows", None) or []),
            )
        except Exception:
            logging.exception("Failed to save rendered library snapshot")

    def restore_rendered_from_session_cache(self) -> bool:
        """Skip startup: paint last Rendered session JSON — no export-folder walk."""
        files = files_from_rendered_library_cache(
            getattr(self, "cache_dir", None),
            require_exists=False,
        )
        if not files:
            return False

        self._ensure_rendered_widgets()
        if not hasattr(self, "table_rendered"):
            return False

        self._stop_rendered_scan()
        self._stop_rendered_poster_backfill()
        self._saved_rendered_selection_path = ""
        self._clear_rendered_selection_visual()
        self._pending_rendered_restore_files = []
        self._rendered_restore_chunk_scheduled = False

        self.table_rendered.setSortingEnabled(False)
        self.table_rendered.setRowCount(0)
        if hasattr(self, "grid_rendered"):
            self._rendered_grid_anchor_index = -1
            self.grid_rendered.clear()

        self._library_rendered_rows = list(files)
        self._rendered_scan_generation = getattr(self, "_rendered_scan_generation", 0) + 1
        self._rendered_scan_active = False

        table = self.table_rendered
        grid = getattr(self, "grid_rendered", None)
        table.setUpdatesEnabled(False)
        if grid is not None:
            grid.setUpdatesEnabled(False)

        def _pump_splash() -> None:
            # Opening stage: paced fast frame (not a naked advance — that stutters).
            try:
                from steempeg.ui.launch_splash import launch_splash_pump

                launch_splash_pump()
                return
            except Exception:
                pass
            fn = getattr(self, "_launch_splash_keepalive", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass

        try:
            for i, row in enumerate(files):
                table_row = self._insert_rendered_file_row(row)
                if table_row >= 0:
                    self._append_rendered_grid_card_for_row(table_row)
                if hasattr(self, "_seed_rendered_health_cache_row"):
                    self._seed_rendered_health_cache_row(row)
                # Placeholders are cheap — still yield so Opening spinner stays fluid.
                if i and i % 12 == 0:
                    _pump_splash()
        finally:
            table.setUpdatesEnabled(True)
            if grid is not None:
                grid.setUpdatesEnabled(True)

        table.setSortingEnabled(True)
        table.horizontalHeader().setSectionsClickable(False)
        if hasattr(self, "apply_rendered_sorting"):
            self.apply_rendered_sorting()
        else:
            self._sync_rendered_grid_from_table()
            self._schedule_rendered_viewport_refresh(0)
            self._schedule_rendered_idle_fill(delay_ms=_RENDERED_IDLE_FILL_START_MS)

        self._update_library_count_label()
        logging.info("Skip: painted %d rendered files from session snapshot", len(files))
        if not hasattr(self, "_sort_applied_by_panel"):
            self._sort_applied_by_panel = {}
        if hasattr(self, "combo_sort"):
            self._sort_applied_by_panel["rendered"] = int(self.combo_sort.currentIndex())
        # Quiet poster top-up later (may touch export paths).
        QTimer.singleShot(900, self._schedule_rendered_poster_backfill)
        QTimer.singleShot(0, self._sync_library_scrollbars)
        return True

    def _on_rendered_scan_error(self, message: str, generation: int) -> None:
        if generation != getattr(self, "_rendered_scan_generation", 0):
            return
        if getattr(getattr(self, "_startup_measurement", None), "result", True) is None:
            self._startup_metrics_failed = True
        self._rendered_scan_append_new_only = False
        self._rendered_light_pruned = 0
        self._rendered_scan_worker = None
        if hasattr(self, "table_rendered"):
            self.table_rendered.setSortingEnabled(True)
            self.table_rendered.horizontalHeader().setSectionsClickable(False)
        logging.error("Rendered scan failed: %s", message)
        self._finish_startup_library_scan_status(text="Scan error", state="error")
        QTimer.singleShot(0, self._sync_library_scrollbars)

    def _insert_rendered_file_row(self, scanned: ScannedRenderedFile) -> int:
        if not hasattr(self, "table_rendered"):
            return -1

        app_id = parse_app_id_from_name(os.path.basename(scanned.full_path))
        if not app_id and scanned.source_clip_name:
            app_id = parse_app_id_from_clip_folder(scanned.source_clip_name)
        icon_path = self._game_icon_path_for_rendered(app_id, scanned.icon_path)
        list_icon = QIcon()
        if icon_path and os.path.isfile(icon_path):
            from steempeg.ui.icon_shape import shaped_game_icon

            pix = QPixmap(icon_path)
            if not pix.isNull():
                list_icon = shaped_game_icon(pix)
        if list_icon.isNull() and not scanned.is_unknown:
            if app_id:
                synced = self._seed_rendered_icons_cache()
                if app_id in synced:
                    icon_path = synced[app_id]
                    from steempeg.ui.icon_shape import shaped_game_icon

                    pix = QPixmap(icon_path)
                    if not pix.isNull():
                        list_icon = shaped_game_icon(pix)
        if scanned.is_unknown:
            from steempeg.infra.paths import get_resource_path
            from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon

            unknown_icon = get_resource_path("unknown_icon.png")
            if os.path.isfile(unknown_icon):
                pix = QPixmap(unknown_icon)
                if not pix.isNull():
                    list_icon = shaped_game_icon(pix, ICON_SHAPE_CIRCLE)

        row = self.table_rendered.rowCount()
        self.table_rendered.insertRow(row)
        name_item = QTableWidgetItem(list_icon, f"   {scanned.display_title}")
        name_item.setData(Qt.ItemDataRole.UserRole, scanned.full_path)
        name_item.setData(_RENDERED_GAME_FILTER_ROLE, scanned.game_filter_name)
        # Prefer an existing poster cache hit — Progressive quiet hydrate used to
        # leave _RENDERED_THUMB_ROLE empty and never schedule ffmpeg backfill.
        thumb_seed = ""
        cache_dir = getattr(self, "cache_dir", None)
        if cache_dir and scanned.full_path:
            try:
                from steempeg.core.rendered_media import find_rendered_poster

                thumb_seed = find_rendered_poster(scanned.full_path, cache_dir)
            except Exception:
                pass
        name_item.setData(_RENDERED_THUMB_ROLE, thumb_seed)
        name_item.setData(_RENDERED_ICON_ROLE, icon_path or "")
        name_item.setToolTip(scanned.full_path)
        self.table_rendered.setItem(row, 0, name_item)

        type_item = QTableWidgetItem(f"🎬 {scanned.type_label}")
        type_item.setData(_RENDERED_TYPE_FILTER_ROLE, scanned.type_label)
        type_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        self.table_rendered.setItem(row, 1, type_item)

        date_item = QTableWidgetItem(f"{scanned.date_str}\n{scanned.time_str}")
        date_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        try:
            date_item.setData(Qt.ItemDataRole.UserRole, float(scanned.file_mtime))
        except (TypeError, ValueError):
            pass
        self.table_rendered.setItem(row, 2, date_item)

        size_item = QTableWidgetItem(scanned.size_str)
        size_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter)
        self.table_rendered.setItem(row, 3, size_item)

        if self._row_hidden_by_rendered_filters(scanned.game_filter_name, scanned.type_label):
            self.table_rendered.setRowHidden(row, True)
        return row

    def _schedule_rendered_poster_backfill(self, *, force: bool = False) -> None:
        if not hasattr(self, "table_rendered") or not hasattr(self, "cache_dir"):
            return

        missing: list[str] = []
        for row in range(self.table_rendered.rowCount()):
            name_item = self.table_rendered.item(row, 0)
            if not name_item:
                continue
            file_path = name_item.data(Qt.ItemDataRole.UserRole)
            if not file_path:
                continue
            ext = os.path.splitext(file_path)[1].lower()
            if ext not in RENDERED_VIDEO_EXTS:
                continue
            if name_item.data(_RENDERED_THUMB_ROLE):
                continue
            missing.append(file_path)

        if not missing:
            return

        self._stop_rendered_poster_backfill()
        self._rendered_poster_worker = RenderedPosterBackfillWorker(
            missing, self.cache_dir, getattr(self, "ui", None)
        )
        self._rendered_poster_worker.poster_ready.connect(self._on_rendered_poster_ready)
        self._rendered_poster_worker.finished_batch.connect(self._on_rendered_poster_batch_done)
        self._rendered_poster_worker.start()

    def _on_rendered_poster_ready(self, file_path: str, thumb_path: str) -> None:
        if not hasattr(self, "table_rendered"):
            return
        # While the user is flinging the shelf, only stash the path on the table —
        # card decode waits until scroll idle / materialize.
        if getattr(self, "_rendered_scroll_active", False):
            norm = os.path.normpath(file_path)
            for row in range(self.table_rendered.rowCount()):
                name_item = self.table_rendered.item(row, 0)
                if not name_item:
                    continue
                item_path = name_item.data(Qt.ItemDataRole.UserRole)
                if item_path and os.path.normpath(item_path) == norm:
                    name_item.setData(_RENDERED_THUMB_ROLE, thumb_path)
                    break
            return
        norm = os.path.normpath(file_path)
        for row in range(self.table_rendered.rowCount()):
            name_item = self.table_rendered.item(row, 0)
            if not name_item:
                continue
            item_path = name_item.data(Qt.ItemDataRole.UserRole)
            if not item_path or os.path.normpath(item_path) != norm:
                continue
            name_item.setData(_RENDERED_THUMB_ROLE, thumb_path)
            if hasattr(self, "grid_rendered"):
                for i in range(self.grid_rendered.count()):
                    grid_item = self.grid_rendered.item(i)
                    if grid_item is None:
                        continue
                    if grid_item.data(Qt.ItemDataRole.UserRole + 1) != item_path:
                        continue
                    card = self.grid_rendered.itemWidget(grid_item)
                    if card is not None and hasattr(card, "set_thumbnail"):
                        card.set_thumbnail(thumb_path)
                    break
            break

    def _on_rendered_poster_batch_done(self) -> None:
        self._rendered_poster_worker = None

    def _append_rendered_grid_card_for_row(self, row: int) -> None:
        """Plant a size-hint placeholder; ClipCard waits for viewport / idle fill."""
        if not hasattr(self, "grid_rendered") or not hasattr(self, "table_rendered"):
            return
        name_item = self.table_rendered.item(row, 0)
        if not name_item:
            return

        file_path = name_item.data(Qt.ItemDataRole.UserRole)
        item = QListWidgetItem(self.grid_rendered)
        from steempeg.ui.library.card_sizes import card_cell_size

        item.setSizeHint(card_cell_size(getattr(self, "_rendered_card_size", None)))
        item.setData(Qt.ItemDataRole.UserRole, row)
        item.setData(Qt.ItemDataRole.UserRole + 1, file_path)
        if self.table_rendered.isRowHidden(row):
            item.setHidden(True)
        # Eager materialize only when lazy mode is off (legacy / tests).
        if not getattr(self, "_rendered_viewport_lazy", True):
            self._materialize_rendered_grid_item(item)

    def _materialize_rendered_grid_item(self, item: QListWidgetItem | None) -> ClipCard | None:
        """Build / attach a ClipCard for an existing rendered grid placeholder."""
        if item is None or not hasattr(self, "grid_rendered") or not hasattr(self, "table_rendered"):
            return None
        existing = self.grid_rendered.itemWidget(item)
        if isinstance(existing, ClipCard):
            return existing
        try:
            row = int(item.data(Qt.ItemDataRole.UserRole))
        except (TypeError, ValueError):
            return None
        name_item = self.table_rendered.item(row, 0)
        type_item = self.table_rendered.item(row, 1)
        date_item = self.table_rendered.item(row, 2)
        size_item = self.table_rendered.item(row, 3)
        if not name_item:
            return None

        display_title = name_item.text().strip()
        date_str = date_item.text() if date_item else ""
        size_str = size_item.text() if size_item else ""
        file_path = name_item.data(Qt.ItemDataRole.UserRole)
        thumb_path = name_item.data(_RENDERED_THUMB_ROLE) or ""
        icon_path = name_item.data(_RENDERED_ICON_ROLE) or ""
        badge = type_item.text().replace("🎬 ", "").strip() if type_item else "FILE"
        is_unknown = (name_item.data(_RENDERED_GAME_FILTER_ROLE) or "Unknown") == "Unknown"

        if is_unknown:
            from steempeg.infra.paths import get_resource_path

            unknown_icon = get_resource_path("unknown_icon.png")
            if os.path.isfile(unknown_icon):
                icon_path = unknown_icon

        footer = f"Unknown • {size_str}" if is_unknown else f"{date_str} • {size_str}"

        from steempeg.ui.library.card_sizes import card_cell_size

        item.setSizeHint(card_cell_size(getattr(self, "_rendered_card_size", None)))
        item.setData(Qt.ItemDataRole.UserRole + 1, file_path)

        card = ClipCard(
            display_title,
            footer,
            badge,
            thumb_path,
            icon_path,
            row,
            health_color=None,
            round_icon=is_unknown,
            on_left_click=lambda ev, grid_item=item: self._defer_rendered_grid_select_item(
                grid_item, ev
            ),
            on_right_click=lambda ev, grid_item=item: self._handle_rendered_grid_card_context_menu(grid_item, ev),
            on_hover_preview_enter=(
                (lambda card, p=file_path: self._card_hover_preview_controller().on_card_enter(card, p))
                if file_path
                and os.path.splitext(file_path)[1].lower() in RENDERED_VIDEO_EXTS
                and hasattr(self, "_card_hover_preview_controller")
                else None
            ),
            on_hover_preview_leave=(
                (lambda card: self._card_hover_preview_controller().on_card_leave(card))
                if file_path
                and os.path.splitext(file_path)[1].lower() in RENDERED_VIDEO_EXTS
                and hasattr(self, "_card_hover_preview_controller")
                else None
            ),
            card_size=getattr(self, "_rendered_card_size", None),
            info_tip=f"{display_title}\n{footer}".strip(),
            tags=(
                self.item_tag_badges("rendered", file_path)
                if hasattr(self, "item_tag_badges")
                else ()
            ),
            note=(
                self.item_note_text("rendered", file_path)
                if hasattr(self, "item_note_text")
                else ""
            ),
        )
        self.grid_rendered.setItemWidget(item, card)
        if getattr(self, "_library_panel_mode", "clips") == "rendered":
            card.set_selected(bool(item.isSelected()))
        if self.table_rendered.isRowHidden(row):
            item.setHidden(True)
        return card

    def _ensure_rendered_viewport_lazy_hooks(self) -> None:
        grid = getattr(self, "grid_rendered", None)
        if grid is None or getattr(self, "_rendered_viewport_hooks_installed", False):
            return
        idle = QTimer(grid)
        idle.setSingleShot(True)
        idle.setInterval(_RENDERED_SCROLL_IDLE_MS)
        idle.timeout.connect(self._rendered_on_scroll_idle)
        self._rendered_viewport_timer = idle
        self._rendered_scroll_active = False
        bar = grid.verticalScrollBar()
        if bar is not None:
            bar.valueChanged.connect(self._on_rendered_scroll)
            bar.rangeChanged.connect(self._on_rendered_scroll_range)
        self._rendered_viewport_hooks_installed = True

    def _on_rendered_scroll(self, *_args) -> None:
        if hasattr(self, "stop_clip_card_hover_preview"):
            self.stop_clip_card_hover_preview()
        if not getattr(self, "_rendered_viewport_lazy", True):
            return
        self._rendered_scroll_active = True
        self._stop_rendered_idle_fill()
        timer = getattr(self, "_rendered_viewport_timer", None)
        if timer is not None:
            timer.start()

    def _on_rendered_scroll_range(self, *_args) -> None:
        if not getattr(self, "_rendered_viewport_lazy", True):
            return
        self._schedule_rendered_viewport_refresh(50)

    def _rendered_on_scroll_idle(self) -> None:
        self._rendered_scroll_active = False
        self._rendered_refresh_viewport()
        self._schedule_rendered_idle_fill(delay_ms=_RENDERED_IDLE_FILL_START_MS)

    def _stop_rendered_idle_fill(self) -> None:
        timer = getattr(self, "_rendered_idle_fill_timer", None)
        if timer is not None:
            timer.stop()

    def _schedule_rendered_idle_fill(self, delay_ms: int | None = None) -> None:
        if not getattr(self, "_rendered_viewport_lazy", True):
            return
        if getattr(self, "_rendered_scroll_active", False):
            return
        delay = (
            _RENDERED_IDLE_FILL_GAP_MS if delay_ms is None else max(0, int(delay_ms))
        )
        timer = getattr(self, "_rendered_idle_fill_timer", None)
        if timer is None:
            grid = getattr(self, "grid_rendered", None)
            if grid is None:
                return
            timer = QTimer(grid)
            timer.setSingleShot(True)
            timer.timeout.connect(self._rendered_idle_fill_tick)
            self._rendered_idle_fill_timer = timer
        timer.start(delay)

    def _rendered_idle_fill_tick(self) -> None:
        if not getattr(self, "_rendered_viewport_lazy", True):
            return
        if getattr(self, "_rendered_scroll_active", False):
            return
        grid = getattr(self, "grid_rendered", None)
        if grid is None:
            return
        filled = 0
        for i in range(grid.count()):
            if filled >= _RENDERED_IDLE_FILL_CHUNK:
                break
            item = grid.item(i)
            if item is None or item.isHidden():
                continue
            if grid.itemWidget(item) is not None:
                continue
            self._materialize_rendered_grid_item(item)
            filled += 1
        if filled:
            self._schedule_rendered_idle_fill(delay_ms=_RENDERED_IDLE_FILL_GAP_MS)

    def _schedule_rendered_viewport_refresh(self, delay_ms: int = 0) -> None:
        if not getattr(self, "_rendered_viewport_lazy", True):
            return
        timer = getattr(self, "_rendered_viewport_timer", None)
        if timer is None:
            QTimer.singleShot(max(0, int(delay_ms)), self._rendered_refresh_viewport)
            return
        if delay_ms <= 0:
            timer.start(1)
        else:
            timer.start(int(delay_ms))

    def _rendered_visible_items(self) -> list[QListWidgetItem]:
        grid = getattr(self, "grid_rendered", None)
        if grid is None:
            return []
        vp = grid.viewport()
        if vp is None:
            return []
        area = vp.rect().adjusted(
            0, -_RENDERED_VIEWPORT_OVERSCAN_PX, 0, _RENDERED_VIEWPORT_OVERSCAN_PX
        )
        out: list[QListWidgetItem] = []
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None or item.isHidden():
                continue
            idx = grid.indexFromItem(item)
            if not idx.isValid():
                continue
            if area.intersects(grid.visualRect(idx)):
                out.append(item)
        if grid.count() <= 0:
            return out
        from steempeg.ui.library.card_sizes import card_cell_size

        cell = card_cell_size(getattr(self, "_rendered_card_size", None))
        cols = max(1, int(vp.width() // max(1, cell.width() + int(grid.spacing()))))
        vp_h = max(1, int(vp.height()))
        rows = max(2, (vp_h + _RENDERED_VIEWPORT_OVERSCAN_PX) // max(1, cell.height()) + 1)
        expect = min(grid.count(), cols * rows)
        if len(out) >= expect:
            return out
        seen = {id(item) for item in out}
        for i in range(grid.count()):
            if len(out) >= expect:
                break
            item = grid.item(i)
            if item is not None and not item.isHidden() and id(item) not in seen:
                out.append(item)
                seen.add(id(item))
        return out

    def _rendered_refresh_viewport(self) -> None:
        """Materialize visible Rendered ClipCards; keep already-built ones."""
        if getattr(self, "_rendered_scroll_active", False):
            return
        if not getattr(self, "_rendered_viewport_lazy", True):
            return
        grid = getattr(self, "grid_rendered", None)
        if grid is None:
            return
        if getattr(self, "_library_panel_mode", "") != "rendered":
            if not grid.isVisible():
                return
        try:
            grid.doItemsLayout()
        except Exception:
            pass
        pending = [
            item
            for item in self._rendered_visible_items()
            if item is not None and grid.itemWidget(item) is None
        ]
        for item in pending[:_RENDERED_VIEWPORT_CHUNK]:
            self._materialize_rendered_grid_item(item)
        if len(pending) > _RENDERED_VIEWPORT_CHUNK:
            QTimer.singleShot(_RENDERED_VIEWPORT_GAP_MS, self._rendered_refresh_viewport)
            return
        if hasattr(self, "sync_clip_card_edge_roles"):
            QTimer.singleShot(0, self.sync_clip_card_edge_roles)
        self._schedule_rendered_idle_fill(delay_ms=_RENDERED_IDLE_FILL_START_MS)

    def _row_hidden_by_rendered_filters(
        self,
        game_name: str,
        type_label: str,
        file_path: str = "",
        display_title: str = "",
    ) -> bool:
        if self._rendered_filter_games is not None and game_name not in self._rendered_filter_games:
            return True
        if self._rendered_filter_types is not None and type_label not in self._rendered_filter_types:
            return True
        tags = getattr(self, "_rendered_filter_tags", None)
        if tags is not None:
            tag_store = getattr(self, "tag_store", None)
            if tag_store is not None and not tag_store.item_matches_tag_filter(
                "rendered", file_path, tags
            ):
                return True
        search_q = (
            self._search_query_for_scope("rendered")
            if hasattr(self, "_search_query_for_scope")
            else ""
        )
        if search_q:
            tag_store = getattr(self, "tag_store", None)
            basename = os.path.basename(file_path) if file_path else ""
            title = display_title or game_name
            if tag_store is not None:
                if not tag_store.item_matches_search(
                    "rendered",
                    file_path,
                    search_q,
                    title=title,
                    extra_texts=[t for t in (game_name, basename, type_label) if t],
                ):
                    return True
            else:
                low_q = search_q.casefold()
                if (
                    low_q not in title.casefold()
                    and low_q not in (game_name or "").casefold()
                    and low_q not in basename.casefold()
                ):
                    return True
        return False

    def _apply_rendered_filters(self):
        if not hasattr(self, "table_rendered"):
            return
        for row in range(self.table_rendered.rowCount()):
            name_item = self.table_rendered.item(row, 0)
            type_item = self.table_rendered.item(row, 1)
            game_name = name_item.data(_RENDERED_GAME_FILTER_ROLE) if name_item else "Unknown"
            type_label = type_item.data(_RENDERED_TYPE_FILTER_ROLE) if type_item else ""
            fpath = str(name_item.data(Qt.ItemDataRole.UserRole) or "") if name_item else ""
            disp_title = name_item.text().strip() if name_item else ""
            self.table_rendered.setRowHidden(
                row,
                self._row_hidden_by_rendered_filters(
                    str(game_name or "Unknown"),
                    str(type_label or ""),
                    fpath,
                    display_title=disp_title,
                ),
            )
        self.build_rendered_grid()
        self._update_library_count_label()
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()

    def _friendly_repeat_render_titles(self) -> bool:
        """True when a second export of one clip shows the game and the clip date."""
        from steempeg.ui.settings_prefs import load_friendly_repeat_render_titles

        settings = {}
        if hasattr(self, "load_user_settings"):
            try:
                settings = self.load_user_settings() or {}
            except Exception:
                settings = {}
        return load_friendly_repeat_render_titles(settings)

    def apply_friendly_repeat_render_titles(self) -> None:
        """Repaint rendered titles after the Settings checkbox changes."""
        if not hasattr(self, "table_rendered"):
            return
        for row in range(self.table_rendered.rowCount()):
            item = self.table_rendered.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.ItemDataRole.UserRole)
            if not path:
                continue
            title, _icon, _thumb, _unknown, _game = self._resolved_rendered_meta(
                path, os.path.basename(path)
            )
            item.setText(f"   {title}")
        if hasattr(self, "build_rendered_grid"):
            self.build_rendered_grid()
        if getattr(self, "_library_panel_mode", "") == "rendered" and hasattr(
            self, "update_rendered_selection"
        ):
            self.update_rendered_selection()

    def _resolved_rendered_meta(self, file_path: str, filename: str) -> tuple[str, str, str, bool, str]:
        """Return (display_title, icon_path, thumb_path, is_unknown, game_filter_name)."""
        basename = os.path.basename(filename) if filename else os.path.basename(file_path)
        stem = os.path.splitext(basename)[0]
        source = self._lookup_rendered_source_meta(file_path, basename)

        app_id = source.get("app_id") or parse_app_id_from_name(basename)
        if not app_id and source.get("clip_path"):
            app_id = parse_app_id_from_clip_folder(source["clip_path"])

        icon_path = self._game_icon_path_for_rendered(
            str(app_id) if app_id else None,
            source.get("game_icon_path", ""),
        )

        game_name = ""
        if app_id and hasattr(self, "get_game_name"):
            game_name = self.get_game_name(str(app_id)) or source.get("game_name") or ""
        elif source.get("game_name"):
            game_name = source["game_name"]
        game_name = str(game_name or "").strip()

        title = rendered_library_title(
            stem,
            str(app_id) if app_id else None,
            game_name,
            friendly_repeats=self._friendly_repeat_render_titles(),
        )

        # Sidecar/filename may carry game_name without app_id — still not «Unknown».
        if app_id and not game_name and hasattr(self, "get_game_name"):
            game_name = (self.get_game_name(str(app_id)) or "").strip()
        is_unknown = not bool(game_name)

        thumb_path = ""
        ext = os.path.splitext(file_path)[1].lower()
        if ext in RENDERED_VIDEO_EXTS and hasattr(self, "cache_dir"):
            thumb_path = extract_poster_frame(file_path, self.cache_dir)
        game_filter_name = game_name if game_name else "Unknown"
        return title, icon_path, thumb_path, is_unknown, game_filter_name

    def build_rendered_grid(self):
        if not hasattr(self, "grid_rendered"):
            return
        self._stop_rendered_idle_fill()
        self._rendered_grid_anchor_index = -1
        self.grid_rendered.clear()
        for row in range(self.table_rendered.rowCount()):
            self._append_rendered_grid_card_for_row(row)
        self._sync_rendered_grid_from_table()
        if hasattr(self, "sync_clip_card_edge_roles"):
            QTimer.singleShot(0, self.sync_clip_card_edge_roles)
        self._schedule_rendered_viewport_refresh(0)
        self._schedule_rendered_idle_fill(delay_ms=_RENDERED_IDLE_FILL_START_MS)

    def _sync_rendered_grid_card_visuals(self) -> None:
        """Paint selection border on every selected rendered row."""
        if not hasattr(self, "grid_rendered"):
            return
        selected_rows: set[int] = set()
        if (
            getattr(self, "_library_panel_mode", "clips") == "rendered"
            and hasattr(self, "table_rendered")
        ):
            selected_rows = {
                idx.row() for idx in self.table_rendered.selectionModel().selectedRows()
            }
        for i in range(self.grid_rendered.count()):
            item = self.grid_rendered.item(i)
            card = self.grid_rendered.itemWidget(item)
            if isinstance(card, ClipCard):
                row = item.data(Qt.ItemDataRole.UserRole)
                card.set_selected(row in selected_rows)

    def _update_library_count_label(self):
        if not hasattr(self, "lbl_clip_count"):
            return
        if self._library_chrome_is_empty() or getattr(self, "_library_panel_mode", "") == "":
            return

        from steempeg.ui.widgets.view_mode_toggle import format_library_count

        mode = getattr(self, "_library_panel_mode", "clips")
        chrome = getattr(self, "view_mode_chrome", None)

        def _set(value, noun: str):
            text = format_library_count(value, noun)
            if chrome is not None:
                chrome.set_count(text)
            else:
                self.lbl_clip_count.setText(text)

        if mode == "rendered":
            visible = 0
            if hasattr(self, "table_rendered"):
                n = self.table_rendered.rowCount()
                hidden = sum(1 for r in range(n) if self.table_rendered.isRowHidden(r))
                visible = n - hidden
            scan_pending = bool(
                getattr(self, "_rendered_scan_active", False)
                or getattr(self, "_clips_scan_active", False)
                or getattr(self, "_startup_library_scan_active", False)
            )
            if scan_pending and visible <= 0:
                _set("…", "Files")
            else:
                _set(visible, "Files")
            return

        if mode == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            known = int(getattr(self, "_screenshots_known_count", 0) or 0)
            if grid is None:
                _set(known if known > 0 else 0, "Shots")
                return
            n = grid.count()
            # Prefetch already knows the real total before the tab opens and paints.
            if known > n and not getattr(self, "_screenshots_session_painted", False):
                _set(known, "Shots")
                return
            unhidden = getattr(self, "_screenshots_unhidden_indices", None)
            if isinstance(unhidden, list):
                visible = len(unhidden)
            elif (
                getattr(self, "_screenshots_filter_games", None) is None
                and getattr(self, "_screenshots_filter_folders", None) is None
                and getattr(self, "_screenshots_filter_tags", None) is None
            ):
                visible = n
            else:
                visible = sum(
                    1
                    for i in range(n)
                    if (item := grid.item(i)) is not None and not item.isHidden()
                )
            steam_busy = False
            worker = getattr(self, "_steam_screenshots_worker", None)
            if worker is not None:
                try:
                    steam_busy = worker.isRunning()
                except RuntimeError:
                    pass
            # Ellipsis only before first card lands; honor 0 visible when filtered.
            if steam_busy and n == 0 and known <= 0:
                _set("…", "Shots")
            else:
                _set(visible if n > 0 else known, "Shots")
            return

        if not hasattr(self.ui, "table_clips"):
            return
        table = self.ui.table_clips
        n = table.rowCount()
        # Honour row-hidden state from Apply Filters (same as Rendered files).
        visible = sum(1 for r in range(n) if not table.isRowHidden(r))
        if getattr(self, "_clips_scan_active", False):
            _set(visible if visible > 0 else "…", "Clips")
        else:
            _set(visible, "Clips")

    def _apply_rendered_view_mode(self, *, relayout: bool = True):
        # Portable prewarm can set the mode before Rendered videos is built.
        if not hasattr(self, "table_rendered"):
            return
        mode = getattr(self, "_rendered_view_mode", "grid")
        if mode == "list":
            self.grid_rendered.hide()
            self.table_rendered.show()
        else:
            self.table_rendered.hide()
            self.grid_rendered.show()
            if relayout:
                self.grid_rendered.doItemsLayout()

        chrome = getattr(self, "card_size_chrome", None) or getattr(
            self, "view_mode_chrome", None
        )
        if chrome is not None and hasattr(chrome, "set_mode"):
            chrome.set_mode(mode, emit=False)
        elif mode == "list":
            from steempeg.ui.ui_theme import set_stylesheet_if_changed

            set_stylesheet_if_changed(self.btn_view_list, self.toggle_style_active)
            set_stylesheet_if_changed(self.btn_view_grid, self.toggle_style_inactive)
        else:
            from steempeg.ui.ui_theme import set_stylesheet_if_changed

            set_stylesheet_if_changed(self.btn_view_list, self.toggle_style_inactive)
            set_stylesheet_if_changed(self.btn_view_grid, self.toggle_style_active)

        QTimer.singleShot(0, self._sync_library_scrollbars)

    def apply_rendered_sorting(self):
        if not hasattr(self, "table_rendered") or not hasattr(self, "combo_sort"):
            return
        idx = self.combo_sort.currentIndex()
        self.table_rendered.setSortingEnabled(False)
        rows = list(range(self.table_rendered.rowCount()))

        def cell(row, col):
            item = self.table_rendered.item(row, col)
            return item.text() if item else ""

        def path(row):
            item = self.table_rendered.item(row, 0)
            return item.data(Qt.ItemDataRole.UserRole) if item else ""

        reordered = False

        def _rendered_mtime_key(r: int) -> float:
            item = self.table_rendered.item(r, 2)
            if item is not None:
                raw = item.data(Qt.ItemDataRole.UserRole)
                try:
                    return float(raw)
                except (TypeError, ValueError):
                    pass
            return 0.0

        if idx == 0:
            # Match full-scan order: newest file mtime first (register used to
            # append at the bottom and leave Default unsorted).
            rows.sort(key=_rendered_mtime_key, reverse=True)
            reordered = True
        elif idx == 1:
            rows.sort(key=lambda r: cell(r, 0).lower())
            reordered = True
        elif idx == 2:
            rows.sort(key=lambda r: cell(r, 0).lower(), reverse=True)
            reordered = True
        elif idx == 3:
            rows.sort(key=lambda r: cell(r, 1).lower())
            reordered = True
        elif idx == 4:
            rows.sort(key=lambda r: cell(r, 1).lower(), reverse=True)
            reordered = True
        elif idx in (7, 8):
            # Sort by real mtime (UserRole), not locale display text.
            rows.sort(key=_rendered_mtime_key, reverse=(idx == 8))
            reordered = True
        elif idx in (9, 10):
            rows.sort(key=lambda r: os.path.getsize(path(r)) if path(r) and os.path.exists(path(r)) else 0)
            if idx == 10:
                rows.reverse()
            reordered = True
        elif idx in _FOLDER_SORT_INDICES:
            roots = getattr(self, "clips_folders", None) or []
            rows.sort(key=lambda r: clip_folder_sort_key(path(r), roots), reverse=(idx == 12))
            reordered = True
        elif idx in _HEALTH_SORT_INDICES:
            pass

        if reordered:
            sm = self.table_rendered.selectionModel()
            selected_keys: set[str] = set()
            if sm is not None:
                for sel_idx in sm.selectedRows():
                    raw_path = path(sel_idx.row())
                    if raw_path:
                        selected_keys.add(os.path.normcase(os.path.normpath(str(raw_path))))
            if (
                not selected_keys
                and getattr(self, "_library_panel_mode", "") == "rendered"
                and getattr(self, "_rendered_media_path", None)
            ):
                selected_keys.add(
                    os.path.normcase(os.path.normpath(str(self._rendered_media_path)))
                )
            cur_row = self.table_rendered.currentRow()
            cur_raw = path(cur_row) if cur_row >= 0 else ""
            current_key = os.path.normcase(os.path.normpath(str(cur_raw))) if cur_raw else ""
            current_col = max(0, self.table_rendered.currentColumn())

            was_table_blocked = self.table_rendered.blockSignals(True)
            was_sm_blocked = sm.blockSignals(True) if sm is not None else False
            try:
                data = []
                for row in rows:
                    data.append([self.table_rendered.takeItem(row, col) for col in range(4)])
                    hidden = self.table_rendered.isRowHidden(row)
                    data[-1].append(hidden)
                self.table_rendered.setRowCount(0)
                selection = QItemSelection()
                new_current_row = -1
                model = self.table_rendered.model()
                last_col = max(0, self.table_rendered.columnCount() - 1)
                for col_items in data:
                    hidden = col_items.pop()
                    row = self.table_rendered.rowCount()
                    self.table_rendered.insertRow(row)
                    for col, item in enumerate(col_items):
                        if item:
                            self.table_rendered.setItem(row, col, item)
                    self.table_rendered.setRowHidden(row, hidden)
                    raw_path = path(row)
                    key = os.path.normcase(os.path.normpath(str(raw_path))) if raw_path else ""
                    if key and key in selected_keys:
                        selection.select(model.index(row, 0), model.index(row, last_col))
                    if key and key == current_key:
                        new_current_row = row
                if sm is not None and (selected_keys or new_current_row >= 0):
                    sm.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
                    if new_current_row >= 0:
                        sm.setCurrentIndex(
                            model.index(new_current_row, current_col),
                            QItemSelectionModel.SelectionFlag.NoUpdate,
                        )
            finally:
                if sm is not None:
                    sm.blockSignals(was_sm_blocked)
                self.table_rendered.blockSignals(was_table_blocked)
            # Grid cards follow table order — only rebuild after a real reorder.
            self.build_rendered_grid()
        else:
            self._sync_rendered_grid_from_table()

        if not hasattr(self, "_sort_applied_by_panel"):
            self._sort_applied_by_panel = {}
        self._sort_applied_by_panel["rendered"] = int(idx)
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()

    def show_rendered_filter_menu(self):
        from steempeg.ui.library.rendered_filters import RenderedFilterMenu

        if hasattr(self, "rendered_filter_menu") and self.rendered_filter_menu:
            self.rendered_filter_menu.deleteLater()

        self.rendered_filter_menu = RenderedFilterMenu(self.ui)
        self.rendered_filter_menu.gather_statistics(self)
        dense = (
            self._filter_menu_density()
            if hasattr(self, "_filter_menu_density")
            else getattr(self, "_ui_density", None)
        )
        if dense is not None and hasattr(self.rendered_filter_menu, "apply_density"):
            self.rendered_filter_menu.apply_density(dense)
        self._position_rendered_filter_menu()
        self.btn_filter_pill.track_filter_popup(self.rendered_filter_menu)
        self.rendered_filter_menu.show()
        QTimer.singleShot(0, self._position_rendered_filter_menu)

    def _position_rendered_filter_menu(self):
        # Same placement math as Clips ``_position_filter_menu``.
        menu = getattr(self, "rendered_filter_menu", None)
        if not menu or not hasattr(self, "btn_filter_pill"):
            return
        button_bottom_left = self.btn_filter_pill.mapToGlobal(
            QPoint(0, self.btn_filter_pill.height())
        )
        x_shift = menu.width() - self.btn_filter_pill.width()
        menu_y = button_bottom_left.y() + 5
        menu.move(button_bottom_left.x() - x_shift + 10, menu_y)

        floor_y = self._filter_popup_floor_y(menu_y)
        menu.set_content_max_height(max(160, floor_y - menu_y - 8))

    def refresh_rendered_library(self):
        self._rendered_output_meta_index = None
        self.scan_rendered_outputs()

    def _sync_rendered_grid_from_table(self):
        if not hasattr(self, "grid_rendered"):
            return
        selected_rows = {
            idx.row() for idx in self.table_rendered.selectionModel().selectedRows()
        }
        self.grid_rendered.blockSignals(True)
        for i in range(self.grid_rendered.count()):
            item = self.grid_rendered.item(i)
            row = item.data(Qt.ItemDataRole.UserRole)
            item.setSelected(row in selected_rows)
        self.grid_rendered.blockSignals(False)
        self._sync_rendered_grid_card_visuals()
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()

    def _sync_rendered_table_from_grid_selection(self, *, keep_current_cell: bool = False) -> None:
        if not hasattr(self, "grid_rendered") or not hasattr(self, "table_rendered"):
            return

        selected_items = self.grid_rendered.selectedItems()
        table = self.table_rendered
        if not selected_items:
            table.blockSignals(True)
            table.clearSelection()
            table.blockSignals(False)
            return

        rows = sorted({
            item.data(Qt.ItemDataRole.UserRole)
            for item in selected_items
            if item.data(Qt.ItemDataRole.UserRole) is not None
        })

        selection = QItemSelection()
        for row in rows:
            if row < 0 or row >= table.rowCount():
                continue
            selection.select(
                table.model().index(row, 0),
                table.model().index(row, table.columnCount() - 1),
            )

        table.blockSignals(True)
        table.selectionModel().clearSelection()
        if not selection.isEmpty():
            table.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.Select)
            current_row = table.currentRow()
            if not keep_current_cell or current_row not in rows:
                # NoUpdate: setCurrentCell reads live modifiers — held Ctrl toggled a row.
                table.selectionModel().setCurrentIndex(
                    table.model().index(rows[0], 0),
                    QItemSelectionModel.SelectionFlag.NoUpdate,
                )
        table.blockSignals(False)

    def _cancel_pending_rendered_preview(self) -> None:
        """Bump the open-generation token and stop any debounced export play."""
        self._rendered_preview_gen = getattr(self, "_rendered_preview_gen", 0) + 1
        timer = getattr(self, "_rendered_play_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except RuntimeError:
                pass
        self._pending_rendered_play_path = None

    def _schedule_rendered_selection_preview(self) -> None:
        """Open the selected export after press anim + purple-ring chrome.

        Same idea as Clips Manager ``_schedule_clips_selection_preview``: header /
        MPV work must not run on the mouse-press stack or the same tick as the
        press scale paint.
        """
        multi = getattr(
            self,
            "_MULTI_SELECT_MODIFIERS",
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.AltModifier,
        )
        if QApplication.keyboardModifiers() & multi:
            if hasattr(self, "update_playback_badge"):
                self.update_playback_badge()
            return
        self._rendered_preview_gen = getattr(self, "_rendered_preview_gen", 0) + 1
        gen = self._rendered_preview_gen
        delay_ms = max(16, int(tok.CARD_PRESS_DURATION_MS))
        QTimer.singleShot(delay_ms, lambda g=gen: self._run_rendered_selection_preview(g))

    def _run_rendered_selection_preview(self, gen: int) -> None:
        if gen != getattr(self, "_rendered_preview_gen", 0):
            return
        if getattr(self, "_library_panel_mode", "clips") != "rendered":
            return
        if hasattr(self, "update_rendered_selection"):
            self.update_rendered_selection()

    def _defer_rendered_grid_select_item(self, item, event=None) -> None:
        """Schedule rendered-grid selection off the ClipCard mouse-press stack.

        Press anim + first paint must finish returning before table sync /
        purple ring / export open. Capture modifiers now — keys may be released
        before the timer fires.
        """
        if item is not None and hasattr(self, "grid_rendered"):
            if self.grid_rendered.itemWidget(item) is None:
                self._materialize_rendered_grid_item(item)
        if hasattr(self, "_event_modifiers"):
            mods = self._event_modifiers(event)
        else:
            mods = QApplication.keyboardModifiers()
            if event is not None:
                mods |= event.modifiers()
        self._rendered_card_select_gen = getattr(self, "_rendered_card_select_gen", 0) + 1
        self._cancel_pending_rendered_preview()
        gen = self._rendered_card_select_gen
        QTimer.singleShot(
            0,
            lambda g=gen, it=item, m=mods: self._run_deferred_rendered_grid_select(
                g, it, m
            ),
        )

    def _run_deferred_rendered_grid_select(self, gen: int, item, mods) -> None:
        if gen != getattr(self, "_rendered_card_select_gen", 0):
            return
        try:
            if item is None or not hasattr(self, "grid_rendered") or self.grid_rendered is None:
                return
            # Drop stale callbacks after a library rebuild destroyed the item.
            _ = item.data(Qt.ItemDataRole.UserRole)
        except RuntimeError:
            return
        self._rendered_grid_select_item(item, mods=mods)

    def _publish_rendered_grid_selection(self, *, update_preview: bool = True) -> None:
        if getattr(self, "_library_panel_mode", "clips") != "rendered":
            return
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()
        self._saved_clips_selection_path = ""
        if not self.grid_rendered.selectedItems():
            self._sync_rendered_table_from_grid_selection()
            self._sync_rendered_grid_card_visuals()
            self._cancel_pending_rendered_preview()
            return
        self._sync_rendered_table_from_grid_selection(keep_current_cell=not update_preview)
        # Selection chrome first — do not wait on header / MPV open.
        self._sync_rendered_grid_card_visuals()
        if hasattr(self, "grid_rendered") and self.grid_rendered is not None:
            try:
                self.grid_rendered.viewport().repaint()
            except RuntimeError:
                pass
        if update_preview and hasattr(self, "update_rendered_selection"):
            self._schedule_rendered_selection_preview()
        else:
            self._cancel_pending_rendered_preview()

    def _rendered_grid_select_item(
        self, item, event=None, *, force_single: bool = False, mods=None
    ) -> None:
        grid = self.grid_rendered
        if mods is None:
            mods = (
                self._event_modifiers(event)
                if hasattr(self, "_event_modifiers")
                else QApplication.keyboardModifiers()
            )
        if force_single:
            mods = Qt.NoModifier

        is_multi = bool(mods & self._MULTI_SELECT_MODIFIERS) and not force_single
        update_preview = not is_multi
        idx = self._list_widget_item_index(grid, item)

        self._rendered_grid_select_in_progress = True
        try:
            grid.blockSignals(True)
            if mods & self._TOGGLE_SELECT_MODIFIERS:
                item.setSelected(not item.isSelected())
            elif mods & Qt.ShiftModifier:
                anchor_idx = getattr(self, '_rendered_grid_anchor_index', -1)
                if anchor_idx < 0:
                    anchor_idx = idx
                lo, hi = sorted((anchor_idx, idx))
                grid.clearSelection()
                for i in range(lo, hi + 1):
                    row_item = grid.item(i)
                    if row_item and not row_item.isHidden():
                        row_item.setSelected(True)
            else:
                # Already the open export — ignore the click (no reload).
                # Only the file actually in the player counts. A leftover stamp
                # from before a Clips Manager open must not swallow this card.
                file_path = item.data(Qt.ItemDataRole.UserRole + 1)
                if (
                    update_preview
                    and file_path
                    and hasattr(self, "_rendered_export_is_current")
                    and self._rendered_export_is_current(file_path)
                ):
                    item.setSelected(True)
                    grid.blockSignals(False)
                    self._rendered_grid_select_in_progress = False
                    self._sync_rendered_grid_card_visuals()
                    return
                grid.clearSelection()
                item.setSelected(True)

            if not (mods & self._MULTI_SELECT_MODIFIERS):
                self._rendered_grid_anchor_index = idx

            grid.blockSignals(False)
        finally:
            self._rendered_grid_select_in_progress = False

        self._publish_rendered_grid_selection(update_preview=update_preview)

    def _handle_rendered_grid_viewport_press(self, event) -> bool:
        if event.button() != Qt.MouseButton.LeftButton:
            return False

        pos = event.position().toPoint()
        item = self.grid_rendered.itemAt(pos)
        if item is None:
            # Empty space keeps the current selection (same as Clips Manager).
            return True

        card = self._materialize_rendered_grid_item(item)
        if card is not None:
            card.begin_external_press(event.globalPosition().toPoint(), event.modifiers())
        return True

    def _on_rendered_grid_selection_changed(self):
        if getattr(self, '_rendered_grid_select_in_progress', False):
            return
        self._publish_rendered_grid_selection()

    def update_rendered_selection(self):
        if self._library_panel_mode != "rendered":
            return
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()
        self._saved_clips_selection_path = ""
        if not hasattr(self, "table_rendered"):
            return
        row = self.table_rendered.currentRow()
        if row < 0:
            return

        if QApplication.keyboardModifiers() & (
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.AltModifier
        ):
            return

        name_item = self.table_rendered.item(row, 0)
        if not name_item:
            return
        file_path = name_item.data(Qt.ItemDataRole.UserRole)
        self._saved_rendered_selection_path = file_path or ""
        type_label = self.table_rendered.item(row, 1).text() if self.table_rendered.item(row, 1) else ""
        type_clean = type_label.replace("🎬 ", "").strip()
        date_str = self.table_rendered.item(row, 2).text() if self.table_rendered.item(row, 2) else ""
        size_str = self.table_rendered.item(row, 3).text() if self.table_rendered.item(row, 3) else ""

        already_open = bool(
            file_path
            and hasattr(self, "_rendered_export_is_current")
            and self._rendered_export_is_current(file_path)
        )

        is_dead = False
        if file_path and hasattr(self, "get_rendered_health_report"):
            try:
                from steempeg.core.dash import health

                report = self.get_rendered_health_report(file_path)
                is_dead = report.level == health.ClipHealth.DEAD
            except Exception:
                is_dead = False

        queue_active = hasattr(self, "_queue_is_active") and self._queue_is_active()
        if queue_active and file_path and hasattr(self, "_resolve_queue_job_for_library_clip"):
            queue_job = self._resolve_queue_job_for_library_clip(file_path)
            if queue_job is not None and hasattr(self, "activate_queue_job"):
                self.activate_queue_job(queue_job.id)
                return

        if hasattr(self, "_flush_current_trim_state"):
            self._flush_current_trim_state()

        prev_preview = getattr(self, "_preview_clip_path", None)
        self._preview_clip_path = file_path
        # Do not stamp the export as current before play. schedule_play_media_file
        # runs later, and play_media_file treats a matching _rendered_media_path
        # as "already open" and never calls MPV.
        if already_open:
            self._rendered_media_path = file_path
        else:
            self._rendered_media_path = None
        if hasattr(self, "_clear_queue_selection"):
            self._clear_queue_selection()
        else:
            self._selected_queue_job_id = None
        # Render Queue active: divert to this file so Render Settings / Trim work
        # until Leave, Resume, or a queue card is chosen.
        if queue_active:
            self._queue_library_preview_diversion = True

        session = (
            self._session_state_for_clip(file_path)
            if file_path and hasattr(self, "_session_state_for_clip")
            else None
        )
        same_file = bool(
            prev_preview
            and file_path
            and hasattr(self, "_norm_clip_path_key")
            and self._norm_clip_path_key(prev_preview) == self._norm_clip_path_key(file_path)
        )

        display_title, icon_path, _thumb, is_unknown, _game_key = self._resolved_rendered_meta(
            file_path, os.path.basename(file_path)
        )

        if hasattr(self, "custom_text_label"):
            from steempeg.ui.player_header_layout import set_player_header_game_text

            extra: list[str] = []
            if is_unknown:
                extra.append("Unknown")
            if type_clean:
                extra.append(type_clean)
            if size_str:
                extra.append(size_str)
            date_part = date_str
            time_part = ""
            if "\n" in date_str:
                bits = date_str.split("\n", 1)
                date_part = bits[0].strip()
                time_part = bits[1].strip()
            base = os.path.basename(file_path or "")
            from steempeg.core.rendered_media import repeat_render_info_name

            set_player_header_game_text(
                self,
                display_title,
                date=date_part,
                time=time_part,
                extra=extra,
                file_name=repeat_render_info_name(
                    os.path.splitext(base)[0], display_title, base
                ),
            )
        if hasattr(self, "custom_icon_label"):
            from steempeg.ui.icon_utils import apply_square_icon
            from steempeg.ui.player_header_layout import player_header_icon_px

            icon_px = player_header_icon_px(self)
            self.custom_icon_label.setStyleSheet("background: transparent; border: none;")
            if icon_path and os.path.isfile(icon_path):
                from PySide6.QtGui import QPixmap
                from steempeg.ui.icon_shape import shaped_game_icon_pixmap

                self.current_game_icon = icon_path
                src = QPixmap(icon_path)
                shaped = shaped_game_icon_pixmap(src, icon_px) if not src.isNull() else None
                apply_square_icon(self.custom_icon_label, shaped, icon_px)
            elif is_unknown:
                from steempeg.infra.paths import get_resource_path
                from PySide6.QtGui import QPixmap
                from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap

                unknown = get_resource_path("unknown_icon.png")
                self.current_game_icon = unknown if os.path.isfile(unknown) else ""
                if os.path.isfile(unknown):
                    src = QPixmap(unknown)
                    shaped = (
                        shaped_game_icon_pixmap(src, icon_px, ICON_SHAPE_CIRCLE)
                        if not src.isNull()
                        else None
                    )
                    apply_square_icon(self.custom_icon_label, shaped, icon_px)
                else:
                    apply_square_icon(self.custom_icon_label, None, icon_px)
            else:
                self.current_game_icon = ""
                apply_square_icon(self.custom_icon_label, None, icon_px)

        if hasattr(self, "btn_clip_health"):
            if hasattr(self, "update_clip_health_button"):
                self.update_clip_health_button()
            else:
                self.btn_clip_health.hide()

        if hasattr(self.ui, "btn_start"):
            self._sync_start_render_enabled()
        if hasattr(self, "set_player_header_clip_controls_visible"):
            self.set_player_header_clip_controls_visible(True)
        if hasattr(self, "update_playback_badge"):
            self.update_playback_badge()
        if queue_active and not getattr(self, "_is_rendering", False):
            # Re-bind Ready / summary to the queue job, not this export's metadata.
            if hasattr(self, "_sync_dash_queue_status_chrome"):
                self._sync_dash_queue_status_chrome()

        if not already_open:
            if hasattr(self, "schedule_play_media_file"):
                self.schedule_play_media_file(file_path, trim_restore=session)
            elif hasattr(self, "play_media_file"):
                self.play_media_file(file_path, trim_restore=session)
            # Match Clips Manager: a newly selected item starts at zoom 1.0.
            if hasattr(self, "custom_timeline"):
                self.custom_timeline.set_zoom_state(1.0, 0)
        if is_dead:
            self._pending_quality_populate = None
            self._deferred_quality_populate = None
        elif file_path and hasattr(self, "_schedule_quality_populate_after_open"):
            self._schedule_quality_populate_after_open(
                file_path, session, preserve_ui_selection=same_file
            )
        if hasattr(self.ui, "btn_start"):
            self._sync_start_render_enabled()
        if hasattr(self, "_update_start_button_label"):
            self._update_start_button_label()
        self._sync_library_mode_chrome()
        self._persist_library_ui_state()

    def _context_menu_rendered_paths_table(self, pos) -> list[str]:
        item = self.table_rendered.itemAt(pos)
        if not item:
            return []
        clicked_row = item.row()
        selected_rows = {idx.row() for idx in self.table_rendered.selectionModel().selectedRows()}
        rows = sorted(selected_rows) if clicked_row in selected_rows and len(selected_rows) > 1 else [clicked_row]
        paths: list[str] = []
        seen: set[str] = set()
        for row in rows:
            cell = self.table_rendered.item(row, 0)
            if not cell:
                continue
            path = cell.data(Qt.ItemDataRole.UserRole)
            if not path:
                continue
            norm = os.path.normpath(path)
            if norm in seen or not os.path.isfile(path):
                continue
            seen.add(norm)
            paths.append(path)
        return paths

    def _context_menu_rendered_paths_grid(self, pos) -> list[str]:
        item = self.grid_rendered.itemAt(pos)
        if not item:
            return []
        clicked_path = item.data(Qt.ItemDataRole.UserRole + 1)
        selected_items = self.grid_rendered.selectedItems()
        selected_paths = [
            it.data(Qt.ItemDataRole.UserRole + 1) for it in selected_items if it.data(Qt.ItemDataRole.UserRole + 1)
        ]

        if clicked_path in selected_paths and len(selected_paths) > 1:
            candidates = selected_paths
        else:
            candidates = [clicked_path]

        paths: list[str] = []
        seen: set[str] = set()
        for path in candidates:
            if not path:
                continue
            norm = os.path.normpath(path)
            if norm in seen or not os.path.isfile(path):
                continue
            seen.add(norm)
            paths.append(path)
        return paths

    def _populate_rendered_context_menu(self, menu, file_paths: list[str]) -> None:
        count = len(file_paths)
        if count == 0:
            return
        action_files = menu.addAction("▶ Open" if count == 1 else f"▶ Open files ({count})")
        action_files.triggered.connect(
            lambda _checked=False, paths=tuple(file_paths): self._open_selected_library_files(paths)
        )
        queueable: list[str] = []
        for path in file_paths:
            is_dead = False
            if hasattr(self, "get_rendered_health_report"):
                try:
                    from steempeg.core.dash import health

                    is_dead = self.get_rendered_health_report(path).level == health.ClipHealth.DEAD
                except Exception:
                    is_dead = False
            if not is_dead:
                queueable.append(path)
        if queueable and hasattr(self, "add_clip_to_render_queue"):
            count_q = len(queueable)
            queue_label = "📋 Add to queue" if count_q == 1 else f"📋 Add to queue ({count_q})"
            action_queue = menu.addAction(queue_label)
            action_queue.setData("add_to_queue")
            if count_q < count:
                action_queue.setToolTip(
                    "Unplayable dead files in the selection will be skipped"
                )
            action_queue.triggered.connect(
                lambda _checked=False, paths=tuple(queueable): self._enqueue_rendered_files(paths)
            )
            self._library_menu_queue_action = action_queue
            self._library_menu_queue_paths = list(queueable)
            if hasattr(self, "_on_library_context_hovered"):
                menu.hovered.connect(self._on_library_context_hovered)
            if hasattr(self, "_on_library_context_shown"):
                menu.aboutToShow.connect(self._on_library_context_shown)
            if hasattr(self, "_on_library_context_hidden"):
                menu.aboutToHide.connect(self._on_library_context_hidden)
        action_open = menu.addAction("📂 Open in folder")
        if count == 1:
            path = file_paths[0]
            meta = self._lookup_rendered_source_meta(path, os.path.basename(path))
            clip_path = (meta.get("clip_path") or "").strip()
            action_source = None
            if clip_path and self._is_valid_clip_path(clip_path):
                action_source = menu.addAction("🎮 Open source clip")
        else:
            sources = menu.addMenu("🎮 Open source clip")
            sources.setStyleSheet(menu.styleSheet())
            available = False
            for path in file_paths:
                meta = self._lookup_rendered_source_meta(path, os.path.basename(path))
                clip_path = (meta.get("clip_path") or "").strip()
                game = str(meta.get("game_name") or "").strip()
                name = os.path.basename(path)
                label = f"{game} — {name}" if game else name
                action = sources.addAction(label.replace("&", "&&"))
                enabled = bool(clip_path and self._is_valid_clip_path(clip_path))
                action.setEnabled(enabled)
                action.setToolTip(
                    f"{path}\n{clip_path}" if enabled else f"{path}\nSource clip unavailable"
                )
                available = available or enabled
                action.triggered.connect(
                    lambda _checked=False, p=clip_path: self.open_source_clip(p)
                )
            sources.menuAction().setEnabled(available)
        if hasattr(self, "_populate_tags_submenu"):
            self._populate_tags_submenu(menu, "rendered", file_paths)
        if hasattr(self, "_populate_note_menu_action"):
            self._populate_note_menu_action(menu, "rendered", file_paths)
        action_delete = menu.addAction(
            "🗑️ Delete file" if count == 1 else f"🗑️ Delete files ({count})"
        )
        paths_for_delete = list(file_paths)
        if count == 1:
            path = file_paths[0]
            action_open.triggered.connect(lambda _checked=False, p=path: self.open_rendered_folder(p))
            if action_source is not None:
                action_source.triggered.connect(
                    lambda _checked=False, p=clip_path: self.open_source_clip(p)
                )
        else:
            action_open.triggered.connect(
                lambda _checked=False, paths=list(file_paths): self._open_rendered_folders(paths)
            )
        action_delete.triggered.connect(
            lambda _checked=False, paths=paths_for_delete: self.delete_rendered_files(paths)
        )

    def show_rendered_grid_context_menu(self, pos) -> None:
        file_paths = self._context_menu_rendered_paths_grid(pos)
        if not file_paths:
            return
        from steempeg.ui import ui_theme as ut

        menu = QMenu(self.grid_rendered)
        menu.setStyleSheet(ut.library_menu_stylesheet())
        self._populate_rendered_context_menu(menu, file_paths)
        self._run_media_context_menu(menu, self.grid_rendered.viewport().mapToGlobal(pos), file_paths)

    def show_rendered_table_context_menu(self, pos) -> None:
        file_paths = self._context_menu_rendered_paths_table(pos)
        if not file_paths:
            return
        from steempeg.ui import ui_theme as ut

        menu = QMenu(self.table_rendered)
        menu.setStyleSheet(ut.library_menu_stylesheet())
        self._populate_rendered_context_menu(menu, file_paths)
        self._run_media_context_menu(menu, self.table_rendered.viewport().mapToGlobal(pos), file_paths)

    def _run_media_context_menu(self, menu, anchor, paths, *, screenshots: bool = False) -> None:
        """Keep every targeted tile outlined until its menu closes."""
        grid = getattr(self, "grid_screenshots" if screenshots else "grid_rendered", None)
        role = Qt.ItemDataRole.UserRole if screenshots else Qt.ItemDataRole.UserRole + 1
        keys = {os.path.normcase(os.path.normpath(str(path))) for path in paths}
        cards = []
        if grid is not None:
            for index in range(grid.count()):
                item = grid.item(index)
                path = item.data(role)
                if not path or os.path.normcase(os.path.normpath(str(path))) not in keys:
                    continue
                card = grid.itemWidget(item)
                if card is not None and hasattr(card, "set_context_target"):
                    card.set_context_target(True)
                    cards.append(card)
        self._media_context_cards = list(cards)
        try:
            menu.exec(anchor)
        finally:
            self._media_context_cards = []
            for card in cards:
                try:
                    card.set_context_target(False)
                except RuntimeError:
                    pass

    def _enqueue_rendered_files(self, paths) -> None:
        items = [str(p) for p in paths if p and os.path.isfile(str(p))]
        if not items:
            return
        if hasattr(self, "add_clips_to_render_queue"):
            self.add_clips_to_render_queue(items)
            return
        if not hasattr(self, "add_clip_to_render_queue"):
            return
        if len(items) == 1:
            self.add_clip_to_render_queue(items[0], sync_ui=True)
            return
        for path in items:
            self.add_clip_to_render_queue(path, sync_ui=False)
        if hasattr(self, "_persist_render_queue"):
            self._persist_render_queue()
        if hasattr(self, "refresh_render_queue_panel"):
            self.refresh_render_queue_panel()
        if hasattr(self, "update_playback_badge"):
            self.update_playback_badge()
        if hasattr(self, "_update_start_button_label"):
            self._update_start_button_label()
        if hasattr(self, "set_status"):
            self.set_status(f"Added {len(items)} files to Render Queue.")

    def _open_rendered_folders(self, paths) -> None:
        """Reveal all selected exports together in their containing folder."""
        self._open_selected_library_folders(paths)

    def _open_selected_library_folders(self, paths) -> None:
        """Reveal the entire context-menu selection, grouped by containing folder."""
        from steempeg.infra.paths import reveal_many_in_file_manager

        reveal_many_in_file_manager(paths)

    def _open_selected_library_files(self, paths, *, screenshots: bool = False) -> None:
        """Open selected files, using independent players for multiple exports."""
        pending = []
        seen = set()
        for path in paths:
            if not path:
                continue
            path = os.path.abspath(os.path.normpath(str(path)))
            key = os.path.normcase(path)
            if key not in seen and os.path.isfile(path):
                seen.add(key)
                pending.append(path)
        files = iter(pending)
        independent_players = not screenshots and len(pending) > 1
        if independent_players:
            steempeg_information(
                getattr(self, "ui", None),
                "Open multiple files",
                "Default players, including Windows Media Player, may reuse a single window.\n\n"
                f"These {len(pending)} files will open in {len(pending)} separate Steempeg player windows.",
            )

        def open_next():
            if getattr(self, "_is_closing", False):
                return
            path = next(files, None)
            if path is None:
                return
            try:
                if screenshots:
                    self._on_screenshot_open(path)
                elif independent_players:
                    self._open_rendered_player_window(path)
                else:
                    from steempeg.infra.paths import open_path_with_default_app

                    open_path_with_default_app(path)
            except Exception as exc:
                logging.warning("Could not open selected file %s: %s", path, exc)
            QTimer.singleShot(0, open_next)

        QTimer.singleShot(0, open_next)

    def _open_rendered_player_window(self, path: str) -> None:
        """Keep one independently closable mini player for each selected file."""
        from steempeg.ui.rendered_player import RenderedMediaPlayerWindow

        if not os.path.isfile(path):
            return
        players = getattr(self, "_express_players", None)
        if players is None:
            players = self._express_players = {}
        window = RenderedMediaPlayerWindow(self, path)
        key = f"rendered:{id(window)}"
        offset = 24 * (len(players) % 8)
        screen = window.screen()
        if screen is not None:
            area = screen.availableGeometry()
            window.move(
                max(area.left(), min(window.x() + offset, area.right() - window.width() + 1)),
                max(area.top(), min(window.y() + offset, area.bottom() - window.height() + 1)),
            )
        players[key] = window
        window.destroyed.connect(lambda _obj=None, k=key: players.pop(k, None))
        window.show()
        window.raise_()
        window.activateWindow()
        QTimer.singleShot(0, window.open_clip)

    def _handle_rendered_grid_card_context_menu(self, item, event) -> None:
        if hasattr(self, "stop_clip_card_hover_preview"):
            self.stop_clip_card_hover_preview()
        # RMB only opens the menu (multi-select is Ctrl/Alt/Shift+LMB).
        viewport_pos = self.grid_rendered.viewport().mapFromGlobal(
            event.globalPosition().toPoint()
        )
        self.show_rendered_grid_context_menu(viewport_pos)

    def open_rendered_folder(self, file_path: str) -> None:
        from steempeg.infra.paths import reveal_in_file_manager

        try:
            reveal_in_file_manager(file_path)
        except Exception as exc:
            logging.error("Failed to open rendered folder: %s", exc)

    def _rendered_delete_confirm_copy(self, paths: list[str]) -> tuple[str, str, str]:
        """Title, message, and detail for a rendered-file delete confirmation."""
        if len(paths) == 1:
            name = os.path.basename(paths[0])
            return (
                "Delete rendered file",
                f'Delete "{name}"?',
                "This cannot be undone.",
            )

        max_names = 15
        lines = [f"• {os.path.basename(path)}" for path in paths[:max_names]]
        if len(paths) > max_names:
            lines.append(f"… and {len(paths) - max_names} more")
        detail = "\n".join(lines) + "\n\nThis cannot be undone."
        return (
            "Delete rendered files",
            f"Permanently delete {len(paths)} rendered files?",
            detail,
        )

    def delete_rendered_files(self, file_paths: list[str]) -> None:
        paths = [p for p in file_paths if p and os.path.isfile(p)]
        if not paths:
            return
        title, message, detail = self._rendered_delete_confirm_copy(paths)
        confirm = True
        try:
            from steempeg.ui.settings_prefs import load_confirm_before_delete

            settings = {}
            if hasattr(self, "load_user_settings"):
                settings = self.load_user_settings() or {}
            confirm = load_confirm_before_delete(settings)
        except Exception:
            confirm = True
        if confirm and not steempeg_confirm_delete(
            self.ui,
            title,
            message,
            detail=detail,
            delete_label=f"🗑️ Delete ({len(paths)})" if len(paths) > 1 else "🗑️ Delete",
            presentation="render_delete",
        ):
            return

        # Unload first if any target is the active preview — Windows locks open files.
        if hasattr(self, "release_media_before_delete_any"):
            self.release_media_before_delete_any(paths)

        failed: list[str] = []
        for file_path in paths:
            try:
                os.remove(file_path)
                from steempeg.core.rendered_media import remove_rendered_companion_meta

                remove_rendered_companion_meta(
                    file_path, cache_dir=getattr(self, "cache_dir", None)
                )
            except Exception as exc:
                logging.error("Failed to delete rendered file %s: %s", file_path, exc)
                failed.append(os.path.basename(file_path))

        self._rendered_output_meta_index = None
        self.scan_rendered_outputs()
        self._persist_library_ui_state()

        if failed:
            steempeg_warning(
                self.ui,
                "Delete rendered files",
                f"Deleted {len(paths) - len(failed)} of {len(paths)} file(s).",
                detail="Could not remove:\n" + "\n".join(f"• {name}" for name in failed),
            )
