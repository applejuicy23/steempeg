"""Clips scanning, poster backfill, session cache restore, card attachment, and row updates."""
from __future__ import annotations

import logging
import os
import time
from PySide6.QtCore import QPersistentModelIndex, QSignalBlocker, Qt, QRect, QTimer
from PySide6.QtGui import QIcon, QImage
from PySide6.QtWidgets import QListWidgetItem, QTableWidgetItem
from steempeg.core import games
from steempeg.core.clip_identity import session_duplicate_paths_to_drop
from steempeg.core.clip_thumbnails import (
    clip_poster_cache_path_nostat,
    resolve_clip_thumbnail,
    resolve_clip_thumbnail_ui_safe,
)
from steempeg.ui.library.clip_poster_backfill import (
    ClipPosterBackfillWorker,
    ProgressivePosters,
    read_progressive_poster,
)
from steempeg.ui.library.scan_worker import LibraryScanWorker
from steempeg.ui.library.refresh_workers import ClipDurationBackfillWorker
from steempeg.library.scan import ScannedClip
from steempeg.library.clips_library_cache import (
    clips_from_library_cache,
    find_new_clip_rows_fast,
    save_clips_library_cache,
    seed_clips_from_health_cache,
)
from steempeg.core.dash import discovery, health, mpd
from steempeg.infra.locale_time import format_clip_date, format_clip_time, parse_clip_datetime_text
from steempeg.ui.pro_appearance import render_status_color
from steempeg.ui.library.grid_view import ClipCard
from steempeg.ui.message_dialog import steempeg_information
from steempeg.ui.library.clips_viewport import (
    _CLIP_EAGER_CARD_BUDGET_S,
    _CLIP_EAGER_CARD_GAP_MS,
    _clips_card_cell_size,
)
from steempeg.ui.library.clips_constants import (
    _CLIP_CURED_ROLE,
    _CLIP_HEALTH_ISSUES_ROLE,
    _CLIP_HEALTH_ROLE,
)


class LibraryClipsScanMixin:
    """Mixin slice extracted from ``steempeg.ui.library.controller.LibraryMixin``."""

    def _stop_library_scan(self):
        self._clips_eager_cards_pending = False
        self._scan_eager_card_cursor = None
        self._light_refresh_clips_requested = False
        self._light_refresh_clips_pruned = False
        worker = getattr(self, "_library_scan_worker", None)
        if worker is not None:
            if worker.isRunning():
                worker.requestInterruption()
                worker.wait(5000)
            self._library_scan_worker = None
        self._maybe_finish_refresh_visual_feedback()

    def _stop_clip_poster_backfill(self):
        posters = getattr(self, "_progressive_clip_posters", None)
        if posters is not None:
            posters.reset()
        self._clip_poster_pending = []
        worker = getattr(self, "_clip_poster_worker", None)
        self._clip_poster_worker = None
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(3000)

    def _prioritize_live_clip_paths(self, paths: list[str]) -> list[str]:
        """Viewport-live cards first, then the rest of the filtered set."""
        live = getattr(self, "_clip_live_paths", None)
        if not isinstance(live, set) or not live:
            return list(paths)
        head: list[str] = []
        tail: list[str] = []
        for path in paths:
            key = os.path.normcase(os.path.normpath(path))
            if key in live:
                head.append(path)
            else:
                tail.append(path)
        return head + tail

    def _schedule_clip_poster_backfill(self, *, include_hidden: bool = False):
        """Resolve missing card previews on the existing background poster worker."""
        if getattr(self, "_clips_progressive_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        if grid is None or not hasattr(self, "cache_dir"):
            return

        missing: list[str] = []
        for row in range(grid.count()):
            item = grid.item(row)
            if item.isHidden() and not include_hidden:
                continue
            card = grid.itemWidget(item)
            path = item.data(Qt.UserRole + 1)
            if path and isinstance(card, ClipCard) and not card.has_thumbnail():
                missing.append(str(path))
        self._enqueue_clip_poster_paths(missing)

    def _enqueue_clip_poster_paths(self, paths: list[str]) -> None:
        """Append paths for the eager and snapshot modes to the poster queue."""
        if not paths or not hasattr(self, "cache_dir"):
            return
        pending = getattr(self, "_clip_poster_pending", None)
        if not isinstance(pending, list):
            pending = []
            self._clip_poster_pending = pending
        seen = {os.path.normcase(os.path.normpath(p)) for p in pending}
        for path in paths:
            key = os.path.normcase(os.path.normpath(path))
            if key in seen:
                continue
            seen.add(key)
            pending.append(path)
        self._pump_clip_poster_queue()

    def _pump_clip_poster_queue(self) -> None:
        """Run a tiny poster batch so marquee ticks are not starved."""
        pending = getattr(self, "_clip_poster_pending", None)
        if not isinstance(pending, list) or not pending:
            return
        if not hasattr(self, "cache_dir") or getattr(self, "_clip_poster_worker", None) is not None:
            return
        batch = pending[:5]
        del pending[:5]
        self._clip_poster_worker = ClipPosterBackfillWorker(
            batch, self.cache_dir, self.ui
        )
        self._clip_poster_worker.poster_ready.connect(self._on_clip_poster_ready)
        self._clip_poster_worker.finished.connect(self._on_clip_poster_batch_done)
        self._clip_poster_worker.finished.connect(self._clip_poster_worker.deleteLater)
        self._clip_poster_worker.start()

    def _on_clip_poster_ready(self, clip_path: str, thumb_path: str):
        if self.sender() is not getattr(self, "_clip_poster_worker", None):
            return
        self._apply_clip_poster_thumb(clip_path, thumb_path)

    def _clips_posters(self) -> ProgressivePosters:
        posters = getattr(self, "_progressive_clip_posters", None)
        if posters is None:
            posters = self._progressive_clip_posters = ProgressivePosters(self.cache_dir, self.ui)
            posters.ready.connect(self._apply_clip_poster_thumb)
        return posters

    def _apply_clip_poster_thumb(self, clip_path: str, thumbnail: str | QImage) -> None:
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        key = self._clip_key(clip_path)
        if isinstance(thumbnail, QImage):
            # A prepared image can arrive before its widget exists. The cache
            # supplies it later, when the widget is built on the GUI thread.
            indexes = getattr(self, "_clips_poster_indexes", None)
            if not isinstance(indexes, dict):
                indexes = {}
                self._clips_poster_indexes = indexes
            index = indexes.get(key)
            if index is not None and index.isValid():
                item = grid.item(index.row())
                if item is not None and self._grid_item_clip_key(item) == key:
                    self._paint_clip_poster(item, thumbnail)
                    return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is not None and self._grid_item_clip_key(item) == key:
                    if grid.itemWidget(item) is not None:
                        indexes[key] = QPersistentModelIndex(grid.indexFromItem(item))
                        self._paint_clip_poster(item, thumbnail)
                    return
            return

        for i in range(grid.count()):
            item = grid.item(i)
            if self._grid_item_clip_key(item) == key:
                self._paint_clip_poster(item, thumbnail)
                break

    def _paint_clip_poster(self, item, thumbnail: str | QImage) -> None:
        grid = self.grid_clips
        card = grid.itemWidget(item)
        if card is None:
            return
        animate = (
            getattr(self, "_clips_progressive_active", False)
            and not getattr(self, "_clips_scan_active", False)
            and not card.has_thumbnail()
            and card.isVisible()
            and grid.viewport().rect().intersects(grid.visualItemRect(item))
        )
        scrolling = bool(getattr(self, "_clips_scroll_active", False))
        delay = 0 if (not animate or scrolling) else self._clip_card_cascade_delay_ms()
        if isinstance(thumbnail, QImage):
            card.set_thumbnail_image(thumbnail, animate=animate, delay_ms=delay)
        else:
            card.set_thumbnail(thumbnail, animate=animate, delay_ms=delay)
        if animate:
            self._clips_revealing_thumbnails.add(card)
        row = self._table_row_for_grid_item(item)
        title = self.ui.table_clips.item(row, 0) if row >= 0 else None
        dead = title is not None and self._row_display_health_level(title) == health.ClipHealth.DEAD.value
        card.set_unavailable(dead=dead, no_preview=not card.has_thumbnail())

    def _on_clip_poster_batch_done(self):
        if self.sender() is not getattr(self, "_clip_poster_worker", None):
            return
        self._clip_poster_worker = None
        pending = getattr(self, "_clip_poster_pending", None)
        if isinstance(pending, list) and pending:
            QTimer.singleShot(100, self._pump_clip_poster_queue)

    def full_refresh_clips_library(self):
        """ Refresh button: wipe the active filter, deselect the current clip/queue job,
        reset the player + settings panel, then rescan the folder from scratch. """
        # 1. Drop the remembered filter so the menu reopens at defaults and nothing stays hidden
        self._reset_clips_filter_memory()

        # 2. Reset the selected clip, the player surface and every settings tab
        if hasattr(self, 'close_current_clip'):
            self.close_current_clip()

        # 3. Drop the queue selection (the queued jobs themselves are kept)
        if hasattr(self, "_clear_queue_selection"):
            self._clear_queue_selection()
        else:
            self._selected_queue_job_id = None
        if hasattr(self, "refresh_render_queue_panel"):
            self.refresh_render_queue_panel()

        # 4. Rescan folders. Full Refresh forces ffprobe re-checks but keeps
        # viewport-lazy cards so the library unlocks immediately.
        self._stop_clip_poster_backfill()
        self._startup_refresh_steam_meta = True
        self.scan_clips(fast=False, force_health=True, lazy_cards=True)

    def _insert_scanned_clip_row(self, row: ScannedClip) -> int:
        """Append one scanned clip to the hidden table (+ grid card). Returns row index."""
        rows = getattr(self, "_library_clip_rows", None)
        if rows is None:
            rows = []
            self._library_clip_rows = rows
        rows.append(row)

        table = self.ui.table_clips
        row_position = table.rowCount()
        table.insertRow(row_position)

        # Local cache icons only — needed for filter pills. Never walk the Steam
        # library folder here (that was the Progressive UI hitch).
        icon = QIcon()
        if row.use_unknown_icon:
            from steempeg.infra.paths import get_resource_path

            unknown_icon = get_resource_path("unknown_icon.png")
            if os.path.isfile(unknown_icon):
                icon = QIcon(unknown_icon)
        elif row.app_id:
            icon = self.get_game_icon(row.app_id, allow_download=False)
            if icon.isNull() and row.icon_disk_path and os.path.isfile(
                row.icon_disk_path
            ):
                # icon_disk_path is under cache_dir when seeded from health/session.
                try:
                    cache_root = os.path.normcase(
                        os.path.normpath(getattr(self, "cache_dir", "") or "")
                    )
                    disk = os.path.normcase(os.path.normpath(row.icon_disk_path))
                    if cache_root and disk.startswith(cache_root):
                        icon = self._icon_from_disk(row.icon_disk_path, row.app_id)
                except OSError:
                    pass

        item_game = QTableWidgetItem(icon, row.game_name)
        item_game.setData(Qt.UserRole, row.full_path)
        if row.game_name.strip().lower() == "unknown":
            item_game.setToolTip(row.full_path)
        item_game.setData(_CLIP_HEALTH_ROLE, row.health_level)
        item_game.setData(_CLIP_HEALTH_ISSUES_ROLE, "\n".join(row.health_issues))
        self._sync_cured_role_on_item(item_game, row.full_path)
        table.setItem(row_position, 0, item_game)

        item_type = QTableWidgetItem(row.rec_type)
        item_type.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
        table.setItem(row_position, 1, item_type)

        item_date = QTableWidgetItem(row.date_display)
        item_date.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
        table.setItem(row_position, 2, item_date)

        item_duration = QTableWidgetItem(row.duration_str)
        item_duration.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
        table.setItem(row_position, 3, item_duration)

        self._append_grid_card_for_row(row_position)
        from steempeg.services.new_clip_trace import trace

        trace(row.full_path, "table-inserted", date=row.date_display,
              duration=row.duration_str, title=row.game_name)
        return row_position

    def _remove_library_clip_paths_from_ui(self, paths) -> int:
        """Drop listed clip folders from the table/grid/rows — disk untouched.

        Used when a better Steam session sibling appears (CLIP replaces FG/BG)
        or right after deleting clip folders, without rebuilding every ClipCard.
        Returns how many rows were removed.
        """
        norm_keys = {
            os.path.normcase(os.path.normpath(p)) for p in (paths or []) if p
        }
        if not norm_keys or not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return 0

        table = self.ui.table_clips
        rows_to_remove: list[int] = []
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.UserRole)
            if path and os.path.normcase(os.path.normpath(str(path))) in norm_keys:
                rows_to_remove.append(row)
        if not rows_to_remove:
            return 0

        rows = getattr(self, "_library_clip_rows", None)
        if rows is not None:
            self._library_clip_rows = [
                r
                for r in rows
                if os.path.normcase(os.path.normpath(r.full_path)) not in norm_keys
            ]

        table.setUpdatesEnabled(False)
        try:
            for row in reversed(rows_to_remove):
                table.removeRow(row)
        finally:
            table.setUpdatesEnabled(True)

        self._grid_anchor_item = None
        self._grid_anchor_index = -1
        live = getattr(self, "_clip_live_paths", None)
        if isinstance(live, set):
            live.difference_update(norm_keys)
        visual_selected = getattr(self, "_clips_visual_selected_rows", None)
        if isinstance(visual_selected, set):
            visual_selected.difference_update(norm_keys)

        grid = getattr(self, "grid_clips", None)
        if grid is not None:
            row_by_key: dict[str, int] = {}
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if item is None:
                    continue
                path = item.data(Qt.UserRole)
                if path:
                    row_by_key[os.path.normcase(os.path.normpath(str(path)))] = row

            grid.setUpdatesEnabled(False)
            was_blocked = grid.blockSignals(True)
            try:
                for i in range(grid.count() - 1, -1, -1):
                    gitem = grid.item(i)
                    if gitem is None:
                        continue
                    gpath = gitem.data(Qt.UserRole + 1)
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
                        gitem.setData(Qt.UserRole, new_row)
                        if card is not None and hasattr(card, "row_idx"):
                            card.row_idx = new_row
            finally:
                grid.blockSignals(was_blocked)
                grid.setUpdatesEnabled(True)

            if hasattr(self, "sync_clip_card_edge_roles"):
                QTimer.singleShot(0, self.sync_clip_card_edge_roles)
            if (
                getattr(self, "_clips_progressive_active", False)
                and hasattr(self, "_clips_refresh_viewport")
            ):
                QTimer.singleShot(0, self._clips_refresh_viewport)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        return len(rows_to_remove)

    def _purge_inferior_session_siblings(self) -> int:
        """Collapse clip_/bg_/fg_ duplicates already listed in the library UI."""
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return 0
        paths: list[str] = []
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.UserRole)
            if path:
                paths.append(str(path))
        dropped = session_duplicate_paths_to_drop(
            paths, preferred_roots=list(getattr(self, "clips_folders", None) or [])
        )
        if not dropped:
            return 0
        removed = self._remove_library_clip_paths_from_ui(dropped)
        if removed:
            logging.info(
                "Library: removed %d inferior Steam session sibling(s) (FG/BG under CLIP)",
                removed,
            )
            self._persist_clips_library_snapshot()
        return removed

    def _clip_card_footer_text(self, title: str, date_raw: str, duration: str) -> str:
        """Grid footer: ``date\\ntime • duration`` (omit empty / placeholder duration)."""
        if title.strip().lower() == "unknown":
            return "FG"
        lines = (date_raw or "").split("\n", 1)
        date_line = (lines[0] if lines else "").strip() or "Today"
        time_line = lines[1].strip() if len(lines) > 1 else ""
        dur = (duration or "").strip()
        if dur in ("--:--", "—", "--"):
            dur = ""
        if time_line and dur:
            return f"{date_line}\n{time_line} • {dur}"
        if time_line:
            return f"{date_line}\n{time_line}"
        if dur:
            return f"{date_line} • {dur}"
        return date_line

    def _append_grid_card_for_row(self, row: int) -> None:
        """Add one grid card for ``row`` without rebuilding the whole grid."""
        if not hasattr(self, "grid_clips") or not hasattr(self.ui, "table_clips"):
            return

        if (
            getattr(self, "_clips_scan_active", False)
            and getattr(self, "_clips_progressive_active", False)
            and not getattr(self, "_scan_append_new_only", False)
            and not getattr(self, "_publishing_scan_grid", False)
        ):
            deferred = getattr(self, "_scan_deferred_grid_rows", None)
            if deferred is not None or self._clips_first_screen_filled():
                if deferred is None:
                    deferred = []
                    self._scan_deferred_grid_rows = deferred
                deferred.append(row)
                return

        table = self.ui.table_clips
        title_item = table.item(row, 0)
        if not title_item:
            return
        clip_path = title_item.data(Qt.UserRole)

        from steempeg.ui.library import controller as _lib_ctrl

        item = QListWidgetItem(self.grid_clips)
        item.setSizeHint(_lib_ctrl._clips_card_cell_size(self))
        item.setData(Qt.UserRole, row)
        item.setData(Qt.UserRole + 1, clip_path)
        if table.isRowHidden(row):
            item.setHidden(True)

        if getattr(self, "_clips_progressive_active", False):
            # Materialize live quiet-appended clips right away (small batch),
            # keeping bulk scans / offline catch-up viewport-lazy.
            quiet_live = (
                bool(getattr(self, "_scan_append_new_only", False))
                and int(getattr(self, "_scan_inserted", 0) or 0) < 8
                and not table.isRowHidden(row)
            )
            if not quiet_live:
                # Placeholder only — ClipCard waits for viewport materialize.
                return
        self._attach_clip_card_to_grid_item(item)

    def _publish_deferred_scan_grid_rows(self) -> None:
        """Append off-screen scan placeholders once, keeping scan state intact."""
        rows = getattr(self, "_scan_deferred_grid_rows", None) or []
        self._scan_deferred_grid_rows = None
        self._publishing_scan_grid = True
        try:
            for row in rows:
                self._append_grid_card_for_row(row)
        finally:
            self._publishing_scan_grid = False

    def _table_row_for_grid_item(self, item) -> int:
        """Table row of the grid item's clip, matched by path (row ids go stale)."""
        table = self.ui.table_clips
        try:
            row = int(item.data(Qt.UserRole))
        except (TypeError, ValueError):
            row = -1
        key = self._grid_item_clip_key(item)
        if not key:
            return row if 0 <= row < table.rowCount() else -1
        if 0 <= row < table.rowCount():
            cell = table.item(row, 0)
            if cell is not None and self._clip_key(cell.data(Qt.UserRole)) == key:
                return row
        for r in range(table.rowCount()):
            cell = table.item(r, 0)
            if cell is not None and self._clip_key(cell.data(Qt.UserRole)) == key:
                item.setData(Qt.UserRole, r)
                return r
        return -1

    def _attach_clip_card_to_grid_item(self, item: QListWidgetItem) -> ClipCard | None:
        """Build / attach a ClipCard for an existing grid item (materialize path)."""
        if not hasattr(self, "grid_clips") or not hasattr(self.ui, "table_clips"):
            return None
        if item is None:
            return None
        existing = self.grid_clips.itemWidget(item)
        if isinstance(existing, ClipCard):
            return existing

        table = self.ui.table_clips
        row = self._table_row_for_grid_item(item)
        if row < 0:
            return None
        title_item = table.item(row, 0)
        date_item = table.item(row, 2)
        if not title_item:
            return None

        title = title_item.text() if title_item else "Unknown"
        date_raw = date_item.text() if date_item else "Today"
        time_item = table.item(row, 3)
        dur_str = time_item.text().strip() if time_item else ""
        footer_right = self._clip_card_footer_text(title.strip(), date_raw, dur_str)

        clip_path = title_item.data(Qt.UserRole) or item.data(Qt.UserRole + 1)
        health_color = None
        if title_item.data(_CLIP_CURED_ROLE):
            health_color = health.HEALTH_COLORS[health.ClipHealth.CURED]
        else:
            level = title_item.data(_CLIP_HEALTH_ROLE)
            if level:
                try:
                    health_color = health.HEALTH_COLORS[health.ClipHealth(level)]
                except ValueError:
                    health_color = health.HEALTH_COLORS[health.ClipHealth.DEAD]

        icon_path = ""
        thumb_path = ""
        thumb_image = None
        badge_text = "Clip"

        if clip_path:
            clip_folder_name = os.path.basename(str(clip_path))
            parts = clip_folder_name.split("_")

            if title.strip().lower() == "unknown":
                badge_text = "FG"
                from steempeg.infra.paths import get_resource_path

                unknown_icon = get_resource_path("unknown_icon.png")
                if os.path.isfile(unknown_icon):
                    icon_path = unknown_icon
            elif len(parts) > 0:
                prefix = parts[0].upper()
                if prefix in ["FG", "BG", "CLIP"]:
                    badge_text = prefix

            if not icon_path and len(parts) >= 2 and parts[1].isdigit():
                icon_path = games.game_icon_cache_path(self.cache_dir, parts[1])

            # Progressive / Skip: disk thumbs only — never ffmpeg-generate here.
            progressive = bool(getattr(self, "_clips_progressive_active", False))
            if getattr(self, "_scan_snapshot_restore", False):
                thumb_path = self._snapshot_local_poster_only(str(clip_path))
            elif progressive and not getattr(self, "_clips_eager_cards_pending", False):
                posters = self._clips_posters()
                key = self._clip_key(clip_path)
                thumb_image = posters.image(key)
                # The first shelf can display existing previews before ShowWindow.
                if thumb_image is None and not self.ui.isVisible():
                    thumb_image = read_progressive_poster(
                        resolve_clip_thumbnail_ui_safe(str(clip_path), self.cache_dir),
                        self.ui.devicePixelRatioF(),
                    )
                    posters.remember(key, thumb_image)
            elif getattr(self, "_clips_eager_cards_pending", False):
                thumb_path = resolve_clip_thumbnail_ui_safe(
                    str(clip_path), getattr(self, "cache_dir", None)
                )
            elif os.path.exists(str(clip_path)):
                thumb_path = resolve_clip_thumbnail(
                    str(clip_path), self.cache_dir, allow_generate=False
                )

        is_unknown_clip = title.strip().lower() == "unknown"
        item.setData(Qt.UserRole + 1, clip_path)

        queue_membership = None
        queue_mode = (
            not hasattr(self, "_queue_is_active") or bool(self._queue_is_active())
        )
        if clip_path and hasattr(self, "render_queue") and queue_mode:
            jobs = self.render_queue.find_all_by_clip_path(clip_path)
            if jobs:
                queue_membership = [
                    (int(j.queue_index), render_status_color(j.status, "#ffcc00"))
                    for j in jobs
                ]

        card = ClipCard(
            title.strip(),
            footer_right,
            badge_text,
            thumb_path,
            icon_path,
            row,
            health_color=health_color,
            round_icon=is_unknown_clip,
            on_left_click=lambda ev, grid_item=item: self._defer_grid_select_item(grid_item, ev),
            on_right_click=lambda ev, grid_item=item: self._handle_grid_card_context_menu(grid_item, ev),
            on_hover_preview_enter=(
                (lambda card, p=clip_path: self._card_hover_preview_controller().on_card_enter(card, p))
                if clip_path and hasattr(self, "_card_hover_preview_controller")
                else None
            ),
            on_hover_preview_leave=(
                (lambda card: self._card_hover_preview_controller().on_card_leave(card))
                if clip_path and hasattr(self, "_card_hover_preview_controller")
                else None
            ),
            card_size=getattr(self, "_clips_card_size", None),
            info_tip=f"{title.strip()}\n{footer_right}".strip(),
            thumb_image=thumb_image,
            tags=(
                self.item_tag_badges("clips", clip_path)
                if hasattr(self, "item_tag_badges")
                else ()
            ),
            note=(
                self.item_note_text("clips", clip_path)
                if hasattr(self, "item_note_text")
                else ""
            ),
        )
        from steempeg.services.new_clip_trace import trace

        trace(str(clip_path or ""), "card-created", date=date_raw, duration=dur_str,
              footer_input=footer_right, footer_label=card.date_lbl.text())
        if queue_membership:
            card.set_queue_badge(membership=queue_membership)
        is_dead = False
        if title_item is not None and not title_item.data(_CLIP_CURED_ROLE):
            level = title_item.data(_CLIP_HEALTH_ROLE)
            is_dead = level == health.ClipHealth.DEAD.value
        progressive_ready = (
            getattr(self, "_clips_progressive_active", False)
            and (
                not getattr(self, "_clips_scan_active", False)
                or bool(getattr(self, "_scan_append_new_only", False))
            )
        )
        if (
            getattr(self, "_scan_snapshot_restore", False)
            and not getattr(self, "_clips_progressive_active", False)
        ) or progressive_ready:
            card.set_unavailable(dead=is_dead, no_preview=False)
        else:
            card.set_unavailable(dead=is_dead, no_preview=not card.has_thumbnail())
        # setItemWidget shows the card at its current pos — place it first, or every
        # idle-fill card flashes at (0, 0) over the first card and steals its hover.
        card.setGeometry(self.grid_clips.visualItemRect(item))
        self.grid_clips.setItemWidget(item, card)
        if getattr(self, "_clips_progressive_active", False) and clip_path:
            indexes = getattr(self, "_clips_poster_indexes", None)
            if not isinstance(indexes, dict):
                indexes = {}
                self._clips_poster_indexes = indexes
            indexes[self._clip_key(clip_path)] = QPersistentModelIndex(
                self.grid_clips.indexFromItem(item)
            )
        self._fade_in_new_card(card, item)

        # Progressive rematerialize / Size rebuild must re-apply the purple ring —
        # new ClipCards start unselected while `_clips_visual_selected_rows` can
        # still claim this row (early-return then leaves a ghost on the old widget).
        try:
            want = False
            if (
                getattr(self, "_library_panel_mode", "clips") == "clips"
                and hasattr(self.ui, "table_clips")
            ):
                want = self._clip_key(clip_path) in self._table_selected_clip_keys()
            card.set_selected(want)
        except Exception:
            pass

        live = getattr(self, "_clip_live_paths", None)
        if not isinstance(live, set):
            live = set()
            self._clip_live_paths = live
        if clip_path:
            live.add(os.path.normcase(os.path.normpath(str(clip_path))))
        return card

    def refresh_library_datetime_displays(self) -> None:
        """Reformat clip/rendered date cells from stamps — no folder rescan."""
        from datetime import datetime

        from steempeg.library.scan import clip_folder_recorded_at
        from steempeg.ui.library.grid_view import ClipCard

        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is not None:
            for row in range(table.rowCount()):
                name_item = table.item(row, 0)
                date_item = table.item(row, 2)
                if name_item is None or date_item is None:
                    continue
                path = name_item.data(Qt.UserRole)
                dt = clip_folder_recorded_at(path) if path else None
                if dt is None:
                    raw = (date_item.text() or "").replace("\n", " at ")
                    qdt = parse_clip_datetime_text(raw)
                    if qdt is None:
                        continue
                    dt = datetime(
                        qdt.date().year(),
                        qdt.date().month(),
                        qdt.date().day(),
                        qdt.time().hour(),
                        qdt.time().minute(),
                        qdt.time().second(),
                    )
                new_date = format_clip_date(dt)
                new_time = format_clip_time(dt)
                date_item.setText(f"{new_date}\n{new_time}")

                dur_item = table.item(row, 3)
                dur = dur_item.text() if dur_item else ""
                title = (name_item.text() or "").strip()
                footer = self._clip_card_footer_text(title, f"{new_date}\n{new_time}", dur)

                grid = getattr(self, "grid_clips", None)
                if grid is not None:
                    for i in range(grid.count()):
                        gitem = grid.item(i)
                        if gitem is None or gitem.data(Qt.UserRole) != row:
                            continue
                        card = grid.itemWidget(gitem)
                        if isinstance(card, ClipCard):
                            card.set_date_footer(footer)
                        break

        # Rendered videos — reformat from file mtime (stored or live).
        rendered = getattr(self, "table_rendered", None)
        if rendered is not None:
            for row in range(rendered.rowCount()):
                name_item = rendered.item(row, 0)
                date_item = rendered.item(row, 2)
                if name_item is None or date_item is None:
                    continue
                path = name_item.data(Qt.ItemDataRole.UserRole)
                mtime = date_item.data(Qt.ItemDataRole.UserRole)
                dt = None
                if mtime:
                    try:
                        dt = datetime.fromtimestamp(float(mtime))
                    except (TypeError, ValueError, OSError):
                        dt = None
                if dt is None and path and os.path.isfile(path):
                    try:
                        dt = datetime.fromtimestamp(os.path.getmtime(path))
                    except OSError:
                        dt = None
                if dt is None:
                    continue
                new_date = format_clip_date(dt)
                new_time = format_clip_time(dt)
                date_item.setText(f"{new_date}\n{new_time}")
                date_item.setData(Qt.ItemDataRole.UserRole, float(dt.timestamp()))
                size_item = rendered.item(row, 3)
                size_str = size_item.text() if size_item else ""
                is_unknown = (name_item.text() or "").strip().lower().startswith("unknown")
                footer = (
                    f"Unknown • {size_str}"
                    if is_unknown
                    else f"{new_date}\n{new_time} • {size_str}"
                )
                grid_r = getattr(self, "grid_rendered", None)
                if grid_r is not None:
                    for i in range(grid_r.count()):
                        gitem = grid_r.item(i)
                        if gitem is None or gitem.data(Qt.ItemDataRole.UserRole) != row:
                            continue
                        card = grid_r.itemWidget(gitem)
                        if card is not None and hasattr(card, "set_date_footer"):
                            card.set_date_footer(footer)
                        elif card is not None and hasattr(card, "date_lbl"):
                            card.date_lbl.setText(footer)
                        break

        self._refresh_selected_clip_header_datetime()

    def _refresh_selected_clip_header_datetime(self) -> None:
        """Update player header / Clip info date line for the active selection."""
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return
        row = table.currentRow()
        if row < 0:
            return
        name_item = table.item(row, 0)
        date_item = table.item(row, 2)
        if name_item is None or date_item is None:
            return
        date_part, _, time_part = (date_item.text() or "").partition("\n")
        dur_item = table.item(row, 3)
        duration = dur_item.text() if dur_item else ""
        try:
            from steempeg.ui.player_header_layout import set_player_header_game_text

            set_player_header_game_text(
                self,
                title=(name_item.text() or "").strip(),
                date=date_part.strip(),
                time=time_part.strip(),
                duration=duration,
            )
        except Exception:
            logging.exception("header datetime refresh failed")

    def refresh_portable_clip_queue_badges(self) -> None:
        """Update queue # overlays on clip grid cards (desktop + portable)."""
        self.refresh_clip_queue_badges()

    def refresh_clip_queue_badges(self) -> None:
        """Update queue # overlays without rebuilding the grid.

        Hidden while Left (``_queue_scheme_deferred`` / not ``_queue_is_active``);
        restored on Resume when jobs still match.
        """
        grid = getattr(self, "grid_clips", None)
        if grid is None or not hasattr(self, "render_queue"):
            return

        # Leave keeps jobs but drops queue-mode chrome — including ClipCard circles.
        show_badges = True
        if hasattr(self, "_queue_is_active"):
            show_badges = bool(self._queue_is_active())

        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            card = grid.itemWidget(item)
            if not isinstance(card, ClipCard):
                continue
            clip_path = item.data(Qt.UserRole + 1)
            if not clip_path or not show_badges:
                card.set_queue_badge(None)
                continue
            jobs = self.render_queue.find_all_by_clip_path(clip_path)
            if not jobs:
                card.set_queue_badge(None)
            else:
                card.set_queue_badge(
                    membership=[
                        (int(j.queue_index), render_status_color(j.status, "#ffcc00"))
                        for j in jobs
                    ]
                )

    def _clip_grid_column_count_for(self, grid) -> int:
        if grid is None:
            return 1
        viewport_w = max(1, grid.viewport().width())
        spacing = max(0, int(grid.spacing()))
        cell = max(1, _clips_card_cell_size(self).width())
        return max(1, (viewport_w + spacing) // (cell + spacing))

    def _ensure_clip_edge_role_hooks(self) -> None:
        """Re-shelf ClipCards when the grid scrollbar moves (viewport flush)."""
        if getattr(self, "_clip_edge_role_timer", None) is None:
            parent = getattr(self, "ui", None)
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.setInterval(16)
            timer.timeout.connect(self.sync_clip_card_edge_roles)
            self._clip_edge_role_timer = timer
        connected = getattr(self, "_clip_edge_role_bars", None)
        if connected is None:
            connected = set()
            self._clip_edge_role_bars = connected
        for name in ("grid_clips", "grid_rendered"):
            grid = getattr(self, name, None)
            if grid is None:
                continue
            bar = grid.verticalScrollBar()
            if bar is None or id(bar) in connected:
                continue
            bar.valueChanged.connect(self._schedule_clip_card_edge_sync)
            connected.add(id(bar))

    def _schedule_clip_card_edge_sync(self, *_args) -> None:
        self._ensure_clip_edge_role_hooks()
        timer = getattr(self, "_clip_edge_role_timer", None)
        if timer is not None:
            timer.start()

    def sync_clip_card_edge_roles(self) -> None:
        """SteempegUI: square shelf flush on the rows kissing the panel.

        First/last *on-screen* rows, not first/last in the filtered dataset —
        otherwise a last-row card keeps a square bottom after filters move it
        into the middle, and the row on the panel floor stays fully round.
        """
        from steempeg.ui.clip_card_style import (
            CARD_STYLE_STEEMPEG_UI,
            get_clip_card_style,
        )
        from steempeg.ui.library.grid_view import ClipCard

        self._ensure_clip_edge_role_hooks()
        shelf = get_clip_card_style() == CARD_STYLE_STEEMPEG_UI

        for grid_name in ("grid_clips", "grid_rendered"):
            grid = getattr(self, grid_name, None)
            if grid is None:
                continue
            if shelf:
                # Only force layout when visualRects are still empty — calling
                # doItemsLayout on every edge sync (startup ×3) stuttered marquees.
                need_layout = False
                for i in range(min(grid.count(), 8)):
                    item = grid.item(i)
                    if item is None or item.isHidden():
                        continue
                    idx = grid.indexFromItem(item)
                    if not idx.isValid():
                        continue
                    vr = grid.visualRect(idx)
                    if vr.width() <= 0 or vr.height() <= 0:
                        need_layout = True
                        break
                if need_layout:
                    try:
                        grid.doItemsLayout()
                    except Exception:
                        pass
            vp = grid.viewport()
            vp_rect = vp.rect() if vp is not None else QRect()
            spacing = max(0, int(grid.spacing()))
            cell_h = max(1, _clips_card_cell_size(self).height() + spacing)
            on_screen: list[tuple[int, ClipCard]] = []
            off_screen: list = []
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None or item.isHidden():
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                if not shelf:
                    off_screen.append(card)
                    continue
                idx = grid.indexFromItem(item)
                vr = grid.visualRect(idx) if idx.isValid() else QRect()
                if vr.width() <= 0 or vr.height() <= 0:
                    off_screen.append(card)
                    continue
                if vp_rect.isValid() and not vr.intersects(vp_rect):
                    off_screen.append(card)
                    continue
                on_screen.append((int(vr.y()), card))
            for card in off_screen:
                card.set_edge_role("mid")
            if not shelf or not on_screen:
                continue
            buckets: dict[int, list] = {}
            for y, card in on_screen:
                buckets.setdefault(y // cell_h, []).append(card)
            keys = sorted(buckets)
            top_k, bot_k = keys[0], keys[-1]
            for key, row_cards in buckets.items():
                if top_k == bot_k:
                    role = "both"
                elif key == top_k:
                    role = "top"
                elif key == bot_k:
                    role = "bottom"
                else:
                    role = "mid"
                for card in row_cards:
                    card.set_edge_role(role)

    def refresh_clip_card_styles(self, style: str | None = None) -> str:
        """Apply SteempegUI / Square / Round chrome across Clips + Rendered grids."""
        from steempeg.ui.clip_card_style import get_clip_card_style, set_clip_card_style
        from steempeg.ui.library.grid_view import ClipCard

        if style is not None:
            set_clip_card_style(style)
        applied = get_clip_card_style()
        for grid_name in ("grid_clips", "grid_rendered"):
            grid = getattr(self, grid_name, None)
            if grid is None:
                continue
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if isinstance(card, ClipCard):
                    card.reapply_card_style()
        self.sync_clip_card_edge_roles()
        return applied

    def _notify_update_center_library_ready(self) -> None:
        if getattr(self, "_active_update_center", None) is not None:
            QTimer.singleShot(0, self.ui, self._resume_update_center_after_clip_scan)

    def _sync_library_scan_interaction_lock(self, *, busy: bool) -> None:
        """Roskomnadzor mode: while clips are loading, freeze Queue + Clips Manager."""
        enabled = not busy
        wait_tip = "Wait until library finishes loading…"
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None:
            try:
                panel.setEnabled(enabled)
            except RuntimeError:
                pass
        sidebar = getattr(self, "_portable_queue_sidebar", None)
        if sidebar is not None:
            try:
                sidebar.setEnabled(enabled)
            except RuntimeError:
                pass
        for name in ("btn_portable_render",):
            btn = getattr(self, name, None)
            if btn is not None:
                try:
                    btn.setEnabled(enabled)
                except RuntimeError:
                    pass
        # Choose a Clip stays clickable during scan so the user can open the sheet
        # and see the grayed library; grid/table remain locked below.
        hold_visual_lock = not busy and getattr(self, "_refresh_visual_active", False)
        if not hold_visual_lock:
            for name in ("grid_clips", "table_clips"):
                w = getattr(self, name, None) or getattr(getattr(self, "ui", None), name, None)
                if w is not None:
                    try:
                        w.setEnabled(enabled)
                    except RuntimeError:
                        pass
            # Sorting + Filters are unsafe while the clips table is rebuilding.
            combo = getattr(self, "combo_sort", None)
            if combo is not None:
                try:
                    combo.setEnabled(enabled)
                    combo.setToolTip("" if enabled else wait_tip)
                except RuntimeError:
                    pass
            pill = getattr(self, "btn_filter_pill", None)
            if pill is not None:
                try:
                    pill.setEnabled(enabled)
                    pill.setToolTip("Filters" if enabled else wait_tip)
                except RuntimeError:
                    pass
        if busy:
            btn_refresh = getattr(self, "btn_refresh", None)
            if btn_refresh is not None and hasattr(btn_refresh, "set_busy"):
                try:
                    btn_refresh.set_busy(True)
                except RuntimeError:
                    pass
        if not busy:
            self._schedule_filter_menu_prepare()
            self._notify_update_center_library_ready()
            if not getattr(self, "_refresh_visual_active", False):
                any_busy = (
                    self._any_user_refresh_running()
                    if hasattr(self, "_any_user_refresh_running")
                    else False
                )
                if not any_busy:
                    btn_refresh = getattr(self, "btn_refresh", None)
                    if btn_refresh is not None and hasattr(btn_refresh, "set_busy"):
                        try:
                            btn_refresh.set_busy(False)
                        except RuntimeError:
                            pass
        if busy:
            for attr in ("filter_menu", "rendered_filter_menu"):
                menu = getattr(self, attr, None)
                if menu is not None:
                    try:
                        menu.hide()
                        menu.deleteLater()
                    except RuntimeError:
                        pass
                    setattr(self, attr, None)
        picker = getattr(self, "folder_picker", None)
        if picker is not None and hasattr(picker, "set_busy"):
            try:
                # Quiet top-ups keep the shelf unlocked; root mutations stay guarded.
                picker_busy = bool(busy) and not getattr(
                    self, "_scan_append_new_only", False
                )
                if not picker_busy and getattr(self, "_progressive_clips_worker", None) is not None:
                    picker_busy = True
                picker.set_busy(picker_busy)
                picker.main_btn.setEnabled(not self._library_folder_changes_locked())
            except RuntimeError:
                pass
        try:
            from steempeg.ui.portable.chrome import sync_portable_library_scan_badge

            if busy:
                inserted = int(getattr(self, "_scan_inserted", 0) or 0)
                total = int(getattr(self, "_scan_total", 0) or 0)
                if total > 0 and inserted > 0:
                    pct = min(99.0, 100.0 * inserted / total)
                    sync_portable_library_scan_badge(self, percent=pct, searching=False)
                else:
                    sync_portable_library_scan_badge(self, searching=True)
            else:
                sync_portable_library_scan_badge(self, clear=True)
        except Exception:
            pass

    def _clips_library_accepts_selection(self) -> bool:
        return not getattr(self, "_clips_scan_active", False)

    def _library_scan_status_active(self, source: str) -> bool:
        """Only the visible library panel drives the footer — except during startup."""
        if getattr(self, "_startup_library_scan_active", False):
            if source == "clips" and getattr(self, "_clips_scan_active", False):
                return True
            if source == "rendered" and getattr(self, "_rendered_scan_active", False):
                return True
            return False
        return getattr(self, "_library_panel_mode", "clips") == source

    def _maybe_start_deferred_rendered_scan(self) -> None:
        if not getattr(self, "_defer_rendered_scan_until_clips_done", False):
            return
        self._defer_rendered_scan_until_clips_done = False
        if hasattr(self, "scan_rendered_outputs"):
            self.scan_rendered_outputs()

    def _on_scan_discovering(self, total: int, generation: int) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            return
        # Progress should reflect real UI insert, not just worker scan speed.
        if total > 0:
            self._scan_total = int(total)
            self._scan_inserted = 0
        # Quiet Skip top-up: stay Ready until something new actually appears.
        if getattr(self, "_scan_append_new_only", False):
            if total <= 0:
                return
            if hasattr(self, "update_status_indicator"):
                self.update_status_indicator(
                    f"Found {total} new clip(s)", "busy", scan_phase="search"
                )
            return
        if hasattr(self, "update_status_indicator") and getattr(self, "_clips_scan_active", False):
            if total <= 0:
                self.update_status_indicator("Searching for clips…", "busy", scan_phase="search")
            else:
                self.update_status_indicator(f"Found {total} clips", "busy", scan_phase="search")
            try:
                from steempeg.ui.portable.chrome import sync_portable_library_scan_badge

                sync_portable_library_scan_badge(self, searching=True)
            except Exception:
                pass

    def _on_scan_clip_ready(self, row: ScannedClip, index: int, total: int, generation: int) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            return
        # Insert in small batches on a timer so the UI stays smooth and clips appear
        # 1-by-1 instead of stalling then dropping big chunks.
        pending = getattr(self, "_scan_pending_rows", None)
        if pending is None:
            pending = []
            self._scan_pending_rows = pending
        pending.append((row, index, total))

        if not getattr(self, "_scan_flush_scheduled", False):
            self._scan_flush_scheduled = True
            QTimer.singleShot(0, lambda g=generation: self._flush_scanned_clips(g))

    def _flush_scanned_clips(self, generation: int) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            self._scan_flush_scheduled = False
            self._scan_pending_rows = []
            self._scan_finalize_pending = None
            return

        self._scan_flush_scheduled = False
        pending = getattr(self, "_scan_pending_rows", [])
        if not pending:
            finalize = getattr(self, "_scan_finalize_pending", None)
            if finalize is not None:
                stats, gen, announce = finalize
                if gen == getattr(self, "_scan_generation", 0):
                    self._scan_finalize_pending = None
                    self._finalize_scan_finished(stats, gen, announce)
            return

        if getattr(self, "_scan_snapshot_restore", False):
            batch = 12
        elif getattr(self, "_clips_progressive_active", False):
            # Placeholders only — cheap enough for bigger batches.
            batch = 64
        else:
            batch = 4
        inserted_before = int(getattr(self, "_scan_inserted", 0))
        n = min(batch, len(pending))
        last_row = None

        table = getattr(self.ui, "table_clips", None)
        grid = getattr(self, "grid_clips", None)
        if table is not None:
            table.setUpdatesEnabled(False)
        try:
            for _ in range(n):
                row, index, total = pending.pop(0)
                if getattr(self, "_scan_append_new_only", False):
                    # Drop FG/BG already listed for this Steam session before CLIP lands
                    # (including CLIP packages whose nested FG stamp differs).
                    existing_rows = getattr(self, "_library_clip_rows", None) or []
                    existing_paths = [str(r.full_path) for r in existing_rows]
                    dropped = session_duplicate_paths_to_drop(
                        existing_paths + [row.full_path],
                        preferred_roots=list(
                            getattr(self, "clips_folders", None) or []
                        ),
                    )
                    losers = [
                        p
                        for p in dropped
                        if os.path.normpath(p) != os.path.normpath(row.full_path)
                    ]
                    if losers:
                        self._remove_library_clip_paths_from_ui(losers)
                self._insert_scanned_clip_row(row)
                last_row = row
        finally:
            if table is not None:
                table.setUpdatesEnabled(True)
            # Qt coalesces painting until this callback returns. Toggling grid
            # updates invalidates every existing card/effect for each scan tick.
            # Leave its current paint state alone when appending new items.

        self._scan_inserted = inserted_before + n
        if (
            last_row is not None
            and hasattr(self, "update_status_indicator")
            and getattr(self, "_clips_scan_active", False)
            and not getattr(self, "_scan_append_new_only", False)
        ):
            inserted = inserted_before + n
            self._scan_inserted = inserted
            denom = int(getattr(self, "_scan_total", 0) or 0) or inserted or 1
            label = last_row.game_name.strip() or os.path.basename(last_row.full_path)
            pct = int(100 * inserted / denom) if denom else 0
            if inserted >= denom and getattr(self, "_scan_finalize_pending", None) is None:
                pct = min(pct, 99)
            verb = (
                "Restoring"
                if getattr(self, "_scan_snapshot_restore", False)
                else "Loading"
            )
            self.update_status_indicator(
                f"{verb} {inserted}/{denom} — {label} ({pct}%)",
                "busy",
                scan_phase="loading",
            )
            try:
                from steempeg.ui.portable.chrome import sync_portable_library_scan_badge

                sync_portable_library_scan_badge(self, percent=float(pct), searching=False)
            except Exception:
                pass

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        self._schedule_clip_card_edge_sync()
        # Build ClipCards for the first screen only. Later rows stay placeholders
        # until they scroll into view. One paint per batch, not per clip.
        if getattr(self, "_clips_progressive_active", False) and not self._clips_first_screen_filled():
            # Do not restart the timer. A batch every 20ms was postponing the
            # 50ms build forever, so the grid stayed empty until a stall.
            self._schedule_clips_viewport_refresh(50, keep=True)

        if pending:
            self._scan_flush_scheduled = True
            # Yield so maximize / density layout can paint between batches.
            delay = (
                0
                if getattr(self, "_scan_snapshot_restore", False)
                else (4 if getattr(self, "_clips_progressive_active", False) else 20)
            )
            QTimer.singleShot(delay, lambda g=generation: self._flush_scanned_clips(g))
            return

        # pending is empty; finalization is handled at the top of this method.
        finalize = getattr(self, "_scan_finalize_pending", None)
        if finalize is not None:
            stats, gen, announce = finalize
            if gen == getattr(self, "_scan_generation", 0):
                self._scan_finalize_pending = None
                self._finalize_scan_finished(stats, gen, announce)
                QTimer.singleShot(0, self.sync_clip_card_edge_roles)
                QTimer.singleShot(50, self.sync_clip_card_edge_roles)

    def _release_clips_grid_updates(self, grid=None) -> None:
        """Allow the Clips grid to paint again after a batch insert.

        Updates are turned off only while the rows go in, so one batch does not
        repaint once per clip. They come back before the function returns.
        Leaving them off blanked the cards that were already on screen.
        """
        if grid is None:
            grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        try:
            grid.setUpdatesEnabled(True)
        except RuntimeError:
            pass

    def _on_scan_finished(self, stats, generation: int, announce_duplicates: bool) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            return

        # Discovery count can include folders that fail health/parse; use the real total.
        if int(stats.clip_count) > 0:
            self._scan_total = int(stats.clip_count)

        # Do not mark the scan as finished until the UI insertion queue drains.
        # Otherwise unrelated "Ready" updates reset the progress bar mid-load.
        pending = getattr(self, "_scan_pending_rows", [])
        if pending or getattr(self, "_scan_flush_scheduled", False):
            self._scan_finalize_pending = (stats, generation, announce_duplicates)
            return

        self._finalize_scan_finished(stats, generation, announce_duplicates)

    def _prepare_all_scan_cards(self, stats, generation: int, announce_duplicates: bool) -> None:
        """Finish eager scans in GUI-sized slices before unlocking the library."""
        if generation != getattr(self, "_scan_generation", 0):
            return
        if not getattr(self, "_clips_eager_cards_pending", False):
            return
        grid = getattr(self, "grid_clips", None)
        cursor = getattr(self, "_scan_eager_card_cursor", None)
        if cursor is None:
            # Keep the first screen stable throughout scanning. Publish all
            # remaining slots once, then populate them without viewport gating.
            self._publish_deferred_scan_grid_rows()
            self._stop_clips_idle_fill()
            self._clips_progressive_active = False
            self._scan_eager_card_cursor = 0
            if grid is not None and grid.count():
                if hasattr(self, "update_status_indicator"):
                    self.update_status_indicator(
                        f"Preparing cards 0/{grid.count()} (0%)", "busy", scan_phase="loading"
                    )
                QTimer.singleShot(
                    _CLIP_EAGER_CARD_GAP_MS,
                    lambda: self._prepare_all_scan_cards(stats, generation, announce_duplicates),
                )
                return
            cursor = 0
        total = grid.count() if grid is not None else 0
        previous = cursor
        deadline = time.perf_counter() + _CLIP_EAGER_CARD_BUDGET_S
        while cursor < total:
            item = grid.item(cursor)
            if grid.itemWidget(item) is None:
                self._attach_clip_card_to_grid_item(item)
            cursor += 1
            if time.perf_counter() >= deadline:
                break
        self._scan_eager_card_cursor = cursor
        if cursor < total:
            if cursor * 25 // total != previous * 25 // total and hasattr(self, "update_status_indicator"):
                self.update_status_indicator(
                    f"Preparing cards {cursor}/{total} ({cursor * 100 / total:.1f}%)",
                    "busy", scan_phase="loading",
                )
            QTimer.singleShot(
                _CLIP_EAGER_CARD_GAP_MS,
                lambda: self._prepare_all_scan_cards(stats, generation, announce_duplicates),
            )
            return
        self._clips_eager_cards_pending = False
        self._scan_eager_card_cursor = None
        self._finalize_scan_finished(stats, generation, announce_duplicates)

    def _finalize_scan_finished(self, stats, generation: int, announce_duplicates: bool) -> None:
        """Run the original scan-finished logic once both worker + UI insert are done."""
        if generation != getattr(self, "_scan_generation", 0):
            return
        if getattr(self, "_clips_eager_cards_pending", False):
            self._prepare_all_scan_cards(stats, generation, announce_duplicates)
            return
        self._release_clips_grid_updates()
        # Once the first screen is populated, keep its item model stable while
        # the worker scans off-screen clips. Publish the remaining placeholders
        # together before the final sort, rather than relaying the shelf per +1.
        self._publish_deferred_scan_grid_rows()

        worker = getattr(self, "_library_scan_worker", None)
        if worker is not None:
            self._ensure_clip_health_cache()
            self._clip_health_cache.update(worker.health_cache)
            self._save_clip_health_cache()
            for app_id, name in worker.game_names_cache.items():
                if app_id not in self.game_names_cache:
                    self.game_names_cache[app_id] = name
            if worker.game_names_cache:
                self.save_json_cache()
        self._library_scan_worker = None

        quiet_append = bool(getattr(self, "_scan_append_new_only", False))
        light_req = bool(getattr(self, "_light_refresh_clips_requested", False))
        light_pruned = bool(getattr(self, "_light_refresh_clips_pruned", False))
        self._light_refresh_clips_requested = False
        self._light_refresh_clips_pruned = False
        added_count = int(getattr(stats, "clip_count", 0) or 0)
        do_steam_meta = bool(getattr(self, "_startup_refresh_steam_meta", False))
        # Lazy Refresh borrows Progressive's viewport cards but is still a full scan
        # (real durations, poster/icon backfill) — only launch Progressive skips those.
        lazy_refresh = bool(getattr(self, "_clips_refresh_lazy", False))
        self._clips_refresh_lazy = False
        progressive_launch = (
            bool(getattr(self, "_clips_progressive_active", False)) and not lazy_refresh
        )
        # Custom apply_sorting owns order — Qt auto-sort must stay off (see apply_sorting).
        self.ui.table_clips.setSortingEnabled(False)
        self.ui.table_clips.horizontalHeader().setSectionsClickable(False)
        # Snapshot order is already the last-session order — never re-apply
        # Default sort on Skip restore (that alone made Skip feel like a rescan).
        snapshot_restore = bool(getattr(self, "_scan_snapshot_restore", False))
        if quiet_append and added_count == 0:
            pass
        elif not snapshot_restore:
            self.apply_clips_sorting()
        else:
            if hasattr(self, "fast_sync_grid"):
                self.fast_sync_grid()

        if quiet_append and added_count > 0:
            # CLIP often appears after FG for the same Steam session — drop the loser.
            self._purge_inferior_session_siblings()
        if (
            not quiet_append
            and not snapshot_restore
            and not progressive_launch
        ):
            # Full startup will re-download all icons shortly — skip the
            # missing-only backfill (would race / duplicate CDN work).
            if not do_steam_meta:
                self._backfill_missing_game_icons()
            self._schedule_clip_poster_backfill()
        elif quiet_append and added_count > 0:
            if getattr(self, "_clips_progressive_active", False):
                if hasattr(self, "_schedule_clips_viewport_refresh"):
                    self._schedule_clips_viewport_refresh(0)
            elif hasattr(self, "_schedule_clip_poster_backfill"):
                self._schedule_clip_poster_backfill()

        if not (quiet_append and added_count == 0):
            self._persist_clips_library_snapshot()
        self._scan_append_new_only = False
        self._scan_snapshot_restore = False
        want_append = bool(getattr(self, "_snapshot_append_new_after", False))
        self._snapshot_append_new_after = False

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        if not getattr(self, "_preview_clip_path", None):
            self._saved_clips_selection_path = ""
            if hasattr(self, "_clear_clips_selection_visual"):
                self._clear_clips_selection_visual()

        will_scan_rendered = getattr(self, "_defer_rendered_scan_until_clips_done", False)
        self._clips_scan_active = False
        self._sync_library_scan_interaction_lock(busy=False)
        self._maybe_finish_refresh_visual_feedback()
        if hasattr(self, "update_status_indicator"):
            if not will_scan_rendered:
                if getattr(self, "_startup_library_scan_active", False) and hasattr(self, "preload_render_history"):
                    self._startup_library_scan_active = False
                    self.preload_render_history(announce=True)
                else:
                    self.update_status_indicator("Ready", "ready")
            else:
                self.update_status_indicator("Clips loaded — scanning rendered files…", "busy", scan_phase="search")

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        self._maybe_start_deferred_rendered_scan()

        if do_steam_meta:
            self._startup_refresh_steam_meta = False
            # List is up; icons then names follow on background workers.
            QTimer.singleShot(0, self._start_startup_steam_meta_refresh)
        elif (
            (not quiet_append or snapshot_restore)
            or (quiet_append and added_count > 0 and not light_req)
        ):
            QTimer.singleShot(0, lambda: self._start_startup_steam_meta_refresh(icons_only=True))

        QTimer.singleShot(0, self._sync_library_scrollbars)
        if (
            getattr(self, "_library_panel_mode", "") == "screenshots"
            and hasattr(self, "_schedule_screenshots_grid_reflow")
        ):
            # Scan unlock / scrollbar policy settle can leave IconMode at 2 cols.
            QTimer.singleShot(0, lambda: self._schedule_screenshots_grid_reflow(0))
            QTimer.singleShot(80, lambda: self._schedule_screenshots_grid_reflow(0))

        if snapshot_restore and want_append:
            # Quiet top-up long after paint — must not compete with first frame.
            QTimer.singleShot(2500, self._append_new_clips_only)
        if quiet_append:
            if added_count > 0:
                # New folders often land before MPD duration is written — backfill
                # after a short settle, then once more for still-recording clips.
                QTimer.singleShot(800, lambda: self._schedule_clip_duration_backfill(live_only=False))
                QTimer.singleShot(5000, lambda: self._schedule_clip_duration_backfill(live_only=False))
        elif progressive_launch:
            # Progressive discover paints ``--:--`` placeholders; durations are
            # filled from MPD after discover finishes (see progressive finished).
            pass
        elif snapshot_restore:
            QTimer.singleShot(400, self._schedule_clip_duration_backfill)
        else:
            QTimer.singleShot(0, self._schedule_clip_duration_backfill)

        if announce_duplicates and stats.duplicate_count:
            noun = "duplicate" if stats.duplicate_count == 1 else "duplicates"
            steempeg_information(
                self.ui,
                "Duplicate clips ignored",
                f"Ignored {stats.duplicate_count} {noun} across folders.\n\n"
                "The same clip was found in more than one library folder; only one "
                "copy is shown (the primary library folder wins).",
            )
            logging.info(
                "Library scan ignored %d session duplicate(s) across folders",
                stats.duplicate_count,
            )

        if hasattr(self, "sync_library_filter_view") and (
            not quiet_append or added_count > 0 or light_pruned
        ):
            self.sync_library_filter_view()

        if getattr(self, "_clips_progressive_active", False) and hasattr(
            self, "_schedule_clips_viewport_refresh"
        ):
            self._schedule_clips_viewport_refresh(0)

        logging.info(
            "Library scan: roots=%s clips=%d healthy=%d issues=%d dead=%d "
            "ignored_duplicates=%d fast=%s quiet_append=%s snapshot=%s",
            stats.library_roots,
            stats.clip_count,
            stats.health_counts.get("healthy", 0),
            stats.health_counts.get("issues", 0),
            stats.health_counts.get("dead", 0),
            stats.duplicate_count,
            stats.fast,
            quiet_append,
            snapshot_restore,
        )

    def _on_scan_error(self, message: str, generation: int) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            return
        if getattr(getattr(self, "_startup_measurement", None), "result", True) is None:
            self._startup_metrics_failed = True
        self._clips_eager_cards_pending = False
        self._scan_eager_card_cursor = None
        self._light_refresh_clips_requested = False
        self._light_refresh_clips_pruned = False
        self._library_scan_worker = None
        self._startup_refresh_steam_meta = False
        logging.error("Library scan failed: %s", message)
        self._clips_refresh_lazy = False
        self._publish_deferred_scan_grid_rows()
        self._release_clips_grid_updates()
        self._clips_scan_active = False
        self._sync_library_scan_interaction_lock(busy=False)
        self._maybe_finish_refresh_visual_feedback()
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Scan error", "error")
        QTimer.singleShot(0, self._sync_library_scrollbars)
        self._maybe_start_deferred_rendered_scan()

    def _persist_clips_library_snapshot(self) -> None:
        """Write the current Clips Manager list for Skip startup restores."""
        roots = [f for f in (getattr(self, "clips_folders", None) or []) if f]
        rows = list(getattr(self, "_library_clip_rows", None) or [])
        try:
            save_clips_library_cache(
                getattr(self, "cache_dir", None),
                library_roots=roots,
                clips=rows,
            )
        except Exception:
            logging.exception("Failed to save clips library snapshot")

    def _snapshot_local_poster_only(self, clip_path: str) -> str:
        """Skip paint: probe local poster cache only (no library-root I/O)."""
        cache_dir = getattr(self, "cache_dir", None)
        if not cache_dir or not clip_path:
            return ""
        try:
            candidate = clip_poster_cache_path_nostat(cache_dir, clip_path)
            if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
                return candidate
        except OSError:
            pass
        return ""

    def restore_clips_from_session_cache(
        self,
        *,
        append_new: bool = True,
        require_exists: bool = False,
    ) -> bool:
        """Skip / Smart Launch: paint last session JSON immediately.

        No deep library walk and no ffprobe. ``require_exists`` drops rows whose
        folders are gone (Smart Launch when the fingerprint changed). Duration /
        new-clip top-ups happen silently afterward when ``append_new``.
        """
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return False

        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()
        library_roots = list(getattr(self, "clips_folders", None) or [])
        if not library_roots:
            return False

        # JSON first — Smart Launch may optionally recheck existence per row.
        clips = clips_from_library_cache(
            getattr(self, "cache_dir", None),
            library_roots=library_roots,
            require_exists=bool(require_exists),
        )
        if not clips:
            # Seed is a no-I/O Skip fallback. Smart Launch (changed) must not
            # resurrect health-cache ghosts — fall through to Quick instead.
            if require_exists:
                return False
            self._ensure_clip_health_cache()
            clips = seed_clips_from_health_cache(
                getattr(self, "cache_dir", None),
                library_roots=library_roots,
                health_cache=getattr(self, "_clip_health_cache", {}) or {},
                game_names_cache=getattr(self, "game_names_cache", {}) or {},
            )
        if not clips:
            return False

        if append_new:
            self._ensure_clip_health_cache()
            cached_keys = {os.path.normcase(os.path.normpath(r.full_path)) for r in clips}
            new_rows = find_new_clip_rows_fast(
                library_roots,
                cached_keys,
                cache_dir=getattr(self, "cache_dir", None),
                health_cache=getattr(self, "_clip_health_cache", None),
                game_names_cache=getattr(self, "game_names_cache", None),
            )
            if new_rows:
                clips = new_rows + clips

        self._stop_library_scan()
        self._stop_progressive_clips_discover()
        self._stop_clips_idle_fill()
        self._stop_clip_poster_backfill()
        self._stop_clip_duration_backfill()
        self._scan_pending_rows = []
        self._scan_flush_scheduled = False
        self._scan_total = 0
        self._scan_inserted = 0
        self._scan_finalize_pending = None
        self._scan_append_new_only = False
        self._scan_snapshot_restore = True
        self._clips_progressive_active = False
        self._clip_live_paths = set()
        self._snapshot_append_new_after = bool(append_new)
        self._library_clip_rows = []
        self._saved_clips_selection_path = ""
        self._preview_clip_path = None
        self._clips_visual_selected_rows = set()
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()

        table = self.ui.table_clips
        grid = getattr(self, "grid_clips", None)
        table.setSortingEnabled(False)
        table.setRowCount(0)
        if grid is not None:
            self._grid_anchor_item = None
            self._grid_anchor_index = -1
            grid.clear()

        self._scan_generation = getattr(self, "_scan_generation", 0) + 1
        self._clips_scan_active = False
        self._sync_library_scan_interaction_lock(busy=False)

        table.setUpdatesEnabled(False)
        if grid is not None:
            grid.setUpdatesEnabled(False)
        try:
            for row in clips:
                self._insert_scanned_clip_row(row)
        finally:
            table.setUpdatesEnabled(True)
            if grid is not None:
                grid.setUpdatesEnabled(True)

        table.setSortingEnabled(False)
        table.horizontalHeader().setSectionsClickable(False)
        if hasattr(self, "fast_sync_grid"):
            self.fast_sync_grid()
        # Snapshot may still hold FG+CLIP pairs from older quiet appends.
        self._purge_inferior_session_siblings()

        self._scan_snapshot_restore = False
        want_append = bool(getattr(self, "_snapshot_append_new_after", False))
        self._snapshot_append_new_after = False

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        if getattr(self, "_startup_library_scan_active", False) and hasattr(
            self, "preload_render_history"
        ):
            self._startup_library_scan_active = False
            # Quiet — Skip/Smart already shows Ready; announcing "Loading render history…"
            # made startup feel like another 1–3s prepare after the window opened.
            self.preload_render_history(announce=False)
        elif hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")

        if hasattr(self, "sync_library_filter_view"):
            self.sync_library_filter_view()

        QTimer.singleShot(0, self._sync_library_scrollbars)
        logging.info(
            "Library snapshot: painted %d clips (append_new=%s, require_exists=%s)",
            len(clips),
            want_append,
            bool(require_exists),
        )

        # Snapshot rewrite is not needed before first paint — defer off the
        # critical path (same for duration / poster top-ups below).
        QTimer.singleShot(1500, self._persist_clips_library_snapshot)

        # Skip initially uses local path-keyed posters. Steam thumbnails and older
        # mtime-keyed posters are recovered after the shell can paint and respond.
        generation = self._scan_generation
        QTimer.singleShot(
            350,
            lambda: self._schedule_clip_poster_backfill(include_hidden=True)
            if generation == self._scan_generation else None,
        )
        if want_append:
            QTimer.singleShot(2500, self._append_new_clips_only)
        return True

    def _stop_clip_duration_backfill(self) -> None:
        worker = getattr(self, "_clip_duration_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(3000)
        self._clip_duration_worker = None

    def _schedule_clip_duration_backfill(self, *, live_only: bool | None = None) -> None:
        """Fill missing durations from MPD (Progressive: live cards first)."""
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return
        worker = getattr(self, "_clip_duration_worker", None)
        if worker is not None and worker.isRunning():
            if live_only is False:
                self._clip_duration_full_pass_pending = True
            return
        self._stop_clip_duration_backfill()
        if live_only is None:
            live_only = bool(getattr(self, "_clips_progressive_active", False))
        table = self.ui.table_clips
        paths: list[str] = []
        seen: set[str] = set()
        live = getattr(self, "_clip_live_paths", None)
        live_keys = live if isinstance(live, set) else set()
        for row in range(table.rowCount()):
            if live_only and table.isRowHidden(row):
                continue
            name_item = table.item(row, 0)
            dur_item = table.item(row, 3)
            if name_item is None:
                continue
            path = name_item.data(Qt.UserRole)
            dur = (dur_item.text() if dur_item else "").strip()
            if not path:
                continue
            if dur and dur not in ("--:--", "—", "--"):
                continue
            key = os.path.normcase(os.path.normpath(str(path)))
            if key in seen:
                continue
            if live_only and live_keys and key not in live_keys:
                continue
            seen.add(key)
            paths.append(str(path))
        if not live_only:
            paths = self._prioritize_live_clip_paths(paths)
        if not paths:
            return

        worker = ClipDurationBackfillWorker(paths, parent=self.ui)
        self._clip_duration_worker = worker
        worker.duration_ready.connect(self._on_clip_duration_ready)
        worker.finished_backfill.connect(self._on_clip_duration_backfill_finished)
        worker.failed.connect(
            lambda msg: logging.warning("Duration backfill failed: %s", msg)
        )
        worker.start()

    def _on_clip_duration_ready(self, clip_path: str, duration_str: str) -> None:
        from steempeg.services.new_clip_trace import trace

        trace(clip_path, "duration-backfill-received", duration=duration_str)
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return
        norm = os.path.normpath(clip_path)
        table = self.ui.table_clips
        for row in range(table.rowCount()):
            name_item = table.item(row, 0)
            if name_item is None:
                continue
            path = name_item.data(Qt.UserRole)
            if not path or os.path.normpath(str(path)) != norm:
                continue
            dur_item = table.item(row, 3)
            if dur_item is None:
                dur_item = QTableWidgetItem()
                dur_item.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
                table.setItem(row, 3, dur_item)
            dur_item.setText(duration_str)

            for stored in getattr(self, "_library_clip_rows", None) or []:
                if os.path.normpath(stored.full_path) == norm:
                    stored.duration_str = duration_str
                    break

            date_item = table.item(row, 2)
            date_raw = date_item.text() if date_item else ""
            title = (name_item.text() or "").strip()
            footer = self._clip_card_footer_text(title, date_raw, duration_str)
            if hasattr(self, "grid_clips"):
                for i in range(self.grid_clips.count()):
                    gitem = self.grid_clips.item(i)
                    if gitem is None:
                        continue
                    if os.path.normpath(str(gitem.data(Qt.UserRole + 1) or "")) != norm:
                        continue
                    card = self.grid_clips.itemWidget(gitem)
                    if card is not None and hasattr(card, "set_date_footer"):
                        card.set_date_footer(footer)
                        trace(clip_path, "duration-card-updated", date=date_raw,
                              duration=duration_str, footer_input=footer,
                              footer_label=card.date_lbl.text())
                    break
            break

    def _on_clip_duration_backfill_finished(self, updated: int) -> None:
        self._clip_duration_worker = None
        if updated:
            self._persist_clips_library_snapshot()
            logging.info("Filled %d clip duration(s) from MPD", updated)
        if getattr(self, "_clip_duration_full_pass_pending", False):
            self._clip_duration_full_pass_pending = False
            QTimer.singleShot(0, lambda: self._schedule_clip_duration_backfill(live_only=False))
            return
        # One Progressive follow-up over the rest of the filtered shelf.
        if (
            getattr(self, "_clips_progressive_active", False)
            and not getattr(self, "_clip_duration_did_full_pass", False)
        ):
            self._clip_duration_did_full_pass = True
            QTimer.singleShot(
                900,
                lambda: self._schedule_clip_duration_backfill(live_only=False),
            )

    def _append_new_clips_only(self) -> None:
        """Quiet Skip follow-up: discover folders and parse only paths not already listed."""
        if getattr(self, "_clips_scan_active", False):
            return
        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()
        library_roots = [
            f for f in (getattr(self, "clips_folders", None) or []) if f and os.path.exists(f)
        ]
        if not library_roots:
            return

        known = {
            os.path.normpath(r.full_path)
            for r in (getattr(self, "_library_clip_rows", None) or [])
        }
        self._scan_generation = getattr(self, "_scan_generation", 0) + 1
        generation = self._scan_generation
        self._ensure_clip_health_cache()
        self._scan_pending_rows = []
        self._scan_flush_scheduled = False
        self._scan_total = 0
        self._scan_inserted = 0
        self._scan_finalize_pending = None
        self._scan_append_new_only = True
        self._scan_snapshot_restore = False
        self._clips_scan_active = True
        # Do not lock the whole UI for a quiet top-up.
        self._sync_library_scan_interaction_lock(busy=False)

        worker = LibraryScanWorker(
            library_roots,
            self.cache_dir,
            self._clip_health_cache,
            self.game_names_cache,
            fast=True,
            from_cache=False,
            known_paths=known,
            parent=self.ui,
        )
        self._library_scan_worker = worker
        worker.discovering.connect(
            lambda total: self._on_scan_discovering(total, generation)
        )
        worker.clip_ready.connect(
            lambda row, index, total: self._on_scan_clip_ready(
                row, index, total, generation
            )
        )
        worker.finished_scan.connect(
            lambda stats: self._on_scan_finished(stats, generation, False)
        )
        worker.scan_error.connect(
            lambda msg: self._on_scan_error(msg, generation)
        )
        worker.start()

    def scan_clips(
        self,
        announce_duplicates: bool = False,
        *,
        fast: bool = True,
        from_cache: bool = False,
        lazy_cards: bool = False,
        force_health: bool | None = None,
    ):
        """Scan library roots on a background thread with live progress in the status bar.

        fast=True skips ffprobe during health checks only. Game names and icons are
        still fetched from Steam when missing from cache (first launch, new app id).
        Use Refresh ▾ → Re-check clip health for a full ffprobe pass.

        from_cache=True rebuilds rows from clip_health_cache paths (seed when no
        session snapshot exists yet). Prefer ``restore_clips_from_session_cache``
        for Settings → Skip.

        Full/Quick scans prepare every ClipCard in small GUI batches before
        finishing. lazy_cards=True keeps viewport-only cards after discovery.
        """
        if not hasattr(self.ui, "table_clips"):
            return

        self._stop_library_scan()
        self._scan_deferred_grid_rows = None
        self._stop_progressive_clips_discover()
        self._stop_clips_idle_fill()
        self._stop_clip_poster_backfill()
        self._stop_clip_duration_backfill()
        self._scan_pending_rows = []
        self._scan_flush_scheduled = False
        self._scan_total = 0
        self._scan_inserted = 0
        self._scan_finalize_pending = None
        self._scan_append_new_only = False
        self._scan_snapshot_restore = False
        self._release_clips_grid_updates()
        self._clips_eager_cards_pending = not lazy_cards
        self._scan_eager_card_cursor = None
        # All scans keep only the first screen active while rows arrive. Eager
        # Full/Quick then populate every slot before Ready; only lazy scans keep
        # their viewport policy afterwards.
        self._clips_progressive_active = True
        self._clips_refresh_lazy = True
        self._ensure_clips_viewport_lazy_hooks()
        self._clips_scroll_active = False
        self._clip_duration_did_full_pass = False
        self._clip_live_paths = set()
        self._library_clip_rows = []
        self._saved_clips_selection_path = ""
        self._preview_clip_path = None
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()
        self.ui.table_clips.setSortingEnabled(False)
        self.ui.table_clips.setRowCount(0)

        if hasattr(self, "grid_clips"):
            self._grid_anchor_item = None
            self._grid_anchor_index = -1
            if hasattr(self, "stop_clip_card_hover_preview"):
                self.stop_clip_card_hover_preview()
            self.grid_clips.clear()

        self._sync_library_scrollbars(force_hide=True)

        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()

        library_roots = [f for f in self.clips_folders if f and os.path.exists(f)]
        if not library_roots:
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            self._clips_scan_active = False
            self._sync_library_scan_interaction_lock(busy=False)
            if hasattr(self, "update_status_indicator"):
                self.update_status_indicator("Ready", "ready")
            self._sync_library_scrollbars()
            self._maybe_start_deferred_rendered_scan()
            return

        self._scan_generation = getattr(self, "_scan_generation", 0) + 1
        generation = self._scan_generation
        self._ensure_clip_health_cache()
        self._clips_scan_active = True
        self._sync_library_scan_interaction_lock(busy=True)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if hasattr(self, "update_status_indicator"):
            if from_cache:
                self.update_status_indicator(
                    "Restoring clips from cache…", "busy", scan_phase="search"
                )
            else:
                self.update_status_indicator(
                    "Searching for clips…", "busy", scan_phase="search"
                )

        worker = LibraryScanWorker(
            library_roots,
            self.cache_dir,
            self._clip_health_cache,
            self.game_names_cache,
            fast=fast,
            from_cache=from_cache,
            force_health=force_health,
            parent=self.ui,
        )
        self._library_scan_worker = worker
        worker.discovering.connect(
            lambda total: self._on_scan_discovering(total, generation)
        )
        worker.clip_ready.connect(
            lambda row, index, total: self._on_scan_clip_ready(row, index, total, generation)
        )
        worker.finished_scan.connect(
            lambda stats: self._on_scan_finished(stats, generation, announce_duplicates)
        )
        worker.scan_error.connect(
            lambda msg: self._on_scan_error(msg, generation)
        )
        worker.start()

    def get_clip_size_and_duration(
        self, clip_path, mpd_content, *, measure_size: bool = True,
        update_playback_duration: bool = True,
    ):
        # Duration from XML is cheap; full folder walks block clip-open on long recordings.
        if measure_size:
            size_mb = discovery.folder_size_bytes(clip_path) / (1024 * 1024)
            size_str = f"{size_mb / 1024:.2f} GB" if size_mb >= 1000 else f"{size_mb:.1f} MB"
        else:
            size_str = "…"

        # duration: the parsing lives in mpd.py now, the display formatting stays here
        seconds = mpd.parse_duration_seconds(mpd_content)
        if seconds is None:
            duration_str = "Unknown"
        else:
            # show H:MM:SS when it is over an hour, otherwise just MM:SS
            total = int(seconds)
            h, m, s = total // 3600, (total % 3600) // 60, total % 60
            duration_str = f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"

        if update_playback_duration:
            self.current_clip_duration_sec = seconds if seconds is not None else 0.0
            self.current_clip_duration_str = duration_str
        return size_str, duration_str

    def _schedule_clip_folder_size_label(self, clip_path: str) -> None:
        """Measure folder size off the UI thread (can walk thousands of chunks)."""
        if not clip_path:
            return
        self._clip_size_label_gen = getattr(self, "_clip_size_label_gen", 0) + 1
        gen = self._clip_size_label_gen
        import threading

        def _worker():
            try:
                size_mb = discovery.folder_size_bytes(clip_path) / (1024 * 1024)
            except OSError:
                return
            size_str = (
                f"{size_mb / 1024:.2f} GB" if size_mb >= 1000 else f"{size_mb:.1f} MB"
            )
            # Context ``self`` (main thread) — bare singleShot from this worker
            # would run the label update on the wrong thread and never paint.
            QTimer.singleShot(
                0,
                self,
                lambda g=gen, p=clip_path, s=size_str: self._apply_clip_folder_size_str(
                    g, p, s
                ),
            )

        threading.Thread(
            target=_worker, name="steempeg-clip-size", daemon=True
        ).start()

    def _apply_clip_folder_size_str(self, gen: int, clip_path: str, size_str: str) -> None:
        if gen != getattr(self, "_clip_size_label_gen", 0):
            return
        want = (
            self._norm_clip_path_key(clip_path)
            if hasattr(self, "_norm_clip_path_key")
            else os.path.normpath(clip_path)
        )
        active = self._render_settings_clip_path() or getattr(
            self, "_last_export_clip_path", None
        )
        active_key = (
            self._norm_clip_path_key(active)
            if active and hasattr(self, "_norm_clip_path_key")
            else (os.path.normpath(active) if active else "")
        )
        if want and active_key and want != active_key:
            return
        if hasattr(self.ui, "label_size"):
            self.ui.label_size.setText(f"Size: {size_str}")

    def on_grid_selection_changed(self):
        """Qt signal fallback — custom card clicks publish selection manually."""
        if getattr(self, '_grid_select_in_progress', False):
            return
        self._publish_grid_selection()

    def build_netflix_grid(self):
        """ Transforms rows from a hidden table into vibrant cards. """
        if not hasattr(self, 'grid_clips') or not hasattr(self.ui, 'table_clips'):
            return

        # Snapshot selected clips BEFORE clear() so clearing the grid never wipes
        # table selection (e.g. during DEAD -> Cured rebuilds).
        table = self.ui.table_clips
        selected_keys = (
            set(self._table_selected_clip_keys())
            if hasattr(self, "_table_selected_clip_keys")
            else set()
        )
        if not selected_keys and getattr(self, "_library_panel_mode", "clips") == "clips":
            preview = getattr(self, "_preview_clip_path", None)
            if preview:
                preview_key = self._clip_key(preview)
                for row in range(table.rowCount()):
                    cell = table.item(row, 0)
                    if cell is not None and self._clip_key(cell.data(Qt.UserRole)) == preview_key:
                        selected_keys.add(preview_key)
                        break

        # Items get destroyed below — drop the stale Shift anchor or range-select breaks.
        self._grid_anchor_item = None
        self._grid_anchor_index = -1
        self._clips_visual_selected_rows = set()
        if hasattr(self, "stop_clip_card_hover_preview"):
            self.stop_clip_card_hover_preview()

        prev_in_progress = getattr(self, "_grid_select_in_progress", False)
        self._grid_select_in_progress = True
        try:
            with QSignalBlocker(self.grid_clips):
                self.grid_clips.clear()
                for row in range(table.rowCount()):
                    self._append_grid_card_for_row(row)
                if selected_keys:
                    for i in range(self.grid_clips.count()):
                        item = self.grid_clips.item(i)
                        if item is not None and self._grid_item_clip_key(item) in selected_keys:
                            item.setSelected(True)
            if selected_keys and hasattr(self, "_table_selected_clip_keys"):
                if not self._table_selected_clip_keys() and hasattr(
                    self, "sync_table_from_grid_selection"
                ):
                    self.sync_table_from_grid_selection(keep_current_cell=True)
            if hasattr(self, "_sync_clip_card_selection_visuals"):
                self._sync_clip_card_selection_visuals()
        finally:
            self._grid_select_in_progress = prev_in_progress

        # Progressive mode only plants empty placeholders — rematerialize the
        # viewport or a mid-session rebuild (e.g. DEAD→Cured) leaves the grid blank
        # until the user hits Refresh.
        if getattr(self, "_clips_progressive_active", False):
            self._clips_scroll_active = False
            self._clip_live_paths = set()
            try:
                self.grid_clips.doItemsLayout()
            except Exception:
                pass
            # One rematerialize after layout — not a 0/50ms/warm triple.
            QTimer.singleShot(0, self._clips_refresh_viewport)
