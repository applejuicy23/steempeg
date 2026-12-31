"""Clips filtering, search query matching, notes, tags, and filter popup positioning."""
from __future__ import annotations

import os
from PySide6.QtCore import Qt, QPoint, QTimer
from PySide6.QtGui import QBrush, QColor
from steempeg.ui import design_tokens as tok
from steempeg.ui.library.filters import FilterMenu
from steempeg.ui.library.grid_view import ClipCard


class LibraryFiltersTagsNotesMixin:
    """Mixin slice extracted from ``steempeg.ui.library.controller.LibraryMixin``."""

    def fast_sync_grid(self):
        """ INSTANT GRID SYNCHRONIZATION """
        if not hasattr(self, 'grid_clips') or not hasattr(self.ui, 'table_clips'): return

        grid = self.grid_clips
        table = self.ui.table_clips

        grid.setUpdatesEnabled(False)
        grid.blockSignals(True)

        # 1. Create a dictionary for quick lookup clip_path -> row_index in the table
        table_order = {}
        for row in range(table.rowCount()):
            t_item = table.item(row, 0)
            if t_item:
                clip_path = t_item.data(Qt.UserRole)
                if clip_path:
                    key = os.path.normcase(os.path.normpath(str(clip_path)))
                    # Saving the index and visibility status
                    table_order[key] = {'row': row, 'hidden': table.isRowHidden(row)}

        # 2. Gently update grid elements
        for i in range(grid.count()):
            item = grid.item(i)
            clip_path = item.data(Qt.UserRole + 1)
            hidden = True
            key = (
                os.path.normcase(os.path.normpath(str(clip_path)))
                if clip_path
                else ""
            )
            if key and key in table_order:
                info = table_order[key]
                # Sort key only — never visible. (Opacity-dimmed cards used to show
                # this as a ghost "000084" in the thumb area.)
                item.setText(f"{info['row']:06d}")
                item.setForeground(QBrush(QColor(0, 0, 0, 0)))
                item.setData(Qt.UserRole, info['row'])
                hidden = info['hidden']
            item.setHidden(hidden)
        # 3. Qt's built-in ultra-fast sort
        grid.sortItems(Qt.AscendingOrder)
        # Drop the sort-key text so it cannot bleed through translucent cards.
        for i in range(grid.count()):
            item = grid.item(i)
            if item is not None:
                item.setText("")

        grid.blockSignals(False)
        grid.setUpdatesEnabled(True)
        try:
            grid.doItemsLayout()
        except Exception:
            pass
        if hasattr(self, "sync_clip_card_edge_roles"):
            QTimer.singleShot(0, self.sync_clip_card_edge_roles)
        # Progressive only attaches ClipCards for the viewport. sortItems moves
        # placeholders into view without a scroll event — rematerialize once or
        # the first screen stays blank. Do not stack schedule+50ms+warm (startup storm).
        if getattr(self, "_clips_progressive_active", False):
            if getattr(self, "_startup_settle_active", False):
                # Cold-start: wait past the settle veil, then one viewport fill.
                QTimer.singleShot(400, self._clips_refresh_viewport)
            else:
                QTimer.singleShot(0, self._clips_refresh_viewport)

    def _library_filter_row_matches(self, row: int, saved: dict) -> bool:
        """Whether table row ``row`` should stay visible under ``saved_filter_state``."""
        from steempeg.ui.library.filters import (
            FilterMenu,
            _library_root_for_clip,
            _row_display_health_level,
        )

        table = self.ui.table_clips
        item_game = table.item(row, 0)
        item_type = table.item(row, 1)
        item_date = table.item(row, 2)
        item_dur = table.item(row, 3)

        selected_games = set(saved.get("games") or [])
        selected_types = set(saved.get("types") or [])
        selected_health = set(saved.get("health") or [])
        selected_folders = list(saved.get("folders") or [])
        roots = list(getattr(self, "clips_folders", None) or [])

        if saved.get("match_none"):
            return False

        # Active filter with an explicit empty games list = match nothing.
        if "games" in saved and not selected_games:
            return False

        if selected_games and item_game and item_game.text().strip() not in selected_games:
            return False
        if selected_types and item_type and item_type.text().strip() not in selected_types:
            return False
        if selected_health and item_game:
            if _row_display_health_level(item_game) not in selected_health:
                return False
        if selected_folders and item_game:
            clip_path = item_game.data(Qt.UserRole) or ""
            root = _library_root_for_clip(clip_path, roots)
            folder_keys = {
                os.path.normcase(os.path.normpath(p)) for p in selected_folders if p
            }
            if root is None or os.path.normcase(os.path.normpath(root)) not in folder_keys:
                return False
        if "tags" in saved and saved.get("tags") is not None and item_game:
            tag_store = getattr(self, "tag_store", None)
            if tag_store is not None:
                clip_path = item_game.data(Qt.UserRole) or ""
                if not tag_store.item_matches_tag_filter(
                    "clips", clip_path, set(saved.get("tags") or [])
                ):
                    return False
        if not self._clip_row_matches_search(row):
            return False

        min_date = saved.get("min_date")
        max_date = saved.get("max_date")
        min_time = saved.get("min_time")
        max_time = saved.get("max_time")
        min_dur_t = saved.get("min_dur")
        max_dur_t = saved.get("max_dur")
        min_time_sec = FilterMenu._qtime_to_sec(min_time) if min_time is not None else 0
        max_time_sec = (
            FilterMenu._qtime_to_sec(max_time) if max_time is not None else 24 * 3600 - 1
        )
        min_dur = FilterMenu._qtime_to_sec(min_dur_t) if min_dur_t is not None else 0
        max_dur = FilterMenu._qtime_to_sec(max_dur_t) if max_dur_t is not None else 0
        skip_duration = max_dur <= 0 and min_dur <= 0

        if item_date is not None:
            q_dt = FilterMenu._parse_row_datetime(item_date.text())
            if q_dt is not None:
                r_date = q_dt.date()
                if min_date is not None and hasattr(min_date, "isValid") and min_date.isValid():
                    if r_date < min_date:
                        return False
                if max_date is not None and hasattr(max_date, "isValid") and max_date.isValid():
                    if r_date > max_date:
                        return False
                r_time = (
                    q_dt.time().hour() * 3600
                    + q_dt.time().minute() * 60
                    + q_dt.time().second()
                )
                if r_time < min_time_sec or r_time > max_time_sec:
                    return False

        if item_dur is not None and not skip_duration:
            # Progressive shallow rows keep ``--:--`` until MPD backfill — do not
            # treat unknown duration as 0s (that hid whole games and made Apply
            # look broken when unchecking pills).
            dur_text = (item_dur.text() or "").strip()
            if dur_text and dur_text not in ("--:--", "—", "--"):
                r_dur = FilterMenu._parse_row_duration(dur_text)
                if r_dur < min_dur or r_dur > max_dur:
                    return False
        return True

    def reapply_saved_library_filters(self, *, scroll_top: bool = False) -> None:
        """Push ``saved_filter_state`` onto table + grid (or show everything).

        Fixes the portable desync where the filter popup looks cleared (no saved
        active state / defaults) while rows stay hidden from an earlier Apply —
        ghost cards and a blank strip you can still click.

        Always re-runs the current Sorting combo (Default, etc.) so Clear does
        not leave Progressive/discover order with the old filter block first.
        """
        if not hasattr(self.ui, "table_clips"):
            return
        table = self.ui.table_clips
        self._heal_stale_saved_library_filters()
        saved = getattr(self, "saved_filter_state", None)
        active = bool(saved and saved.get("active"))
        search_q = self._search_query_for_scope("clips")

        table.setUpdatesEnabled(False)
        try:
            if not active and not search_q:
                for row in range(table.rowCount()):
                    table.setRowHidden(row, False)
            elif not active and search_q:
                for row in range(table.rowCount()):
                    table.setRowHidden(row, not self._clip_row_matches_search(row, search_q))
            elif saved.get("match_none"):
                for row in range(table.rowCount()):
                    table.setRowHidden(row, True)
            else:
                for row in range(table.rowCount()):
                    table.setRowHidden(row, not self._library_filter_row_matches(row, saved))
                # Do not force-show selected / preview / queue rows that fall
                # outside the filter — filtered-out stays filtered-out.
        finally:
            table.setUpdatesEnabled(True)

        # Full-shelf sort — visibility alone left Progressive insert order, so
        # Clear looked like «old filter cards, then everyone else».
        self._restore_library_after_filter_change(scroll_top=scroll_top)
        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if hasattr(self, "sync_filter_pill_badge"):
            self.sync_filter_pill_badge()
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()
        # A filter can reveal FG rows whose duration backfill was skipped while
        # they were outside the live viewport. Queue one visible-only pass after
        # the grid settles so their card footers receive the duration.
        QTimer.singleShot(0, lambda: self._schedule_clip_duration_backfill(live_only=True))

    def _sync_progressive_grid_filter_visibility(self) -> None:
        """Sync Progressive grid item hidden flags from the table (by clip path).

        Only ``QListWidgetItem.setHidden`` — never ``card.setVisible``. Forcing
        ``setVisible(False)`` on ClipCards while filtering left widgets invisible
        after Clear (item unhidden, widget still hidden) so the old filter block
        stayed painted on top and the rest of the shelf looked bolted on.
        """
        if not getattr(self, "_clips_progressive_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if grid is None or table is None:
            return
        hidden_by_path: dict[str, bool] = {}
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.UserRole)
            if not path:
                continue
            key = os.path.normcase(os.path.normpath(str(path)))
            hidden_by_path[key] = bool(table.isRowHidden(row))
        for i in range(grid.count()):
            gitem = grid.item(i)
            if gitem is None:
                continue
            path = str(gitem.data(Qt.UserRole + 1) or "")
            key = os.path.normcase(os.path.normpath(path)) if path else ""
            hidden = hidden_by_path.get(key, True)
            gitem.setHidden(hidden)
            # Repair any card left invisible by older setVisible(False) abuse.
            card = grid.itemWidget(gitem)
            if card is not None:
                try:
                    if card.isHidden() or not card.isVisibleTo(grid):
                        card.setVisible(True)
                except RuntimeError:
                    pass
        posters = getattr(self, "_progressive_clip_posters", None)
        if posters is not None:
            posters.retain_paths({path for path, hidden in hidden_by_path.items() if not hidden})
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()

    def _restore_library_after_filter_change(self, *, scroll_top: bool = False) -> None:
        """Unhide/hide already applied on the table — re-assert Sorting + grid order.

        Clear/Apply must end in current combo order (Default = Steam stamp newest
        first), not Progressive discover order with the previous filter slice first.
        """
        if hasattr(self, "apply_sorting"):
            self.apply_sorting()
        elif hasattr(self, "apply_clips_sorting"):
            self.apply_clips_sorting()
        else:
            if hasattr(self, "fast_sync_grid"):
                self.fast_sync_grid()
            if hasattr(self, "_sync_progressive_grid_filter_visibility"):
                self._sync_progressive_grid_filter_visibility()
        if scroll_top:
            grid = getattr(self, "grid_clips", None)
            if grid is not None:
                try:
                    bar = grid.verticalScrollBar()
                    if bar is not None:
                        bar.setValue(0)
                except RuntimeError:
                    pass
                try:
                    grid.doItemsLayout()
                except Exception:
                    pass
            # New top of shelf after Clear — fill viewport cards under Default order.
            if getattr(self, "_clips_progressive_active", False):
                QTimer.singleShot(0, self._clips_refresh_viewport)

    def _count_active_clips_filter_categories(self) -> int:
        """How many Clips filter *categories* are narrowed (not match count)."""
        from steempeg.ui.library.filters import (
            FilterMenu,
            _library_root_for_clip,
            _row_display_health_level,
        )

        saved = getattr(self, "saved_filter_state", None)
        if not saved or not saved.get("active"):
            return 0
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None or table.rowCount() <= 0:
            return 0

        all_games: set[str] = set()
        all_types: set[str] = set()
        all_health: set[str] = set()
        all_folders: set[str] = set()
        roots = list(getattr(self, "clips_folders", None) or [])
        min_dt = None
        max_dt = None
        min_sec = None
        max_sec = None
        for row in range(table.rowCount()):
            g = table.item(row, 0)
            t = table.item(row, 1)
            d = table.item(row, 2)
            dur = table.item(row, 3)
            if g is not None:
                name = g.text().strip()
                if name:
                    all_games.add(name)
                all_health.add(_row_display_health_level(g))
                clip_path = g.data(Qt.UserRole) or ""
                root = _library_root_for_clip(clip_path, roots)
                if root:
                    all_folders.add(os.path.normcase(os.path.normpath(root)))
            if t is not None:
                tl = t.text().strip()
                if tl:
                    all_types.add(tl)
            if d is not None:
                q_dt = FilterMenu._parse_row_datetime(d.text())
                if q_dt is not None:
                    if min_dt is None or q_dt < min_dt:
                        min_dt = q_dt
                    if max_dt is None or q_dt > max_dt:
                        max_dt = q_dt
            if dur is not None:
                sec = FilterMenu._parse_row_duration(dur.text())
                if min_sec is None or sec < min_sec:
                    min_sec = sec
                if max_sec is None or sec > max_sec:
                    max_sec = sec

        n = 0
        sel_games = {str(x).strip() for x in (saved.get("games") or []) if str(x).strip()}
        if "games" in saved and all_games and sel_games != all_games:
            n += 1
        sel_types = {str(x).strip() for x in (saved.get("types") or []) if str(x).strip()}
        if "types" in saved and all_types and sel_types != all_types:
            n += 1
        sel_health = {str(x).strip() for x in (saved.get("health") or []) if str(x).strip()}
        if "health" in saved and all_health and sel_health != all_health:
            n += 1
        sel_folders = {
            os.path.normcase(os.path.normpath(p))
            for p in (saved.get("folders") or [])
            if p
        }
        if "folders" in saved and all_folders and sel_folders != all_folders:
            n += 1
        has_tag_constraint = "tags" in saved and saved.get("tags") is not None
        tags_full = True
        if has_tag_constraint:
            from steempeg.core.library_tags import UNTAGGED_FILTER_KEY

            store = getattr(self, "tag_store", None)
            all_tag_keys = (
                {t.id for t in store.list_tags()} | {UNTAGGED_FILTER_KEY}
                if store is not None
                else set()
            )
            sel_tags = set(saved.get("tags") or [])
            if all_tag_keys and sel_tags != all_tag_keys:
                n += 1
                tags_full = False

        min_date = saved.get("min_date")
        max_date = saved.get("max_date")
        if min_dt is not None and max_dt is not None:
            lib_min_d = min_dt.date()
            lib_max_d = max_dt.date()
            if (
                min_date is not None
                and hasattr(min_date, "isValid")
                and min_date.isValid()
                and min_date > lib_min_d
            ):
                n += 1
            elif (
                max_date is not None
                and hasattr(max_date, "isValid")
                and max_date.isValid()
                and max_date < lib_max_d
            ):
                n += 1

        min_time = saved.get("min_time")
        max_time = saved.get("max_time")
        min_t = FilterMenu._qtime_to_sec(min_time) if min_time is not None else 0
        max_t = (
            FilterMenu._qtime_to_sec(max_time) if max_time is not None else 24 * 3600 - 1
        )
        if min_t > 0 or max_t < 24 * 3600 - 1:
            n += 1

        min_dur_t = saved.get("min_dur")
        max_dur_t = saved.get("max_dur")
        min_dur = FilterMenu._qtime_to_sec(min_dur_t) if min_dur_t is not None else 0
        max_dur = FilterMenu._qtime_to_sec(max_dur_t) if max_dur_t is not None else 0
        if not (max_dur <= 0 and min_dur <= 0) and min_sec is not None and max_sec is not None:
            if min_dur > int(min_sec) or (max_dur > 0 and max_dur < int(max_sec)):
                n += 1

        # All chips fully selected and every row still matches bounds → ghost badge
        # (leftover date/duration snap after match-none). Treat as inactive.
        chips_full = (
            ("games" not in saved or not all_games or sel_games == all_games)
            and ("types" not in saved or not all_types or sel_types == all_types)
            and ("health" not in saved or not all_health or sel_health == all_health)
            and ("folders" not in saved or not all_folders or sel_folders == all_folders)
            and tags_full
        )
        if chips_full and n > 0 and table.rowCount() > 0:
            any_excluded = False
            for row in range(table.rowCount()):
                if not self._library_filter_row_matches(row, saved):
                    any_excluded = True
                    break
            if not any_excluded:
                return 0
        return n

    def _count_active_rendered_filter_categories(self) -> int:
        n = 0
        if getattr(self, "_rendered_filter_games", None) is not None:
            n += 1
        if getattr(self, "_rendered_filter_types", None) is not None:
            n += 1
        if getattr(self, "_rendered_filter_tags", None) is not None:
            n += 1
        return n

    def _count_active_screenshots_filter_categories(self) -> int:
        n = 0
        if getattr(self, "_screenshots_filter_games", None) is not None:
            n += 1
        if getattr(self, "_screenshots_filter_folders", None) is not None:
            n += 1
        if getattr(self, "_screenshots_filter_tags", None) is not None:
            n += 1
        return n

    def sync_filter_pill_badge(self) -> None:
        """Corner count on the funnel = active filter categories for the open tab."""
        pill = getattr(self, "btn_filter_pill", None)
        if pill is not None and hasattr(pill, "set_active_count"):
            mode = getattr(self, "_library_panel_mode", "clips")
            if mode == "rendered":
                count = self._count_active_rendered_filter_categories()
            elif mode == "screenshots":
                count = self._count_active_screenshots_filter_categories()
            else:
                count = self._count_active_clips_filter_categories()
            try:
                pill.set_active_count(count)
            except RuntimeError:
                pass
        self.sync_tags_pill_badge()
        self.sync_search_pill_state()

    def _ensure_library_search_queries(self) -> dict[str, str]:
        queries = getattr(self, "_library_search_queries", None)
        if not isinstance(queries, dict):
            queries = {"clips": "", "rendered": "", "screenshots": ""}
            self._library_search_queries = queries
        return queries

    def _search_query_for_scope(self, scope: str | None = None) -> str:
        key = scope if scope in ("clips", "rendered", "screenshots") else self._current_tag_scope()
        return str(self._ensure_library_search_queries().get(key) or "").strip()

    def item_note_text(self, scope: str, path: str) -> str:
        """Return stored note text for one item in ``scope``."""
        store = getattr(self, "tag_store", None)
        if store is None or not path:
            return ""
        try:
            return store.note_for_item(scope, path)
        except Exception:
            return ""

    def _clip_row_matches_search(self, row: int, query: str | None = None) -> bool:
        q = self._search_query_for_scope("clips") if query is None else str(query or "").strip()
        if not q:
            return True
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return True
        item_game = table.item(row, 0)
        if item_game is None:
            return False
        title = item_game.text().strip()
        clip_path = str(item_game.data(Qt.ItemDataRole.UserRole) or "")
        basename = os.path.basename(clip_path) if clip_path else ""
        store = getattr(self, "tag_store", None)
        if store is not None:
            return store.item_matches_search(
                "clips",
                clip_path,
                q,
                title=title,
                extra_texts=[basename] if basename else (),
            )
        low_q = q.casefold()
        return low_q in title.casefold() or low_q in basename.casefold()

    def sync_search_pill_state(self) -> None:
        """Highlight the Search pill whenever the open library tab has a query."""
        pill = getattr(self, "btn_search_pill", None)
        if pill is None or not hasattr(pill, "set_search_active"):
            return
        q = self._search_query_for_scope(self._current_tag_scope())
        try:
            pill.set_search_active(bool(q), q)
        except RuntimeError:
            pass

    def _scope_match_counts(self, scope: str) -> tuple[int, int]:
        if scope == "rendered":
            table = getattr(self, "table_rendered", None)
            if table is None:
                return (0, 0)
            total = table.rowCount()
            visible = sum(1 for r in range(total) if not table.isRowHidden(r))
            return (visible, total)
        if scope == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            if grid is None:
                return (0, 0)
            total = grid.count()
            visible = sum(
                1 for i in range(total) if grid.item(i) is not None and not grid.item(i).isHidden()
            )
            return (visible, total)
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return (0, 0)
        total = table.rowCount()
        visible = sum(1 for r in range(total) if not table.isRowHidden(r))
        return (visible, total)

    def _position_search_menu(self) -> None:
        menu = getattr(self, "search_menu", None)
        anchor = (
            getattr(self, "btn_search_pill", None)
            or getattr(self, "btn_tags_pill", None)
            or getattr(self, "btn_filter_pill", None)
        )
        if menu is None or anchor is None:
            return
        bottom_left = anchor.mapToGlobal(QPoint(0, anchor.height()))
        x_shift = menu.width() - anchor.width()
        menu_y = bottom_left.y() + 5
        menu_x = bottom_left.x() - x_shift + 10
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.screenAt(bottom_left) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            menu_x = max(avail.left() + 4, min(menu_x, avail.right() - menu.width() - 4))
            if menu_y + menu.height() > avail.bottom() - 4:
                menu_y = max(avail.top() + 4, bottom_left.y() - anchor.height() - menu.height() - 5)
        menu.move(menu_x, menu_y)

    def _on_search_query_changed(self, text: str) -> None:
        scope = self._current_tag_scope()
        queries = self._ensure_library_search_queries()
        new_q = str(text or "")
        if queries.get(scope, "") == new_q:
            matched, total = self._scope_match_counts(scope)
            menu = getattr(self, "search_menu", None)
            if menu is not None:
                menu.update_match_count(scope, matched, total)
            self.sync_search_pill_state()
            return
        queries[scope] = new_q
        if scope == "rendered":
            if hasattr(self, "_apply_rendered_filters"):
                self._apply_rendered_filters()
        elif scope == "screenshots":
            if hasattr(self, "_apply_screenshots_filters"):
                self._apply_screenshots_filters()
        else:
            if hasattr(self, "run_filter_with_card_fade"):
                self.run_filter_with_card_fade(
                    lambda: self.reapply_saved_library_filters(scroll_top=True)
                )
            elif hasattr(self, "reapply_saved_library_filters"):
                self.reapply_saved_library_filters(scroll_top=True)
        matched, total = self._scope_match_counts(scope)
        menu = getattr(self, "search_menu", None)
        if menu is not None:
            menu.update_match_count(scope, matched, total)
        self.sync_search_pill_state()

    def _on_library_search_shortcut(self) -> None:
        if getattr(self, "is_fullscreen", False):
            return
        btn = getattr(self, "btn_search_pill", None)
        if btn is None or not btn.isVisible():
            return
        self.show_search_menu()

    def show_search_menu(self) -> None:
        from steempeg.ui.library.search_menu import LibrarySearchPopup

        if (
            not hasattr(self, "btn_search_pill")
            and not hasattr(self, "btn_tags_pill")
            and not hasattr(self, "btn_filter_pill")
        ):
            return
        menu = getattr(self, "search_menu", None)
        if menu is None:
            menu = LibrarySearchPopup(self.ui)
            menu.query_changed.connect(self._on_search_query_changed)
            self.search_menu = menu
        dense = (
            self._filter_menu_density()
            if hasattr(self, "_filter_menu_density")
            else getattr(self, "_ui_density", None)
        )
        if dense is not None:
            menu.apply_density(dense)
        scope = self._current_tag_scope()
        query = self._ensure_library_search_queries().get(scope, "")
        matched, total = self._scope_match_counts(scope)
        menu.set_scope_state(scope, query, matched, total)
        self._position_search_menu()
        pill = getattr(self, "btn_search_pill", None)
        if pill is not None and hasattr(pill, "track_filter_popup"):
            pill.track_filter_popup(menu)
        menu.show()
        menu.input_search.setFocus()
        menu.input_search.selectAll()
        QTimer.singleShot(0, self._position_search_menu)

    def _refresh_cards_notes_for_scope(self, scope: str, paths=None) -> None:
        from steempeg.core.library_tags import normalize_tag_item_key

        filter_keys = (
            {normalize_tag_item_key(scope, p) for p in paths if p}
            if paths is not None
            else None
        )
        if scope == "rendered":
            grid = getattr(self, "grid_rendered", None)
            if grid is None:
                return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                fpath = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
                if not fpath:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, fpath) not in filter_keys:
                    continue
                card.set_note(self.item_note_text("rendered", fpath))
        elif scope == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            if grid is None:
                return
            from steempeg.ui.library.screenshot_photo import ScreenshotPhoto

            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                photo = grid.itemWidget(item)
                if not isinstance(photo, ScreenshotPhoto):
                    continue
                fpath = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if not fpath:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, fpath) not in filter_keys:
                    continue
                photo.set_note(self.item_note_text("screenshots", fpath))
        else:
            grid = getattr(self, "grid_clips", None)
            if grid is None:
                return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                clip_path = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
                if not clip_path:
                    table = getattr(getattr(self, "ui", None), "table_clips", None)
                    row = item.data(Qt.ItemDataRole.UserRole)
                    if table is not None and isinstance(row, int):
                        cell = table.item(row, 0)
                        if cell is not None:
                            clip_path = str(cell.data(Qt.ItemDataRole.UserRole) or "")
                if not clip_path:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, clip_path) not in filter_keys:
                    continue
                card.set_note(self.item_note_text("clips", clip_path))

    def _populate_note_menu_action(self, menu, scope: str, item_paths: list[str]) -> None:
        store = getattr(self, "tag_store", None)
        if store is None or not item_paths:
            return
        paths = list(item_paths)
        has_existing = len(paths) == 1 and store.has_note(scope, paths[0])
        label = "📝 Edit Note…" if has_existing else "📝 Add Note…"
        action = menu.addAction(label)
        action.triggered.connect(
            lambda _c=False, sc=scope, ps=paths: QTimer.singleShot(
                0, lambda: self.show_note_editor(sc, ps)
            )
        )

    def show_note_editor(self, scope: str, item_paths: list[str]) -> None:
        from PySide6.QtGui import QCursor, QGuiApplication
        from steempeg.ui.library.note_menu import NoteEditorPopup

        store = getattr(self, "tag_store", None)
        if store is None or not item_paths:
            return
        paths = [str(p) for p in item_paths if p]
        if not paths:
            return
        notes = [store.note_for_item(scope, p) for p in paths]
        initial = notes[0] if len(set(notes)) == 1 else ""
        title = os.path.basename(paths[0].rstrip("\\/")) if len(paths) == 1 else ""

        menu = getattr(self, "note_menu", None)
        if menu is None:
            parent = getattr(self, "ui", None)
            menu = NoteEditorPopup(parent)
            self.note_menu = menu
        try:
            menu.note_saved.disconnect()
        except (TypeError, RuntimeError):
            pass

        def _commit_note(text: str, sc: str = scope, ps: list[str] = paths) -> None:
            store.set_note_on_items(sc, ps, text)
            self._refresh_cards_notes_for_scope(sc, ps)
            if self._search_query_for_scope(sc):
                if sc == "rendered" and hasattr(self, "_apply_rendered_filters"):
                    self._apply_rendered_filters()
                elif sc == "screenshots" and hasattr(self, "_apply_screenshots_filters"):
                    self._apply_screenshots_filters()
                elif hasattr(self, "reapply_saved_library_filters"):
                    self.reapply_saved_library_filters(scroll_top=False)

        menu.note_saved.connect(_commit_note)
        dense = (
            self._filter_menu_density()
            if hasattr(self, "_filter_menu_density")
            else getattr(self, "_ui_density", None)
        )
        if dense is not None:
            menu.apply_density(dense)
        menu.open_for(title, initial, item_count=len(paths))

        cursor_pos = QCursor.pos()
        x = cursor_pos.x() - menu.width() // 2
        y = cursor_pos.y() + 8
        screen = QGuiApplication.screenAt(cursor_pos) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 6, min(x, avail.right() - menu.width() - 6))
            y = max(avail.top() + 6, min(y, avail.bottom() - menu.height() - 6))
        menu.move(x, y)
        menu.show()
        menu.editor.setFocus()

    def item_tag_badges(self, scope: str, path: str) -> list[tuple[str, str]]:
        """Return ``[(name, hex_color), ...]`` badges for a library item."""
        store = getattr(self, "tag_store", None)
        if store is None or not path:
            return []
        try:
            return store.tag_badges_for_item(scope, path)
        except Exception:
            return []

    def _current_tag_scope(self) -> str:
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode in ("rendered", "screenshots"):
            return mode
        return "clips"

    def _active_tag_filter_for_scope(self, scope: str) -> set[str] | None:
        if scope == "rendered":
            val = getattr(self, "_rendered_filter_tags", None)
            return set(val) if val is not None else None
        if scope == "screenshots":
            val = getattr(self, "_screenshots_filter_tags", None)
            return set(val) if val is not None else None
        saved = getattr(self, "saved_filter_state", None)
        if isinstance(saved, dict) and saved.get("active") and "tags" in saved:
            raw = saved.get("tags")
            return set(raw) if raw is not None else None
        return None

    def _item_paths_for_scope(self, scope: str) -> list[str]:
        paths: list[str] = []
        if scope == "rendered":
            table = getattr(self, "table_rendered", None)
            if table is not None:
                for row in range(table.rowCount()):
                    item = table.item(row, 0)
                    if item is not None:
                        p = str(item.data(Qt.ItemDataRole.UserRole) or "")
                        if p:
                            paths.append(p)
        elif scope == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            if grid is not None:
                for i in range(grid.count()):
                    item = grid.item(i)
                    if item is not None:
                        p = str(item.data(Qt.ItemDataRole.UserRole) or "")
                        if p:
                            paths.append(p)
        else:
            table = getattr(getattr(self, "ui", None), "table_clips", None)
            if table is not None:
                for row in range(table.rowCount()):
                    item = table.item(row, 0)
                    if item is not None:
                        p = str(item.data(Qt.ItemDataRole.UserRole) or "")
                        if p:
                            paths.append(p)
        return paths

    def sync_tags_pill_badge(self) -> None:
        """Corner badge on Tags pill = number of actively filtered tags on open tab."""
        pill = getattr(self, "btn_tags_pill", None)
        if pill is None or not hasattr(pill, "set_active_count"):
            return
        scope = self._current_tag_scope()
        active = self._active_tag_filter_for_scope(scope)
        count = 0
        if active is not None:
            store = getattr(self, "tag_store", None)
            if store is not None:
                from steempeg.core.library_tags import UNTAGGED_FILTER_KEY

                all_keys = {t.id for t in store.list_tags()} | {UNTAGGED_FILTER_KEY}
                if active != all_keys:
                    count = len(active)
            else:
                count = len(active)
        try:
            pill.set_active_count(count)
        except RuntimeError:
            pass

    def _set_tag_filter_for_scope(self, scope: str, tag_ids: set[str] | None) -> None:
        if scope == "rendered":
            self._rendered_filter_tags = set(tag_ids) if tag_ids is not None else None
            if hasattr(self, "_apply_rendered_filters"):
                self._apply_rendered_filters()
        elif scope == "screenshots":
            self._screenshots_filter_tags = set(tag_ids) if tag_ids is not None else None
            if hasattr(self, "_apply_screenshots_filters"):
                self._apply_screenshots_filters()
        else:
            saved = getattr(self, "saved_filter_state", None)
            if tag_ids is None:
                if isinstance(saved, dict):
                    updated = dict(saved)
                    updated.pop("tags", None)
                    other_keys = ("games", "types", "health", "folders")
                    has_other = any(k in updated for k in other_keys)
                    self.saved_filter_state = updated if has_other else None
            else:
                updated = dict(saved) if isinstance(saved, dict) else {}
                updated["active"] = True
                updated.pop("match_none", None)
                updated["tags"] = sorted(tag_ids)
                self.saved_filter_state = updated
            if hasattr(self, "run_filter_with_card_fade"):
                self.run_filter_with_card_fade(
                    lambda: self.reapply_saved_library_filters(scroll_top=False)
                )
            elif hasattr(self, "reapply_saved_library_filters"):
                self.reapply_saved_library_filters(scroll_top=False)
        if hasattr(self, "_persist_library_filter_memory"):
            self._persist_library_filter_memory()
        self.sync_filter_pill_badge()
        self._refresh_tags_menu_if_visible()

    def _toggle_quick_tag_filter(self, tag_id: str) -> None:
        from PySide6.QtWidgets import QApplication as _QApp

        scope = self._current_tag_scope()
        current = self._active_tag_filter_for_scope(scope)
        ctrl = bool(_QApp.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        if ctrl:
            new_set = set(current) if current is not None else set()
            if tag_id in new_set:
                new_set.discard(tag_id)
                target = new_set if new_set else None
            else:
                new_set.add(tag_id)
                target = new_set
        else:
            if current == {tag_id}:
                target = None
            else:
                target = {tag_id}
        self._set_tag_filter_for_scope(scope, target)

    def _clear_quick_tag_filter(self) -> None:
        self._set_tag_filter_for_scope(self._current_tag_scope(), None)

    def _refresh_cards_tags_for_scope(self, scope: str, paths=None) -> None:
        from steempeg.core.library_tags import normalize_tag_item_key

        filter_keys = (
            {normalize_tag_item_key(scope, p) for p in paths if p}
            if paths is not None
            else None
        )
        if scope == "rendered":
            grid = getattr(self, "grid_rendered", None)
            if grid is None:
                return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                fpath = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
                if not fpath:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, fpath) not in filter_keys:
                    continue
                card.set_tags(self.item_tag_badges("rendered", fpath))
        elif scope == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            if grid is None:
                return
            from steempeg.ui.library.screenshot_photo import ScreenshotPhoto

            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                photo = grid.itemWidget(item)
                if not isinstance(photo, ScreenshotPhoto):
                    continue
                fpath = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if not fpath:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, fpath) not in filter_keys:
                    continue
                photo.set_tags(self.item_tag_badges("screenshots", fpath))
        else:
            grid = getattr(self, "grid_clips", None)
            if grid is None:
                return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                clip_path = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
                if not clip_path:
                    table = getattr(getattr(self, "ui", None), "table_clips", None)
                    row = item.data(Qt.ItemDataRole.UserRole)
                    if table is not None and isinstance(row, int):
                        cell = table.item(row, 0)
                        if cell is not None:
                            clip_path = str(cell.data(Qt.ItemDataRole.UserRole) or "")
                if not clip_path:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, clip_path) not in filter_keys:
                    continue
                card.set_tags(self.item_tag_badges("clips", clip_path))

    def _prune_deleted_tag_filters(self) -> None:
        from steempeg.core.library_tags import UNTAGGED_FILTER_KEY

        store = getattr(self, "tag_store", None)
        if store is None:
            return
        valid_ids = {t.id for t in store.list_tags()} | {UNTAGGED_FILTER_KEY}
        for scope in ("rendered", "screenshots"):
            cur = self._active_tag_filter_for_scope(scope)
            if cur is not None:
                pruned = cur & valid_ids
                new_val = pruned if pruned else None
                if scope == "rendered" and new_val != cur:
                    self._rendered_filter_tags = new_val
                    if hasattr(self, "_apply_rendered_filters"):
                        self._apply_rendered_filters()
                elif scope == "screenshots" and new_val != cur:
                    self._screenshots_filter_tags = new_val
                    if hasattr(self, "_apply_screenshots_filters"):
                        self._apply_screenshots_filters()
        saved = getattr(self, "saved_filter_state", None)
        if isinstance(saved, dict) and "tags" in saved and saved.get("tags") is not None:
            cur = set(saved.get("tags") or [])
            pruned = cur & valid_ids
            if pruned != cur:
                self._set_tag_filter_for_scope("clips", pruned if pruned else None)

    def _on_library_tags_changed(self) -> None:
        self._prune_deleted_tag_filters()
        for scope in ("clips", "rendered", "screenshots"):
            self._refresh_cards_tags_for_scope(scope)
        self.sync_filter_pill_badge()
        self._refresh_tags_menu_if_visible()
        if getattr(self, "ui", None) is not None and hasattr(self, "_schedule_filter_menu_prepare"):
            self._schedule_filter_menu_prepare()

    def toggle_tag_on_library_items(self, scope: str, paths: list[str], tag_id: str) -> None:
        store = getattr(self, "tag_store", None)
        if store is None or not paths:
            return
        store.toggle_tag_on_items(scope, paths, tag_id)
        self._refresh_cards_tags_for_scope(scope, paths)
        if self._active_tag_filter_for_scope(scope) is not None:
            if scope == "rendered" and hasattr(self, "_apply_rendered_filters"):
                self._apply_rendered_filters()
            elif scope == "screenshots" and hasattr(self, "_apply_screenshots_filters"):
                self._apply_screenshots_filters()
            elif hasattr(self, "reapply_saved_library_filters"):
                self.reapply_saved_library_filters(scroll_top=False)
        self.sync_filter_pill_badge()
        self._refresh_tags_menu_if_visible()
        if (
            scope == "clips"
            and getattr(self, "ui", None) is not None
            and hasattr(self, "_schedule_filter_menu_prepare")
        ):
            self._schedule_filter_menu_prepare()

    def _populate_tags_submenu(self, menu, scope: str, item_paths: list[str]) -> None:
        from steempeg.ui.widgets.tags_pill_button import build_tag_dot_icon

        store = getattr(self, "tag_store", None)
        if store is None or not item_paths:
            return
        tags_menu = menu.addMenu("🏷️ Tags")
        tags_menu.setStyleSheet(menu.styleSheet())
        tags = store.list_tags()
        paths = list(item_paths)
        for tag in tags:
            state = store.selection_tag_state(scope, paths, tag.id)
            prefix = "✓ " if state == "all" else ("◐ " if state == "some" else "")
            action = tags_menu.addAction(
                build_tag_dot_icon(tag.color, 12),
                f"{prefix}{tag.name}".replace("&", "&&"),
            )
            action.triggered.connect(
                lambda _c=False, sc=scope, ps=paths, tid=tag.id: self.toggle_tag_on_library_items(
                    sc, ps, tid
                )
            )
        if tags:
            tags_menu.addSeparator()
        new_action = tags_menu.addAction("＋ New tag…")
        new_action.triggered.connect(
            lambda _c=False, sc=scope, ps=paths: QTimer.singleShot(
                0, lambda: self.show_tags_menu(pending_assign=(sc, ps))
            )
        )

    def _refresh_tags_menu_if_visible(self) -> None:
        menu = getattr(self, "tags_menu", None)
        if menu is None or not menu.isVisible():
            return
        scope = self._current_tag_scope()
        store = getattr(self, "tag_store", None)
        counts = (
            store.counts_for_scope(scope, self._item_paths_for_scope(scope))
            if store is not None
            else {}
        )
        menu.refresh(
            self,
            scope=scope,
            active_tag_ids=self._active_tag_filter_for_scope(scope),
            item_counts=counts,
        )
        self._position_tags_menu()

    def _position_tags_menu(self) -> None:
        menu = getattr(self, "tags_menu", None)
        anchor = getattr(self, "btn_tags_pill", None) or getattr(self, "btn_filter_pill", None)
        if menu is None or anchor is None:
            return
        bottom_left = anchor.mapToGlobal(QPoint(0, anchor.height()))
        x_shift = menu.width() - anchor.width()
        menu_y = bottom_left.y() + 5
        menu.move(bottom_left.x() - x_shift + 10, menu_y)
        floor_y = (
            self._filter_popup_floor_y(menu_y)
            if hasattr(self, "_filter_popup_floor_y")
            else menu_y + 420
        )
        menu.set_content_max_height(max(180, floor_y - menu_y - 8))

    def show_tags_menu(self, *, pending_assign: tuple[str, list[str]] | None = None) -> None:
        from steempeg.ui.library.tags_menu import TagsMenu

        if not hasattr(self, "btn_tags_pill") and not hasattr(self, "btn_filter_pill"):
            return
        menu = getattr(self, "tags_menu", None)
        if menu is None:
            menu = TagsMenu(self.ui)
            menu.tags_changed.connect(self._on_library_tags_changed)
            menu.tag_filter_toggled.connect(self._toggle_quick_tag_filter)
            menu.tag_filter_cleared.connect(self._clear_quick_tag_filter)
            self.tags_menu = menu
        scope = (
            pending_assign[0]
            if pending_assign and pending_assign[0] in ("clips", "rendered", "screenshots")
            else self._current_tag_scope()
        )
        store = getattr(self, "tag_store", None)
        counts = (
            store.counts_for_scope(scope, self._item_paths_for_scope(scope))
            if store is not None
            else {}
        )
        dense = (
            self._filter_menu_density()
            if hasattr(self, "_filter_menu_density")
            else getattr(self, "_ui_density", None)
        )
        if dense is not None:
            menu.apply_density(dense)
        menu.refresh(
            self,
            scope=scope,
            active_tag_ids=self._active_tag_filter_for_scope(scope),
            item_counts=counts,
            pending_assign=pending_assign,
        )
        self._position_tags_menu()
        pill = getattr(self, "btn_tags_pill", None)
        if pill is not None and hasattr(pill, "track_filter_popup"):
            pill.track_filter_popup(menu)
        menu.show()
        menu.input_new_tag.setFocus()
        QTimer.singleShot(0, self._position_tags_menu)

    def sync_library_filter_view(self) -> None:
        """Align grid visibility with remembered filters before showing the library."""
        self.reapply_saved_library_filters()

    def _reset_clips_filter_memory(self) -> None:
        """Drop remembered Clips filters (same wipe Refresh uses)."""
        self.saved_filter_state = None
        if hasattr(self, "_persist_library_filter_memory"):
            self._persist_library_filter_memory()
        if hasattr(self, "sync_filter_pill_badge"):
            self.sync_filter_pill_badge()
        menu = getattr(self, "filter_menu", None)
        if menu is not None:
            try:
                menu.deleteLater()
            except Exception:
                pass
            self.filter_menu = None

    def _heal_stale_saved_library_filters(self) -> bool:
        """Rewrite saved filters that cannot match the current library.

        After Clear list → add first folder, remembered Folders still point at the
        old roots — ``sync_library_filter_view`` then hides every new clip until
        the user hits Refresh (which wipes filters). Same when roots move.
        """
        saved = getattr(self, "saved_filter_state", None)
        if not isinstance(saved, dict) or not saved.get("active"):
            return False
        if saved.get("match_none"):
            return False

        changed = False
        saved = dict(saved)
        roots = [
            os.path.normpath(p)
            for p in (getattr(self, "clips_folders", None) or [])
            if p
        ]
        root_keys = {os.path.normcase(r) for r in roots}

        if "folders" in saved and roots:
            folders = [p for p in (saved.get("folders") or []) if p]
            # Drop roots that are no longer in the library list (remove folder).
            pruned = [
                p
                for p in folders
                if os.path.normcase(os.path.normpath(p)) in root_keys
            ]
            if pruned != folders:
                changed = True
                if pruned:
                    saved["folders"] = pruned
                else:
                    # Only pointed at removed roots — drop the Folders constraint.
                    del saved["folders"]
            elif folders and not (
                {os.path.normcase(os.path.normpath(p)) for p in folders} & root_keys
            ):
                # Non-empty stale list with zero overlap → accept all current roots.
                saved["folders"] = list(roots)
                changed = True

        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is not None and "games" in saved:
            selected = {str(g).strip() for g in (saved.get("games") or []) if g}
            if selected and table.rowCount() > 0:
                present: set[str] = set()
                for row in range(table.rowCount()):
                    item = table.item(row, 0)
                    if item is not None:
                        name = item.text().strip()
                        if name:
                            present.add(name)
                if present and not (selected & present):
                    saved["games"] = sorted(present)
                    changed = True

        if not changed:
            return False
        self.saved_filter_state = saved
        if hasattr(self, "_persist_library_filter_memory"):
            self._persist_library_filter_memory()
        return True

    def _filter_popup_floor_y(self, menu_y: int) -> int:
        """Bottom Y the filter popup may grow down to (global coords).

        Desktop keeps Refresh in the footer mega-pill → that Y is the floor.
        Portable mounts Refresh into the *top* toolbar next to the filter pill,
        so using Refresh there would leave ~0px for Games and force the cramped
        mobile-looking popup. Fall back to the Clips Manager panel / window bottom.
        """
        candidates: list[int] = []

        refresh = getattr(self, "btn_refresh", None)
        if refresh is not None:
            try:
                ry = refresh.mapToGlobal(QPoint(0, 0)).y()
                # Only treat Refresh as the floor when it sits clearly below the popup.
                if ry > menu_y + 80:
                    candidates.append(ry)
            except RuntimeError:
                pass

        footer = getattr(self, "_footer_mega_pill", None)
        if footer is not None:
            try:
                if footer.isVisible():
                    fy = footer.mapToGlobal(QPoint(0, 0)).y()
                    if fy > menu_y + 40:
                        candidates.append(fy)
            except RuntimeError:
                pass

        panel = getattr(getattr(self, "ui", None), "left_panel", None)
        if panel is not None:
            try:
                br = panel.mapToGlobal(QPoint(0, panel.height()))
                if br.y() > menu_y + 40:
                    candidates.append(br.y())
            except RuntimeError:
                pass

        if candidates:
            return min(candidates)

        # Last resort: window that hosts the filter pill (sheet or main shell).
        host = self.btn_filter_pill.window() if hasattr(self, "btn_filter_pill") else None
        if host is not None:
            try:
                return host.mapToGlobal(QPoint(0, host.height())).y()
            except RuntimeError:
                pass
        return menu_y + 480

    def _filter_menu_density(self):
        """Density from Clips Manager footprint (sheet / left pane), not shell alone."""
        from steempeg.ui.ui_density import COMFORT, density_for_width

        dense = getattr(self, "_ui_density", None)
        panel = getattr(getattr(self, "ui", None), "left_panel", None)
        host = None
        if hasattr(self, "btn_filter_pill") and self.btn_filter_pill is not None:
            try:
                host = self.btn_filter_pill.window()
            except RuntimeError:
                host = None
        width = 0
        for w in (host, panel):
            if w is None:
                continue
            try:
                width = max(width, int(w.width() or 0))
            except RuntimeError:
                pass
        if width <= 0:
            return dense if dense is not None else COMFORT
        local = density_for_width(
            width, widget=host or panel or getattr(self, "ui", None)
        )
        if dense is None:
            return local
        # Roomier of the two — large Choose-a-Clip sheet → desktop filter chrome.
        if getattr(local, "scale", 0.0) >= getattr(dense, "scale", 0.0):
            return local
        return dense

    def _position_filter_menu(self, *, relayout: bool = True):
        """Place + size the filter popup relative to the live widget geometry.

        ``relayout=True`` picks stack vs 3-col. The post-show timer uses
        ``relayout=False`` so only position/ceiling refresh — no mode flash.
        """
        menu = getattr(self, 'filter_menu', None)
        if not menu or not hasattr(self, 'btn_filter_pill'):
            return
        button_bottom_left = self.btn_filter_pill.mapToGlobal(QPoint(0, self.btn_filter_pill.height()))
        menu_y = button_bottom_left.y() + 5

        floor_y = self._filter_popup_floor_y(menu_y)
        avail = max(160, floor_y - menu_y - 8)
        if relayout:
            menu.set_content_max_height(avail, relayout=True)
        # A post-show pass only moves the popup. Repacking visible sections here
        # made Type and everything below it jump after Games was already painted.

        # Width may change with mode — compute X after sizing.
        x_shift = menu.width() - self.btn_filter_pill.width()
        menu_x = button_bottom_left.x() - x_shift + 10
        host = None
        try:
            host = self.btn_filter_pill.window()
        except RuntimeError:
            host = None

        three_col = bool(getattr(menu, "_three_col", False))
        # 3-col may be wider than Choose-a-Clip — clamp to the main program shell.
        clamp = host
        if three_col:
            shell = getattr(self, "ui", None)
            try:
                if shell is not None and int(shell.width() or 0) > int(
                    (host.width() if host is not None else 0) or 0
                ):
                    clamp = shell
            except RuntimeError:
                pass

        if clamp is not None:
            try:
                pad = 12 if three_col else 8
                min_x = clamp.mapToGlobal(QPoint(pad, 0)).x()
                max_x = clamp.mapToGlobal(
                    QPoint(max(pad, clamp.width() - menu.width() - pad), 0)
                ).x()
                if three_col:
                    # Keep the right edge near the filter pill.
                    pill_right = self.btn_filter_pill.mapToGlobal(
                        QPoint(self.btn_filter_pill.width(), 0)
                    ).x()
                    menu_x = pill_right - menu.width() + 12
                menu_x = max(min_x, min(menu_x, max_x))
            except RuntimeError:
                pass

        menu.move(menu_x, menu_y)

    def _filter_menu_data_key(self):
        """Read cheap row metadata; never parse dates or rebuild widgets here."""
        from steempeg.ui.ui_theme import get_ui_theme

        table = self.ui.table_clips
        store = getattr(self, "tag_store", None)
        rows = []
        for row in range(table.rowCount()):
            cells = [table.item(row, col) for col in range(4)]
            game = cells[0]
            clip_path = game.data(Qt.UserRole) if game is not None else None
            clip_tags = (
                tuple(store.tag_ids_for_item("clips", clip_path))
                if store is not None and clip_path
                else ()
            )
            rows.append((
                tuple(cell.text() if cell is not None else "" for cell in cells),
                (clip_path, game.data(Qt.UserRole + 2),
                 game.data(Qt.UserRole + 4), game.icon().cacheKey(),
                 clip_tags) if game is not None else None,
            ))
        tags_sig = (
            tuple((t.id, t.name, t.color) for t in store.list_tags())
            if store is not None
            else ()
        )
        return (rows, tuple(getattr(self, "clips_folders", None) or []),
                repr(getattr(self, "saved_filter_state", None)),
                tags_sig,
                get_ui_theme(), tok.FONT_FAMILY_CSS, self._filter_menu_density())

    def _schedule_filter_menu_prepare(self, *_args):
        """Warm the hidden Qt popup after scanning or closing, on the GUI loop."""
        if getattr(self, "_is_closing", False) or getattr(self, "_clips_scan_active", False):
            return
        table = getattr(self.ui, "table_clips", None)
        try:
            model = table.model() if table is not None else None
        except RuntimeError:
            return  # Model teardown may emit rowsRemoved after its table is gone.
        if model is not None and getattr(self, "_filter_prepare_model", None) is not model:
            previous = getattr(self, "_filter_prepare_model", None)
            for name in ("dataChanged", "rowsInserted", "rowsRemoved", "modelReset", "layoutChanged"):
                if previous is not None:
                    try:
                        getattr(previous, name).disconnect(self._schedule_filter_menu_prepare)
                    except (RuntimeError, TypeError):
                        pass
                getattr(model, name).connect(self._schedule_filter_menu_prepare)
            self._filter_prepare_model = model
        timer = getattr(self, "_filter_prepare_timer", None)
        if timer is None:
            timer = QTimer(self.ui)
            timer.setSingleShot(True)
            timer.timeout.connect(self._warm_filter_menu)
            self._filter_prepare_timer = timer
        timer.start(250)

    def _warm_filter_menu(self):
        if getattr(self, "_is_closing", False) or getattr(self, "_clips_scan_active", False):
            return
        if not self.ui.isVisible():
            return
        menu = getattr(self, "filter_menu", None)
        if menu is not None and menu.isVisible():
            return
        if hasattr(self.ui, "table_clips"):
            self._prepare_filter_menu()

    def _prepare_filter_menu(self):
        """Keep a prepared popup until library data, theme or saved filters change."""
        key = self._filter_menu_data_key()
        menu = getattr(self, "filter_menu", None)
        if (menu is not None and getattr(menu, "_prepared_data_key", None) == key
                and menu.draft_signature() == getattr(menu, "_prepared_draft", None)):
            return menu
        if menu is not None:
            menu.deleteLater()
        menu = FilterMenu(self.ui)
        self.filter_menu = menu
        menu.gather_statistics(self)
        dense = self._filter_menu_density()
        if dense is not None:
            menu.apply_density(dense)
        menu._prepared_data_key = key
        menu._prepared_draft = menu.draft_signature()
        menu.closed.connect(self._schedule_filter_menu_prepare)
        return menu

    def show_clips_filter_menu(self):
        """Toggle a prepared popup without rebuilding the library on each click."""
        if not hasattr(self, 'btn_filter_pill'): return
        if getattr(self, "_clips_scan_active", False):
            return
        menu = getattr(self, "filter_menu", None)
        if menu is not None and menu.isVisible():
            menu.hide()
            return
        if (menu is None or getattr(menu, "_prepared_data_key", None) != self._filter_menu_data_key()):
            self.sync_library_filter_view()
        menu = self._prepare_filter_menu()

        # Size + place while hidden, then show once — avoids stack↔3-col flash.
        self._position_filter_menu(relayout=True)
        self.btn_filter_pill.track_filter_popup(menu)
        menu.show()
        menu.raise_()
        menu.activateWindow()
        menu.setFocus(Qt.FocusReason.PopupFocusReason)

        # Geometry settle: move/ceiling only, then ensure first-show Win32 focus/hover.
        def _settle_popup():
            try:
                self._position_filter_menu(relayout=False)
                if menu.isVisible():
                    menu.raise_()
                    menu.activateWindow()
                    menu.setFocus(Qt.FocusReason.PopupFocusReason)
            except RuntimeError:
                pass

        QTimer.singleShot(0, _settle_popup)
