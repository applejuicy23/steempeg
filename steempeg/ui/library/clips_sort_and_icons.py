"""Clips sorting, game names, icon shape refresh, view mode, and card sizing."""
from __future__ import annotations

import os
import re
from PySide6.QtCore import Qt, QTimer, QItemSelection, QItemSelectionModel
from PySide6.QtGui import QIcon, QPixmap
from steempeg.core import games
from steempeg.library.scan import ScannedClip, clip_folder_default_sort_key
from steempeg.core.dash import health
from steempeg.ui.library.filters import clip_folder_sort_key
from steempeg.infra.locale_time import parse_clip_datetime_text
from steempeg.ui.pro_appearance import themed_asset_path
from steempeg.ui.library.clips_viewport import _clips_card_cell_size


class LibrarySortIconsMixin:
    """Mixin slice extracted from ``steempeg.ui.library.controller.LibraryMixin``."""

    def apply_clips_sorting(self):
        """ FAST INDEPENDENT SORTING ENGINE """
        if not hasattr(self.ui, 'table_clips'): return
        table = self.ui.table_clips
        sort_idx = self.combo_sort.currentIndex()
        selected_keys = self._table_selected_clip_keys()
        current_cell = table.item(table.currentRow(), 0)
        current_key = self._clip_key(current_cell.data(Qt.UserRole)) if current_cell else ""
        current_column = table.currentColumn()

        # Freezing graphics and signals for instant speed
        table.setUpdatesEnabled(False)
        was_blocked = table.blockSignals(True)
        # Qt's built-in table sort MUST stay off. With setSortingEnabled(True),
        # every setItem re-sorts by the header (game name) and setRowHidden
        # sticks to row indexes — Clear then looks like «old filter block,
        # then everyone else» because Default order never actually lands.
        table.setSortingEnabled(False)
        
        all_data = []
        for row in range(table.rowCount()):
            is_hidden = table.isRowHidden(row)
            row_items = [table.takeItem(row, col) for col in range(table.columnCount())]
            all_data.append({ 'table_items': row_items, 'orig_row': row, 'hidden': is_hidden })
            
        
        def get_sort_key(data):
            r = data['table_items']
            
            if sort_idx == 0:
                # Steam folder stamp (stable across Refresh); FS mtime only as fallback.
                clip_path = r[0].data(Qt.UserRole) if r[0] else ""
                return (
                    clip_folder_default_sort_key(clip_path),
                    os.path.normcase(os.path.normpath(str(clip_path or ""))),
                )
                
            if sort_idx in (1, 2): # GAME NAME
                txt = r[0].text().lower() if r[0] else ""
                return re.sub(r'[^a-zа-я0-9]', '', txt)
                
            if sort_idx in (3, 4): # TYPE
                txt = r[1].text().lower() if r[1] else ""
                return re.sub(r'[^a-zа-я0-9]', '', txt)

            if sort_idx in (5, 6): # HEALTH
                level = self._row_display_health_level(r[0]) if r[0] else health.ClipHealth.HEALTHY.value
                rank = {
                    health.ClipHealth.HEALTHY.value: 3,
                    health.ClipHealth.CURED.value: 2,
                    health.ClipHealth.DEGRADED.value: 1,
                    health.ClipHealth.DEAD.value: 0,
                }
                return rank.get(level, 1)
                
            if sort_idx in (7, 8): # DATE
                txt = re.sub(r'\s+', ' ', r[2].text().strip()) if r[2] else ""
                qdt = parse_clip_datetime_text(txt)
                if qdt is not None:
                    return qdt.toSecsSinceEpoch()
                return 0
                    
            if sort_idx in (9, 10): # DURATION
                txt = r[3].text() if r[3] else ""
                h = int(re.search(r'(\d+)h', txt).group(1)) if 'h' in txt else 0
                m = int(re.search(r'(\d+)m', txt).group(1)) if 'm' in txt else 0
                s = int(re.search(r'(\d+)s', txt).group(1)) if 's' in txt else 0
                return h * 3600 + m * 60 + s

            if sort_idx in (11, 12):  # FOLDER (library root / parent dir)
                clip_path = r[0].data(Qt.UserRole) if r[0] else ""
                roots = getattr(self, "clips_folders", None) or []
                return clip_folder_sort_key(clip_path, roots)

            return data['orig_row']

       
        reverse = sort_idx in (0, 2, 4, 6, 8, 10, 12)
        if sort_idx == 0:
            # Newest stamp first, then stable path (avoid reverse=True flipping the path).
            def default_order(data):
                stamp, path_key = get_sort_key(data)
                return (-float(stamp), path_key)

            all_data.sort(key=default_order)
        else:
            all_data.sort(key=get_sort_key, reverse=reverse)
        
        selection = QItemSelection()
        current_row = -1
        model = table.model()
        last_column = table.columnCount() - 1
        for new_row, data in enumerate(all_data):
            for col, item in enumerate(data['table_items']):
                table.setItem(new_row, col, item)
            table.setRowHidden(new_row, data['hidden'])
            title = table.item(new_row, 0)
            key = self._clip_key(title.data(Qt.UserRole)) if title else ""
            if key in selected_keys:
                selection.select(model.index(new_row, 0), model.index(new_row, last_column))
            if key and key == current_key:
                current_row = new_row

        # The table keeps selection indexes when rows are repopulated in place.
        # Restore by clip path before syncing the grid, without opening a preview.
        selection_model = table.selectionModel()
        selection_model.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if current_row >= 0:
            selection_model.setCurrentIndex(
                model.index(current_row, current_column),
                QItemSelectionModel.SelectionFlag.NoUpdate,
            )

        # Keep session snapshot rows aligned with the visible table order.
        rows = getattr(self, "_library_clip_rows", None)
        if rows:
            by_path = {os.path.normpath(r.full_path): r for r in rows}
            ordered: list[ScannedClip] = []
            seen: set[str] = set()
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                path = item.data(Qt.UserRole) if item else None
                if not path:
                    continue
                key = os.path.normpath(str(path))
                stored = by_path.get(key)
                if stored is not None and key not in seen:
                    ordered.append(stored)
                    seen.add(key)
            for stored in rows:
                key = os.path.normpath(stored.full_path)
                if key not in seen:
                    ordered.append(stored)
                    seen.add(key)
            self._library_clip_rows = ordered
            
        table.blockSignals(was_blocked)
        table.setUpdatesEnabled(True)
        # Keep auto-sort off after reorder (re-enable would wipe Default immediately).
        table.setSortingEnabled(False)
        
        
        if hasattr(self, 'fast_sync_grid'):
            self.fast_sync_grid()
        if hasattr(self, "_sync_progressive_grid_filter_visibility"):
            self._sync_progressive_grid_filter_visibility()
        self.sync_grid_from_table_selection()
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()

    def get_game_name(self, app_id, *, allow_fetch: bool = True):
        app_id = str(app_id)
        # 1. Cache first
        if app_id in self.game_names_cache:
            return self.game_names_cache[app_id]
        # 1b. Local Steam appmanifest (installed libraries)
        local = games.find_local_steam_game_name(app_id)
        if local:
            self.game_names_cache[app_id] = local
            self.save_json_cache()
            return local
        if not allow_fetch:
            return f"Unknown Game ({app_id})"
        # 2. Otherwise, ask Steam once and remember
        name = games.fetch_game_name(app_id)
        if name:
            self.game_names_cache[app_id] = name
            self.save_json_cache()
            return name
        return f"Unknown Game ({app_id})"

    def _icon_from_disk(self, icon_path: str, app_id: str | None = None) -> QIcon:
        pixmap = QPixmap(icon_path)
        if pixmap.isNull():
            return QIcon()
        from steempeg.ui.icon_shape import shaped_game_icon

        icon = shaped_game_icon(pixmap)
        if app_id:
            self.game_icons_cache[str(app_id)] = icon
        return icon

    def refresh_game_icon_shapes(self, shape: str | None = None) -> None:
        """Re-shape cached game icons after Settings → Visual change (in-place, no grid rebuild)."""
        import logging

        from steempeg.core.rendered_media import parse_app_id_from_clip_folder
        from steempeg.ui.icon_shape import get_icon_shape, set_icon_shape

        if shape is not None:
            set_icon_shape(shape)
        applied = get_icon_shape()
        logging.info("Game icon shape → %s", applied)

        cache = getattr(self, "game_icons_cache", None)
        if isinstance(cache, dict):
            cache.clear()

        if hasattr(self.ui, "table_clips"):
            table = self.ui.table_clips
            seen: set[str] = set()
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if not item:
                    continue
                clip_path = item.data(Qt.UserRole)
                app_id = None
                if clip_path:
                    app_id = parse_app_id_from_clip_folder(os.path.basename(str(clip_path)))
                if not app_id:
                    app_id = self._app_id_for_clip_path(clip_path)
                if not app_id or app_id in seen:
                    continue
                seen.add(app_id)
                icon = self.get_game_icon(app_id, allow_download=False)
                if not icon.isNull():
                    # Table rows only — grid is handled in a single pass below.
                    for r in range(table.rowCount()):
                        cell = table.item(r, 0)
                        if not cell:
                            continue
                        if self._app_id_for_clip_path(cell.data(Qt.UserRole)) != app_id:
                            continue
                        cell.setIcon(icon)
            try:
                table.viewport().update()
            except Exception as exc:
                logging.debug("clips table viewport update failed: %s", exc)

        try:
            self._refresh_grid_game_icon_shapes()
        except Exception:
            logging.exception("grid icon shape refresh failed")

        try:
            self._refresh_queue_game_icon_shapes()
        except Exception:
            logging.exception("queue icon shape refresh failed")

        try:
            self._refresh_header_game_icon_shapes()
        except Exception:
            logging.exception("header icon shape refresh failed")

        if hasattr(self, "table_rendered") and self.table_rendered is not None:
            try:
                from steempeg.ui.icon_shape import shaped_game_icon

                _icon_role = Qt.ItemDataRole.UserRole + 8
                for row in range(self.table_rendered.rowCount()):
                    item = self.table_rendered.item(row, 0)
                    if not item:
                        continue
                    path = item.data(_icon_role) or ""
                    if path and os.path.isfile(str(path)):
                        pix = QPixmap(str(path))
                        if not pix.isNull():
                            item.setIcon(shaped_game_icon(pix))
                self.table_rendered.viewport().update()
            except Exception as exc:
                logging.warning("rendered icon refresh failed: %s", exc)

    def _refresh_grid_game_icon_shapes(self) -> None:
        """Update existing ClipCard icon_label pixmaps without rebuilding the grid."""
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_shape import (
            ICON_SHAPE_CIRCLE,
            get_icon_shape,
            shaped_game_icon_pixmap,
        )

        unknown = get_resource_path("unknown_icon.png")

        def _reshape_card(card, pix_path: str, *, force_circle: bool = False) -> None:
            if card is None or not hasattr(card, "icon_label"):
                return
            if not pix_path or not os.path.isfile(pix_path):
                pix_path = unknown
                force_circle = True
            if not pix_path or not os.path.isfile(pix_path):
                return
            src = QPixmap(pix_path)
            if src.isNull():
                return
            shape = (
                ICON_SHAPE_CIRCLE
                if force_circle or os.path.basename(pix_path).lower() == "unknown_icon.png"
                else get_icon_shape()
            )
            from steempeg.ui.icon_utils import apply_square_icon

            apply_square_icon(
                card.icon_label,
                shaped_game_icon_pixmap(src, 24, shape),
                24,
            )

        if hasattr(self, "grid_clips"):
            for idx in range(self.grid_clips.count()):
                item = self.grid_clips.item(idx)
                if item is None:
                    continue
                clip_path = item.data(Qt.UserRole + 1)
                app_id = self._app_id_for_clip_path(clip_path)
                icon_path = (
                    games.game_icon_cache_path(self.cache_dir, app_id) if app_id else ""
                )
                _reshape_card(self.grid_clips.itemWidget(item), icon_path)

        if hasattr(self, "grid_rendered") and hasattr(self, "table_rendered"):
            _icon_role = Qt.ItemDataRole.UserRole + 8
            for idx in range(self.grid_rendered.count()):
                item = self.grid_rendered.item(idx)
                if item is None:
                    continue
                icon_path = ""
                row = item.data(Qt.UserRole)
                if isinstance(row, int):
                    cell = self.table_rendered.item(row, 0)
                    if cell is not None:
                        icon_path = cell.data(_icon_role) or ""
                _reshape_card(self.grid_rendered.itemWidget(item), str(icon_path or ""))

    def _refresh_queue_game_icon_shapes(self) -> None:
        """Re-shape game icons on existing queue cards (no panel rebuild)."""
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_shape import shaped_game_icon_pixmap
        from steempeg.ui.queue_card_shared import set_game_icon_label

        panel = getattr(self, "render_queue_panel", None)
        if panel is None:
            return
        for card in getattr(panel, "_card_widgets", []) or []:
            job = getattr(card, "_job", None)
            if job is None:
                continue
            if hasattr(card, "_game_icon"):
                set_game_icon_label(card._game_icon, job, size=28)
            icon_label = getattr(card, "_icon_label", None)
            if icon_label is None:
                continue
            icon_path = getattr(job, "game_icon_path", "") or ""
            unknown = get_resource_path("unknown_icon.png")
            pix_path = icon_path if icon_path and os.path.exists(icon_path) else unknown
            if pix_path and os.path.exists(pix_path):
                from steempeg.ui.icon_utils import apply_square_icon

                src = QPixmap(pix_path)
                shaped = shaped_game_icon_pixmap(src, 24) if not src.isNull() else None
                apply_square_icon(icon_label, shaped, 24)

    def _refresh_header_game_icon_shapes(self) -> None:
        """Re-shape player header / bottom summary / center place logo icons."""
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_shape import (
            ICON_SHAPE_CIRCLE,
            shaped_game_icon_pixmap,
        )

        path = self._resolve_header_game_icon_path()
        unknown = get_resource_path("unknown_icon.png")
        if not path or not os.path.isfile(path):
            path = unknown
        is_unknown = os.path.basename(path).lower() == "unknown_icon.png"
        shape = ICON_SHAPE_CIRCLE if is_unknown else None

        from steempeg.ui.icon_utils import apply_square_icon
        from steempeg.ui.player_header_layout import player_header_icon_px

        header_icon_px = player_header_icon_px(self)
        for attr, size in (
            ("custom_icon_label", header_icon_px),
            ("bottom_icon_label", 24),
        ):
            label = getattr(self, attr, None)
            if label is None:
                continue
            label.setStyleSheet("background: transparent; border: none;")
            src = QPixmap(path)
            shaped = shaped_game_icon_pixmap(src, size, shape) if not src.isNull() else None
            apply_square_icon(label, shaped, size)

        place = getattr(self, "place_logo", None)
        if place is not None and place.isVisible():
            logo_path = themed_asset_path("logo.png")
            place_path = path
            if is_unknown and logo_path and os.path.isfile(logo_path):
                place_path = logo_path
            place.setStyleSheet("background: transparent; border: none;")
            src = QPixmap(place_path)
            shaped = shaped_game_icon_pixmap(src, 80, shape) if not src.isNull() else None
            apply_square_icon(place, shaped, 80)

    def _icon_path_for_current_rendered(self) -> str:
        """Game icon path for the active Rendered-videos selection (if any)."""
        _icon_role = Qt.ItemDataRole.UserRole + 8
        _game_role = Qt.ItemDataRole.UserRole + 6
        table = getattr(self, "table_rendered", None)
        if table is not None:
            row = table.currentRow()
            if row >= 0:
                item = table.item(row, 0)
                if item is not None:
                    stored = item.data(_icon_role) or ""
                    if stored and os.path.isfile(str(stored)):
                        return str(stored)
                    if (item.data(_game_role) or "") == "Unknown":
                        from steempeg.infra.paths import get_resource_path

                        unknown = get_resource_path("unknown_icon.png")
                        return unknown if os.path.isfile(unknown) else ""

        file_path = getattr(self, "_rendered_media_path", None) or ""
        if file_path and hasattr(self, "_resolved_rendered_meta"):
            try:
                _title, icon_path, _thumb, is_unknown, _key = self._resolved_rendered_meta(
                    file_path, os.path.basename(str(file_path))
                )
            except Exception:
                icon_path = ""
                is_unknown = False
            if icon_path and os.path.isfile(str(icon_path)):
                return str(icon_path)
            if is_unknown:
                from steempeg.infra.paths import get_resource_path

                unknown = get_resource_path("unknown_icon.png")
                return unknown if os.path.isfile(unknown) else ""
        return ""

    def _resolve_header_game_icon_path(self) -> str:
        """Best path for the player header game icon (clips or rendered)."""
        panel = getattr(self, "_library_panel_mode", "clips")
        rendered_path = getattr(self, "_rendered_media_path", None)
        if panel == "rendered" or rendered_path:
            rendered_icon = self._icon_path_for_current_rendered()
            if rendered_icon:
                # Keep current_game_icon in sync so later refreshes stay correct.
                self.current_game_icon = rendered_icon
                return rendered_icon

        path = getattr(self, "current_game_icon", "") or ""
        if path and os.path.isfile(path):
            return path

        # Last resort: re-derive from sticky export clip / preview clip.
        clip_path = None
        if hasattr(self, "_current_header_clip_path"):
            try:
                clip_path = self._current_header_clip_path()
            except Exception:
                clip_path = None
        if not clip_path:
            clip_path = getattr(self, "_preview_clip_path", None)
        if clip_path:
            parts = os.path.basename(str(clip_path)).split("_")
            if len(parts) >= 2 and parts[1].isdigit():
                cache_icon = games.game_icon_cache_path(self.cache_dir, parts[1])
                if os.path.isfile(cache_icon):
                    self.current_game_icon = cache_icon
                    return cache_icon
        return path or ""

    def _app_id_for_clip_path(self, clip_path: str | None) -> str | None:
        if not clip_path:
            return None
        parts = os.path.basename(clip_path).split("_")
        if len(parts) >= 4 and parts[1].isdigit():
            return parts[1]
        return None

    def _apply_game_icon_to_rows(self, app_id: str, icon: QIcon) -> None:
        if icon.isNull() or not hasattr(self.ui, "table_clips"):
            return

        app_id = str(app_id)
        table = self.ui.table_clips
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if not item:
                continue
            if self._app_id_for_clip_path(item.data(Qt.UserRole)) != app_id:
                continue
            item.setIcon(icon)

        if not hasattr(self, "grid_clips"):
            return
        for idx in range(self.grid_clips.count()):
            item = self.grid_clips.item(idx)
            if item is None:
                continue
            clip_path = item.data(Qt.UserRole + 1)
            if self._app_id_for_clip_path(clip_path) != app_id:
                continue
            card = self.grid_clips.itemWidget(item)
            if card is None or not hasattr(card, "icon_label"):
                continue
            icon_path = games.game_icon_cache_path(self.cache_dir, app_id)
            if os.path.isfile(icon_path):
                pixmap = QPixmap(icon_path)
                if not pixmap.isNull():
                    from steempeg.ui.icon_shape import shaped_game_icon_pixmap
                    from steempeg.ui.icon_utils import apply_square_icon

                    apply_square_icon(
                        card.icon_label,
                        shaped_game_icon_pixmap(pixmap, 24),
                        24,
                    )

    def _backfill_missing_game_icons(self) -> None:
        """Retry icon fetch for games that still show a blank list icon after scan."""
        if not hasattr(self.ui, "table_clips"):
            return

        missing: set[str] = set()
        for row in range(self.ui.table_clips.rowCount()):
            item = self.ui.table_clips.item(row, 0)
            if not item or not item.icon().isNull():
                continue
            app_id = self._app_id_for_clip_path(item.data(Qt.UserRole))
            if app_id:
                missing.add(app_id)

        if not missing:
            return

        for app_id in sorted(missing):
            icon = self.get_game_icon(app_id, allow_download=True)
            if not icon.isNull():
                self._apply_game_icon_to_rows(app_id, icon)

    def get_game_icon(self, app_id, *, allow_download: bool = True):
        app_id = str(app_id)
        cached = self.game_icons_cache.get(app_id)
        if cached is not None and not cached.isNull():
            return cached
        icon_path = games.game_icon_cache_path(self.cache_dir, app_id)
        if not os.path.isfile(icon_path) or os.path.getsize(icon_path) <= 100:
            if not allow_download or not games.download_icon(app_id, self.cache_dir):
                return QIcon()
            icon_path = games.game_icon_cache_path(self.cache_dir, app_id)
        icon = self._icon_from_disk(icon_path, app_id)
        if icon.isNull():
            self.game_icons_cache.pop(app_id, None)
        return icon

    def apply_clips_view_mode(self, mode, *, relayout: bool = True):
        # Always apply table/grid visibility — chrome mode can desync from the
        # real view after restore, and a silent "already grid" must still flip.
        if mode == "list":
            self.grid_clips.hide()
            self.ui.table_clips.show()
        else:
            self.ui.table_clips.hide()
            self.grid_clips.show()

            # HARD GEOMETRY RECALCULATION — only when the user flips List↔Grid
            # or geometry truly changed. Tab switches must not pay doItemsLayout.
            if relayout:
                self.grid_clips.doItemsLayout()

            if self.grid_clips.selectedItems():
                self.grid_clips.scrollToItem(self.grid_clips.selectedItems()[0])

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
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()

    def apply_clips_card_size(self) -> None:
        """Re-grid Clips cards for the current ``_clips_card_size``."""
        from steempeg.ui.library.card_sizes import card_grid_size, card_size_spec

        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        size = getattr(self, "_clips_card_size", "big")
        spec = card_size_spec(size)
        progressive = bool(getattr(self, "_clips_progressive_active", False))
        if progressive:
            self._queue_clips_traversed(grid)
        grid.setSpacing(spec.spacing)
        grid.setGridSize(card_grid_size(size))
        live = getattr(self, "_clip_live_paths", None)
        if isinstance(live, set):
            live.clear()
        previously_materialized = []
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            item.setSizeHint(_clips_card_cell_size(self))
            w = grid.itemWidget(item)
            if w is not None:
                if progressive and not item.isHidden():
                    previously_materialized.append(item)
                grid.removeItemWidget(item)
                w.deleteLater()
        # Layout first — visualRect is often 0×0 until this pass, and the old
        # order (refresh then layout) left empty placeholders after Small.
        try:
            grid.doItemsLayout()
        except Exception:
            pass
        # Size change must rematerialize even when progressive is off (full
        # Refresh) or scroll-idle gating would skip the viewport pass.
        self._clips_scroll_active = False
        if progressive:
            self._clips_last_painted_view = None
            self._clips_refresh_viewport()
            self._queue_clips_seen(previously_materialized)
            self._schedule_clips_idle_fill()
            # Second chance after Qt settles the new grid geometry.
            QTimer.singleShot(0, self._clips_refresh_viewport)
            QTimer.singleShot(50, self._clips_refresh_viewport)
        else:
            for i in range(grid.count()):
                item = grid.item(i)
                if item is not None and not item.isHidden():
                    self._attach_clip_card_to_grid_item(item)
        # Force selection chrome onto the new widgets (bookkeeping may still
        # match the table and early-return otherwise).
        self._clips_visual_selected_rows = None
        if hasattr(self, "_sync_grid_card_visuals"):
            self._sync_grid_card_visuals()
        QTimer.singleShot(0, self._sync_library_scrollbars)
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()
