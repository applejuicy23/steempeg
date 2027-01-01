"""Progressive clips discovery and viewport-lazy ClipCard materialization hooks."""
from __future__ import annotations

import logging
import os
import time
from weakref import WeakSet
from PySide6.QtCore import Qt, QEvent, QObject, QRect, QSize, QTimer, QPersistentModelIndex
from steempeg.library.scan import ScannedClip
from steempeg.core.clip_identity import session_duplicate_paths_to_drop
from steempeg.library.clips_library_cache import (
    clips_from_library_cache,
    find_new_clip_rows_fast,
)
from steempeg.core.dash import health
from steempeg.ui.library.grid_view import ClipCard


_CLIP_SCROLL_IDLE_MS = 120


_CLIP_VIEWPORT_BUDGET_S = .009


_CLIP_VIEWPORT_GAP_MS = 8


_CLIP_VIEWPORT_SCROLL_MS = 12


_CLIP_SELECTION_PRIORITY_S = .04


_CLIP_EAGER_CARD_BUDGET_S = .012


_CLIP_EAGER_CARD_GAP_MS = 4


_CLIP_IDLE_FILL_GAP_MS = 16


_CLIP_IDLE_FILL_INPUT_GRACE_S = .012


class _ClipsViewportFilter(QObject):
    """Refill the clips shelf on resize and remember the views Qt paints.

    Progressive discover finishes while the shell is still hidden. That pass
    sees a short viewport (about three big rows) and used to treat it as the
    whole screen. Show/resize is the first moment the 2K pane is real.
    """

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self._host = host
        self._last_size = None
        self.wheel_input = QTimer(self)
        self.wheel_input.setSingleShot(True)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Type.Wheel:
            # Wheel scrolling is handled synchronously by the view or bar.
            self.wheel_input.start(0)
        elif kind == QEvent.Type.KeyPress and event.key() in (
            Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right,
        ):
            self.wheel_input.start(0)
        elif kind == QEvent.Type.MouseButtonPress:
            self.wheel_input.stop()
        if obj is not self.parent():
            if kind == QEvent.Type.Paint:
                self._host._remember_painted_clips()
            return False
        if kind == QEvent.Type.Show:
            note = getattr(self._host, "_clips_note_pane_shown", None)
            if callable(note):
                note()
            return False
        if kind != QEvent.Type.Resize:
            return False
        size = event.size()
        if size == self._last_size:
            return False
        self._last_size = QSize(size)
        # Ignore the pre-layout 0×0 pass; the real size arrives with the next resize.
        if size.width() < 2 or size.height() < 2:
            return False
        refresh = getattr(self._host, "_schedule_clips_viewport_refresh", None)
        if callable(refresh):
            # Same turn as the resize. A 50ms delay was another gap between
            # the short shelf and the cards that fit the new height.
            refresh(0)
        return False


def _clips_card_cell_size(app) -> QSize:
    from steempeg.ui.library.card_sizes import card_cell_size

    return card_cell_size(getattr(app, "_clips_card_size", None))


class LibraryClipsViewportMixin:
    """Mixin slice extracted from ``steempeg.ui.library.controller.LibraryMixin``."""

    def _ensure_clips_viewport_lazy_hooks(self) -> None:
        """Install the scroll and resize hooks for viewport filling once."""
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        if getattr(self, "_clips_viewport_hooks_installed", False):
            return
        idle = QTimer(grid)
        idle.setSingleShot(True)
        idle.setInterval(_CLIP_SCROLL_IDLE_MS)
        idle.timeout.connect(self._clips_on_scroll_idle)
        self._clips_viewport_timer = idle
        self._clips_scroll_active = False
        self._clip_live_paths = set()
        # Discover runs before ShowWindow. The grid's Show (not only a later
        # resize) is what reveals the real 2K pane.
        filt = _ClipsViewportFilter(self, grid)
        self._reset_clips_seen()
        self._clips_scroll_offset = grid.verticalOffset()
        self._clips_viewport_resize_filter = filt
        grid.installEventFilter(filt)
        grid.viewport().installEventFilter(filt)
        bar = grid.verticalScrollBar()
        if bar is not None:
            bar.installEventFilter(filt)
            bar.valueChanged.connect(self._on_clips_scroll)
            bar.rangeChanged.connect(self._on_clips_scroll_range)
            bar.sliderReleased.connect(self._clips_on_scroll_idle)
        grid.model().modelReset.connect(self._reset_clips_seen)
        self._clips_viewport_hooks_installed = True

    def _on_clips_scroll_range(self, *_args) -> None:
        """Sheet open / layout grow — scrollbar appears without a wheel tick."""
        if not getattr(self, "_clips_progressive_active", False):
            return
        self._clips_last_painted_view = None
        if getattr(self, "_clips_scan_active", False) and self._clips_first_screen_filled():
            # Range grows on every inserted row during Refresh — not a real resize.
            return
        if getattr(self, "_clips_scan_active", False):
            # Same reason: do not postpone the first screen for another 50ms
            # on every batch. The scan flush already asked for a fill.
            self._schedule_clips_viewport_refresh(0, keep=True)
            return
        self._schedule_clips_viewport_refresh(50, keep=True)

    def _stop_progressive_clips_discover(self) -> None:
        worker = getattr(self, "_progressive_clips_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(2000)
        self._progressive_clips_worker = None
        picker = getattr(self, "folder_picker", None)
        if picker is not None and hasattr(picker, "set_busy"):
            try:
                if not getattr(self, "_clips_scan_active", False):
                    picker.set_busy(False)
            except RuntimeError:
                pass

    def _seed_progressive_clips_from_cache(self, library_roots: list[str]) -> set[str]:
        """Paint cached clip placeholders + first visible shelf before ``show()``."""
        from steempeg.core.steam_recording_metadata import is_temporary_steam_clip
        from steempeg.library.scan import clip_folder_default_sort_key

        rows = clips_from_library_cache(
            getattr(self, "cache_dir", None),
            library_roots=library_roots,
            require_exists=False,
        )
        if not rows:
            return set()

        root_keys = {os.path.normcase(os.path.normpath(r)) for r in library_roots if r}
        rows = [
            row
            for row in rows
            if os.path.normcase(os.path.normpath(row.full_path)) not in root_keys
        ]
        if not rows:
            return set()

        # Lightweight shallow os.scandir() diff catches clips recorded since the
        # last session immediately before the first frame paints.
        cached_keys = {os.path.normcase(os.path.normpath(r.full_path)) for r in rows}
        new_rows = find_new_clip_rows_fast(
            library_roots,
            cached_keys,
            cache_dir=getattr(self, "cache_dir", None),
            health_cache=getattr(self, "_clip_health_cache", None),
            game_names_cache=getattr(self, "game_names_cache", None),
        )
        if new_rows:
            rows.extend(new_rows)
            drop_paths = session_duplicate_paths_to_drop([r.full_path for r in rows])
            if drop_paths:
                drop_keys = {os.path.normcase(os.path.normpath(p)) for p in drop_paths}
                rows = [
                    r for r in rows
                    if os.path.normcase(os.path.normpath(r.full_path)) not in drop_keys
                ]

        rows.sort(
            key=lambda r: (
                -float(clip_folder_default_sort_key(r.full_path)),
                os.path.normcase(os.path.normpath(str(r.full_path or ""))),
            )
        )

        # Synchronously validate only the top visible window so deleted/temporary
        # Steam folders never flash on screen, without scanning off-screen rows.
        seeded: list[ScannedClip] = []
        validated = 0
        for idx, row in enumerate(rows):
            if validated < 24:
                path = row.full_path
                if not os.path.isdir(path):
                    continue
                if (
                    os.path.basename(path).lower().startswith("clip_")
                    and is_temporary_steam_clip(path)
                ):
                    continue
                validated += 1
                seeded.append(row)
            else:
                seeded.extend(rows[idx:])
                break
        if not seeded:
            return set()

        table = self.ui.table_clips
        grid = getattr(self, "grid_clips", None)
        seeded_keys: set[str] = set()
        table.setUpdatesEnabled(False)
        if grid is not None:
            grid.setUpdatesEnabled(False)
        try:
            for row in seeded:
                key = os.path.normcase(os.path.normpath(row.full_path))
                if not key or key in seeded_keys:
                    continue
                seeded_keys.add(key)
                self._insert_scanned_clip_row(row)

            saved = getattr(self, "saved_filter_state", None)
            search_q = self._search_query_for_scope("clips")
            if (isinstance(saved, dict) and saved.get("active")) or search_q:
                active = isinstance(saved, dict) and bool(saved.get("active"))
                match_none = active and bool(saved.get("match_none"))
                for r in range(table.rowCount()):
                    if not match_none:
                        if active and self._library_filter_row_matches(r, saved):
                            continue
                        if not active and self._clip_row_matches_search(r, search_q):
                            continue
                    table.setRowHidden(r, True)
                    if grid is not None and r < grid.count():
                        gitem = grid.item(r)
                        if gitem is not None:
                            gitem.setHidden(True)
        finally:
            table.setUpdatesEnabled(True)
            if grid is not None:
                grid.setUpdatesEnabled(True)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        painted = 0
        if grid is not None and grid.count():
            slots = self._clips_fitted_slot_count()
            if slots <= 0:
                slots = min(grid.count(), 12)
            for item in self._clips_shelf_items(slots):
                if grid.itemWidget(item) is None:
                    self._materialize_clip_grid_item(item)
                    painted += 1
            if painted and hasattr(self, "sync_clip_card_edge_roles"):
                self.sync_clip_card_edge_roles()
        logging.info(
            "Progressive Clips pre-seed: %d cached placeholders, %d initial cards painted",
            len(seeded_keys),
            painted,
        )
        return seeded_keys

    def start_progressive_clips_library(self) -> bool:
        """Paint Clips placeholders fast; materialize cards as the viewport scrolls."""
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return False

        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()
        library_roots = list(getattr(self, "clips_folders", None) or [])
        if not library_roots:
            return False

        self._ensure_clips_viewport_lazy_hooks()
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
        self._scan_snapshot_restore = False
        self._clips_progressive_active = True
        # Shelf count is meaningless until the window is on screen.
        self._clips_startup_fill_pending = True
        self._clips_fit_retries = 0
        self._clips_fit_seen_height = None
        self._clips_fit_window_seen = False
        self._progressive_side_libs_pending = False
        self._progressive_quiet_hydrate = False
        self._library_clip_rows = []
        self._saved_clips_selection_path = ""
        self._preview_clip_path = None
        self._clips_visual_selected_rows = set()
        self._clip_live_paths = set()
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
        self._progressive_seeded_keys: set[str] = set()
        self._progressive_live_keys: set[str] = set()
        self._progressive_new_rows_added = False
        self._sync_library_scan_interaction_lock(busy=False)
        self._ensure_clip_health_cache()

        self._progressive_seeded_keys = self._seed_progressive_clips_from_cache(library_roots)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")

        from steempeg.ui.library.progressive_clips_discover import (
            ProgressiveClipsDiscoverWorker,
        )

        worker = ProgressiveClipsDiscoverWorker(
            library_roots,
            getattr(self, "cache_dir", "") or "",
            getattr(self, "_clip_health_cache", {}) or {},
            getattr(self, "game_names_cache", {}) or {},
            prefer_session=True,
            parent=getattr(self, "ui", None),
        )
        self._progressive_clips_worker = worker
        picker = getattr(self, "folder_picker", None)
        if picker is not None:
            picker.set_busy(True)
        worker.batch_ready.connect(self._on_progressive_clips_batch)
        worker.finished_ok.connect(self._on_progressive_clips_finished)
        worker.discover_failed.connect(self._on_progressive_clips_failed)
        worker.start()
        logging.info("Startup library scan: Progressive (viewport-lazy Clips)")
        return True

    def _on_progressive_clips_batch(self, rows) -> None:
        if not getattr(self, "_clips_progressive_active", False):
            return
        if not rows:
            return
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        grid = getattr(self, "grid_clips", None)
        if table is None:
            return
        root_keys = {
            os.path.normcase(os.path.normpath(root))
            for root in (getattr(self, "clips_folders", None) or [])
            if root
        }
        seeded_keys = getattr(self, "_progressive_seeded_keys", set())
        live_keys = getattr(self, "_progressive_live_keys", None)
        table.setUpdatesEnabled(False)
        if grid is not None:
            grid.setUpdatesEnabled(False)
        try:
            start_row = table.rowCount()
            for row in rows:
                if not isinstance(row, ScannedClip):
                    continue
                path = os.path.normcase(os.path.normpath(row.full_path))
                if path in root_keys:
                    continue
                if isinstance(live_keys, set):
                    live_keys.add(path)
                if path in seeded_keys:
                    continue
                self._insert_scanned_clip_row(row)
                self._progressive_new_rows_added = True
            # Hide new non-matches (placeholders only — no ClipCards yet).
            saved = getattr(self, "saved_filter_state", None)
            search_q = self._search_query_for_scope("clips")
            if table.rowCount() > start_row and (
                (isinstance(saved, dict) and saved.get("active")) or search_q
            ):
                active = isinstance(saved, dict) and bool(saved.get("active"))
                for r in range(start_row, table.rowCount()):
                    if active and self._library_filter_row_matches(r, saved):
                        continue
                    if not active and self._clip_row_matches_search(r, search_q):
                        continue
                    table.setRowHidden(r, True)
                    g = getattr(self, "grid_clips", None)
                    if g is not None and r < g.count():
                        gitem = g.item(r)
                        if gitem is not None:
                            gitem.setHidden(True)
        finally:
            table.setUpdatesEnabled(True)
            if grid is not None:
                grid.setUpdatesEnabled(True)
        if table.rowCount() > start_row:
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            self._schedule_clips_viewport_refresh(50, keep=True)
            self._schedule_clip_card_edge_sync()

    def _on_progressive_clips_finished(self, total: int) -> None:
        worker = getattr(self, "_progressive_clips_worker", None)
        # Discover may have filled missing health via filesystem assess — persist.
        if worker is not None and isinstance(getattr(worker, "_health_cache", None), dict):
            self._ensure_clip_health_cache()
            self._clip_health_cache.update(worker._health_cache)
            self._save_clip_health_cache()
        if worker is not None and isinstance(getattr(worker, "_game_names_cache", None), dict):
            target_names = getattr(self, "game_names_cache", None)
            if isinstance(target_names, dict):
                names_changed = False
                for aid, name in worker._game_names_cache.items():
                    key = str(aid).strip()
                    val = str(name or "").strip()
                    if not key or not val:
                        continue
                    prev = str(target_names.get(key) or "").strip()
                    if not prev or prev != val:
                        target_names[key] = val
                        names_changed = True
                if names_changed and hasattr(self, "save_json_cache"):
                    self.save_json_cache()
        self._progressive_clips_worker = None
        self._notify_update_center_library_ready()
        picker = getattr(self, "folder_picker", None)
        if picker is not None:
            picker.set_busy(False)
        seeded_keys = set(getattr(self, "_progressive_seeded_keys", set()) or ())
        live_keys = set(getattr(self, "_progressive_live_keys", set()) or ())
        new_added = bool(getattr(self, "_progressive_new_rows_added", False))
        self._progressive_seeded_keys = set()
        self._progressive_live_keys = set()
        self._progressive_new_rows_added = False

        if not getattr(self, "_clips_progressive_active", False):
            return
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is not None:
            table.horizontalHeader().setSectionsClickable(False)
        if seeded_keys and hasattr(self, "_remove_library_clip_paths_from_ui"):
            stale_keys = seeded_keys - live_keys
            if stale_keys:
                stale_paths = [
                    r.full_path
                    for r in (getattr(self, "_library_clip_rows", None) or [])
                    if os.path.normcase(os.path.normpath(r.full_path)) in stale_keys
                ]
                if not stale_paths and table is not None:
                    for row in range(table.rowCount()):
                        item = table.item(row, 0)
                        p = item.data(Qt.UserRole) if item is not None else None
                        if p and os.path.normcase(os.path.normpath(str(p))) in stale_keys:
                            stale_paths.append(str(p))
                if stale_paths:
                    self._remove_library_clip_paths_from_ui(stale_paths)
        if new_added:
            if hasattr(self, "apply_sorting"):
                self.apply_sorting()
            elif hasattr(self, "apply_clips_sorting"):
                self.apply_clips_sorting()
        elif hasattr(self, "fast_sync_grid"):
            self.fast_sync_grid()
        self._purge_inferior_session_siblings()
        # Do NOT call sync_library_filter_view → apply_sorting here — that was the
        # 1–2s post-show hitch. Batches already hid non-matches; light settle only.
        self._progressive_clips_post_settle()
        if hasattr(self, "_start_startup_steam_meta_refresh"):
            QTimer.singleShot(250, self._start_startup_steam_meta_refresh)
        QTimer.singleShot(50, self.sync_clip_card_edge_roles)
        QTimer.singleShot(200, self.sync_clip_card_edge_roles)
        QTimer.singleShot(5000, self._schedule_clip_duration_backfill)
        if getattr(self, "_startup_library_scan_active", False) and hasattr(
            self, "preload_render_history"
        ):
            self._startup_library_scan_active = False
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            self.preload_render_history(announce=False)
        elif hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")
        logging.info("Progressive Clips: %d placeholders ready", int(total or 0))

    def _progressive_clips_post_settle(self) -> None:
        if not getattr(self, "_clips_progressive_active", False):
            return
        from steempeg.ui.startup_trace import startup_span, startup_trace

        # Batches already setRowHidden for non-matches. A full
        # sync_library_filter_view → apply_sorting (takeItem×286 + fast_sync_grid)
        # on the same ticks as first marquee paint was the hard 1–2s hitch —
        # not Screenshots. Only re-assert hide flags + fill the visible shelf.
        startup_trace("progressive_post_settle:begin")
        with startup_span("progressive_post_settle_hide"):
            saved = getattr(self, "saved_filter_state", None)
            search_q = self._search_query_for_scope("clips")
            table = getattr(getattr(self, "ui", None), "table_clips", None)
            if table is not None and (
                (isinstance(saved, dict) and saved.get("active")) or search_q
            ):
                active = isinstance(saved, dict) and bool(saved.get("active"))
                table.setUpdatesEnabled(False)
                try:
                    if active and saved.get("match_none"):
                        for row in range(table.rowCount()):
                            table.setRowHidden(row, True)
                    elif active:
                        for row in range(table.rowCount()):
                            table.setRowHidden(
                                row, not self._library_filter_row_matches(row, saved)
                            )
                    else:
                        for row in range(table.rowCount()):
                            table.setRowHidden(
                                row, not self._clip_row_matches_search(row, search_q)
                            )
                finally:
                    table.setUpdatesEnabled(True)
            if hasattr(self, "_sync_progressive_grid_filter_visibility"):
                self._sync_progressive_grid_filter_visibility()
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            if hasattr(self, "sync_filter_pill_badge"):
                self.sync_filter_pill_badge()
        QTimer.singleShot(0, self._sync_library_scrollbars)
        QTimer.singleShot(2000, self._persist_clips_library_snapshot)
        QTimer.singleShot(80, self._schedule_clip_card_edge_sync)
        # One rematerialize — the old 0+120ms double pass fought marquees.
        self._schedule_clips_viewport_refresh(0)
        QTimer.singleShot(500, self._schedule_clip_duration_backfill)
        startup_trace("progressive_post_settle:scheduled")

    def _on_progressive_clips_failed(self, message: str) -> None:
        if getattr(getattr(self, "_startup_measurement", None), "result", True) is None:
            self._startup_metrics_failed = True
        self._progressive_clips_worker = None
        self._progressive_seeded_keys = set()
        self._progressive_live_keys = set()
        self._progressive_new_rows_added = False
        self._notify_update_center_library_ready()
        picker = getattr(self, "folder_picker", None)
        if picker is not None and hasattr(picker, "set_busy"):
            try:
                picker.set_busy(False)
            except RuntimeError:
                pass
        logging.warning("Progressive Clips discover failed: %s", message)
        if getattr(self, "_startup_library_scan_active", False):
            self._startup_library_scan_active = False
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")

    def _on_clips_scroll(self, *_args) -> None:
        if hasattr(self, "stop_clip_card_hover_preview"):
            self.stop_clip_card_hover_preview()
        self._schedule_clip_card_edge_sync()
        grid = self.grid_clips
        offset = grid.verticalOffset()
        previous = self._clips_scroll_offset
        self._clips_scroll_offset = offset
        if not getattr(self, "_clips_progressive_active", False):
            return
        was_scrolling = bool(getattr(self, "_clips_scroll_active", False))
        self._prune_offscreen_clip_reveals(grid)
        if not was_scrolling:
            self._card_fade_burst = (0.0, 0)
        bar = grid.verticalScrollBar()
        if (grid.isVisible() and not getattr(self, "_clips_scan_active", False)
                and (bar.isSliderDown() or self._clips_viewport_resize_filter.wheel_input.isActive())):
            start = min(previous, offset)
            end = max(previous, offset) + grid.viewport().height()
            ranges = self._clips_traversed_ranges
            if ranges and start <= ranges[-1][1] and end >= ranges[-1][0]:
                lo, hi = ranges[-1]
                ranges[-1] = (min(start, lo), max(end, hi))
            else:
                ranges.append((start, end))
        self._clips_scroll_active = True
        self._clips_scroll_direction = 1 if offset > previous else -1
        self._clips_posters().postpone_visited()
        self._clips_last_scroll_input = time.monotonic()
        timer = getattr(self, "_clips_viewport_timer", None)
        if timer is not None:
            timer.start()
        self._schedule_clips_viewport_refresh(_CLIP_VIEWPORT_SCROLL_MS, keep=True)
        self._schedule_clips_idle_fill()

    def _clips_on_scroll_idle(self) -> None:
        self._clips_scroll_active = False
        self._prune_offscreen_clip_reveals(getattr(self, "grid_clips", None))
        self._clips_viewport_timer.stop()
        self._schedule_clips_viewport_refresh(0)

    def _prune_offscreen_clip_reveals(self, grid) -> None:
        """Finish reveals scrolled off-screen; keep visible fades smooth during wheel ticks."""
        revealing = getattr(self, "_clips_revealing_thumbnails", None)
        if not revealing:
            return
        if grid is None:
            revealing.clear()
            return
        vp = grid.viewport()
        vp_rect = vp.rect() if vp is not None else QRect()
        for card in list(revealing):
            try:
                still_running = card.is_revealing()
                on_screen = card.isVisible() and vp_rect.intersects(card.geometry())
            except RuntimeError:
                revealing.discard(card)
                continue
            if not still_running:
                revealing.discard(card)
            elif not on_screen:
                card.finish_reveals()
                revealing.discard(card)

    def _reset_clips_seen(self) -> None:
        self._clips_seen_pending = {}
        self._clips_poster_indexes = {}
        self._clips_last_painted_view = None
        self._clips_traversed_ranges = []
        self._clips_revealing_thumbnails = WeakSet()
        self._clips_scroll_offset = 0
        self._clips_scroll_direction = 1
        self._clips_last_scroll_input = 0.0

    def _remember_painted_clips(self) -> None:
        if (not getattr(self, "_clips_progressive_active", False)
                or getattr(self, "_clips_scan_active", False)):
            return
        grid = self.grid_clips
        # Remember the actual endpoints, including jumps and programmatic scrolls.
        view = (grid.verticalScrollBar().value(), grid.viewport().size(), grid.count())
        if view == self._clips_last_painted_view:
            return
        self._clips_last_painted_view = view
        self._queue_clips_seen(self._clips_visible_items())
        self._schedule_clips_idle_fill()

    def _queue_clips_traversed(self, grid) -> None:
        ranges = self._clips_traversed_ranges
        if not ranges:
            return
        offset = grid.verticalOffset()
        width = grid.viewport().width()
        # Map content ranges to the current viewport, even if Qt never painted
        # an intermediate position during a fast wheel or thumb gesture.
        areas = [QRect(0, lo - offset, width, hi - lo) for lo, hi in ranges]
        ranges.clear()
        items = self._clips_visible_items(areas)
        center_y = grid.viewport().rect().center().y()
        items.sort(key=lambda item: abs(grid.visualItemRect(item).center().y() - center_y),
                   reverse=True)
        self._queue_clips_seen(items)

    def _queue_clips_seen(self, items) -> None:
        grid = self.grid_clips
        for item in items:
            if grid.itemWidget(item) is None:
                index = QPersistentModelIndex(grid.indexFromItem(item))
                self._clips_seen_pending.pop(index, None)
                self._clips_seen_pending[index] = None
        self._clips_posters().visit(self._clips_missing_poster_paths(items))

    def _clips_missing_poster_paths(self, items) -> list[str]:
        grid = self.grid_clips
        table = self.ui.table_clips
        paths = []
        for item in items:
            card = grid.itemWidget(item)
            if card is not None and card.has_thumbnail():
                continue
            path = self._clip_key(item.data(Qt.UserRole + 1))
            row = self._table_row_for_grid_item(item)
            title = table.item(row, 0) if row >= 0 else None
            if (path and title is not None
                    and self._row_display_health_level(title) != health.ClipHealth.DEAD.value):
                paths.append(path)
        return paths

    def _stop_clips_idle_fill(self) -> None:
        timer = getattr(self, "_clips_idle_fill_timer", None)
        if timer is not None:
            timer.stop()

    def _schedule_clips_idle_fill(self, delay_ms: int | None = None) -> None:
        """Materialize visited ClipCards between input and viewport updates."""
        if not getattr(self, "_clips_progressive_active", False):
            return
        if not (getattr(self, "_clips_seen_pending", None)
                or getattr(self, "_clips_traversed_ranges", None)):
            return
        # The visible shelf is still waiting for the real pane. A drip here is
        # the "six cards, then the rest a second later" startup.
        if getattr(self, "_clips_startup_fill_pending", False):
            return
        delay = _CLIP_IDLE_FILL_GAP_MS if delay_ms is None else max(0, int(delay_ms))
        timer = getattr(self, "_clips_idle_fill_timer", None)
        if timer is None:
            grid = getattr(self, "grid_clips", None)
            if grid is None:
                return
            timer = QTimer(grid)
            timer.setSingleShot(True)
            timer.timeout.connect(self._clips_idle_fill_tick)
            self._clips_idle_fill_timer = timer
        if not timer.isActive():
            timer.start(delay)

    def _clips_idle_fill_tick(self) -> None:
        if not getattr(self, "_clips_progressive_active", False):
            return
        if getattr(self, "_clips_scroll_active", False):
            # The viewport refresh on scroll-idle will re-arm this work.
            return
        if getattr(self, "_clips_scan_active", False):
            # Lazy Refresh still inserting — finalize's viewport pass re-arms this.
            return
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        now = time.monotonic()
        if (now < getattr(self, "_clips_selection_priority_until", 0.0)
                or now - self._clips_last_scroll_input < _CLIP_IDLE_FILL_INPUT_GRACE_S):
            self._schedule_clips_idle_fill()
            return
        self._queue_clips_traversed(grid)
        while self._clips_seen_pending:
            index, _ = self._clips_seen_pending.popitem()
            item = grid.item(index.row()) if index.isValid() else None
            if item is None or item.isHidden() or grid.itemWidget(item) is not None:
                continue
            started = time.perf_counter()
            self._materialize_clip_grid_item(item)
            # Give slower machines more time to process input between cards.
            gap = max(_CLIP_IDLE_FILL_GAP_MS, round((time.perf_counter() - started) * 2000))
            self._schedule_clips_idle_fill(delay_ms=gap)
            break

    def _schedule_clips_viewport_refresh(self, delay_ms: int = 0, *, keep: bool = False) -> None:
        """Queue a viewport fill. ``keep`` leaves an armed timer alone.

        This timer only builds ClipCards. The scroll-idle timer is a different
        one: scan inserts change the scrollbar every batch, and that path used
        to restart the fill forever, so the first screen waited until reading
        paused.
        """
        if not getattr(self, "_clips_progressive_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        timer = getattr(self, "_clips_viewport_refresh_timer", None)
        if timer is None:
            parent = grid if grid is not None else getattr(self, "ui", None)
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.timeout.connect(self._clips_refresh_viewport)
            self._clips_viewport_refresh_timer = timer
        if keep and timer.isActive():
            return
        timer.start(1 if delay_ms <= 0 else int(delay_ms))

    def _clips_first_screen_filled(self) -> bool:
        """Use exactly the same shelf capacity as the viewport materializer."""
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return True
        slots = self._clips_shelf_capacity()
        if slots <= 0:
            return False
        items = self._clips_shelf_items(slots)
        return len(items) == slots and all(grid.itemWidget(item) is not None for item in items)

    def _clips_note_pane_shown(self) -> None:
        """The clips grid just became visible — measure again, don't drip."""
        if not getattr(self, "_clips_progressive_active", False):
            return
        self._clips_fit_seen_height = None
        self._clips_startup_fill_pending = True
        self._clips_fit_retries = 0
        self._clips_scroll_active = False
        self._stop_clips_idle_fill()
        self._schedule_clips_viewport_refresh(0)

    def _clips_card_area_size(self, grid) -> tuple[int, int]:
        """Width and height of the pane that actually shows ClipCards.

        ``viewport()`` stays about three rows (six cards at two columns) while
        the window is already open. The clips page and the stack have the
        column the user is looking at.
        """
        hosts = [grid]
        vp = grid.viewport()
        if vp is not None:
            hosts.append(vp)
        for name in ("clips_page", "library_stack"):
            host = getattr(self, name, None)
            if host is not None:
                hosts.append(host)
        width = 0
        height = 0
        for host in hosts:
            try:
                width = max(width, int(host.width()))
                height = max(height, int(host.height()))
            except RuntimeError:
                continue
        # The list widget is still the short hidden stub when the shell has
        # already been sized to the work area. Eight cards was that stub
        # (four rows). The other four waited until a later resize. The card
        # column is the window minus the title, the tab row and the sort row.
        ui = getattr(self, "ui", None)
        if ui is not None:
            try:
                win_h = int(ui.height())
            except RuntimeError:
                win_h = 0
            if win_h >= 700:
                column = win_h - 180
                if column > height:
                    height = column
            panel = getattr(ui, "left_panel", None)
            if panel is not None:
                try:
                    width = max(width, int(panel.width()))
                except RuntimeError:
                    pass
        return width, height

    def _clips_shelf_capacity(self) -> int:
        """How many cards the current viewport can hold. 0 when it has no size yet."""
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return 0
        width, height = self._clips_card_area_size(grid)
        if width < 80 or height < 80:
            return 0
        spacing = max(0, int(grid.spacing()))
        cell_w = max(1, _clips_card_cell_size(self).width())
        cols = max(1, (width + spacing) // (cell_w + spacing))
        cell_h = max(1, _clips_card_cell_size(self).height() + spacing)
        # Include any partially visible bottom row so peeking cards at the fold
        # are pre-materialized before ShowWindow instead of popping in live.
        rows = max(1, (height + cell_h - 1) // cell_h)
        return cols * rows

    def _clips_fitted_slot_count(self) -> int:
        """Number of existing items that fit the shared first-screen capacity."""
        grid = getattr(self, "grid_clips", None)
        return min(grid.count(), self._clips_shelf_capacity()) if grid is not None else 0

    def _clips_shelf_items(self, slots: int) -> list:
        """Placeholders that belong on the current screen.

        At the top of the grid, visualRect under-counts until the window is
        mapped, so the first ``slots`` cards are taken in order. Once the user
        has scrolled, the laid-out rects are the ones on screen.
        """
        grid = getattr(self, "grid_clips", None)
        if grid is None or slots <= 0:
            return []
        bar = grid.verticalScrollBar()
        # Startup scrollbar range changes are not a user scroll. The first
        # `slots` cards are the ones the pane will show once it is mapped.
        if (
            bar is not None
            and int(bar.value()) > 0
            and not getattr(self, "_clips_startup_fill_pending", False)
        ):
            return self._clips_visible_items()
        out = []
        for i in range(grid.count()):
            if len(out) >= slots:
                break
            item = grid.item(i)
            if item is None or item.isHidden():
                continue
            out.append(item)
        return out

    def _clips_visible_items(self, areas: list[QRect] | None = None) -> list:
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return []
        vp = grid.viewport()
        if vp is None:
            return []
        primary, *other = [vp.rect()] if areas is None else areas
        out = []
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None or item.isHidden():
                continue
            idx = grid.indexFromItem(item)
            if not idx.isValid():
                continue
            rect = grid.visualRect(idx)
            if primary.intersects(rect) or any(area.intersects(rect) for area in other):
                out.append(item)
        return out

    def _materialize_clip_grid_item(self, item) -> ClipCard | None:
        card = self._attach_clip_card_to_grid_item(item)
        if (card is None or not getattr(self, "_clips_progressive_active", False)
                or getattr(self, "_clips_scan_active", False)):
            return card
        key = self._grid_item_clip_key(item)
        if key:
            grid = self.grid_clips
            self._clips_poster_indexes[key] = QPersistentModelIndex(grid.indexFromItem(item))
        if not card.has_thumbnail():
            card.set_unavailable(no_preview=False)
        return card

    def _clips_refresh_viewport(self) -> None:
        """Materialize visible ClipCards and keep them for later visits.

        Quick keeps every ClipCard for the session. Progressive used to evict
        off-screen widgets under a live-cap; fast scroll then looked like a
        reprinting press. Once printed, cards stay.
        """
        startup = bool(getattr(self, "_clips_startup_fill_pending", False))
        scrolling = bool(getattr(self, "_clips_scroll_active", False))
        if not getattr(self, "_clips_progressive_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        if getattr(self, "_library_panel_mode", "clips") != "clips":
            if not grid.isVisible():
                return
        if time.monotonic() < getattr(self, "_clips_selection_priority_until", 0.0):
            self._schedule_clips_viewport_refresh(_CLIP_VIEWPORT_SCROLL_MS, keep=True)
            return
        window = getattr(self, "ui", None)
        window_up = window is not None and window.isVisible()
        vp = grid.viewport()
        if window_up:
            try:
                grid.executeDelayedItemsLayout()
            except Exception:
                pass
        height = int(vp.height()) if vp is not None else 0
        area_w, area_h = self._clips_card_area_size(grid)
        if area_h > height:
            height = area_h
        # Do not wait for the window to be mapped. The six fast cards were
        # built from the short list while it was still hidden. Refusing that
        # until ShowWindow, and relaying the whole grid on every incoming
        # batch, left the shelf blank for several seconds.
        if height < 80:
            if startup or getattr(self, "_clips_scan_active", False):
                QTimer.singleShot(16, self._clips_refresh_viewport)
            return

        slots = self._clips_fitted_slot_count()
        if slots <= 0:
            if startup:
                retries = int(getattr(self, "_clips_fit_retries", 0)) + 1
                self._clips_fit_retries = retries
                if retries <= 40:
                    QTimer.singleShot(50, self._clips_refresh_viewport)
            return
        scan_active = getattr(self, "_clips_scan_active", False)
        buffer_items = []
        if scan_active or not grid.isVisible():
            items = self._clips_shelf_items(slots)
        else:
            items = self._clips_visible_items()
            view = vp.rect()
            row_height = _clips_card_cell_size(self).height() + grid.spacing()
            direction = getattr(self, "_clips_scroll_direction", 1)
            ahead_y = (view.bottom() + 1) if direction > 0 else (view.top() - 3 * row_height)
            ahead_poster_rect = QRect(0, ahead_y, view.width(), 3 * row_height)
            behind_y = (view.top() - row_height) if direction > 0 else (view.bottom() + 1)
            behind_rect = QRect(0, behind_y, view.width(), row_height)
            visible_ids = {id(it) for it in items}
            nearby = [
                it
                for it in self._clips_visible_items([ahead_poster_rect, behind_rect])
                if id(it) not in visible_ids
            ]
            if not getattr(self, "_clips_eager_cards_pending", False):
                self._clips_posters().set_view(
                    self._clips_missing_poster_paths(items),
                    self._clips_missing_poster_paths(nearby),
                )
            if not startup and row_height > 0:
                ahead_card_y = (
                    (view.bottom() + 1) if direction > 0 else (view.top() - 2 * row_height)
                )
                ahead_card_rect = QRect(0, ahead_card_y, view.width(), 2 * row_height)
                ahead_cards = []
                behind_cards = []
                for it in nearby:
                    idx = grid.indexFromItem(it)
                    if not idx.isValid():
                        continue
                    rect = grid.visualRect(idx)
                    if ahead_card_rect.intersects(rect):
                        ahead_cards.append(it)
                    elif behind_rect.intersects(rect):
                        behind_cards.append(it)
                buffer_items = ahead_cards + behind_cards
        pending = [item for item in items if grid.itemWidget(item) is None] + [
            item for item in buffer_items if grid.itemWidget(item) is None
        ]
        deadline = time.perf_counter() + _CLIP_VIEWPORT_BUDGET_S
        built = False
        for item in pending:
            if built and time.perf_counter() >= deadline:
                delay = _CLIP_VIEWPORT_SCROLL_MS if scrolling else _CLIP_VIEWPORT_GAP_MS
                self._schedule_clips_viewport_refresh(delay, keep=True)
                return
            self._materialize_clip_grid_item(item)
            built = True

        if startup:
            self._clips_startup_fill_pending = False
            self._clips_fit_retries = 0
            shown = 0
            for item in self._clips_shelf_items(slots):
                if item is not None and grid.itemWidget(item) is not None:
                    shown += 1
            logging.info(
                "Clips shelf: %d cards on the fitted pane (viewport %dx%d)",
                shown,
                int(vp.width()) if vp is not None else 0,
                height,
            )
        # visualRect was often 0×0 until this layout pass — shelf flush needs a redo.
        self._schedule_clip_card_edge_sync()
        self._schedule_clips_idle_fill()
