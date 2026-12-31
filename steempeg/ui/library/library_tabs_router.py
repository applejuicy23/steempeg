"""Library tab bar, panel router (set_view_mode/apply_sorting/show_filter_menu/refresh_library), and UI state persistence."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
from PySide6.QtCore import Qt, QPoint, QSize, QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QMenu,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
    QFrame,
)
from steempeg.infra import cache
from steempeg.core.games import game_icon_cache_path
from steempeg.core.rendered_media import (
    load_rendered_companion_meta,
    parse_app_id_from_clip_folder,
    parse_app_id_from_name,
)
from steempeg.library.rendered_scan import ScannedRenderedFile
from steempeg.ui.library.library_tab import LibraryTabStrip, LibraryTabWidget
from steempeg.ui.library.library_styles import (
    install_library_vertical_scrollbar,
    library_grid_stylesheet,
    library_table_stylesheet,
)
from steempeg.ui.library.rendered_constants import (
    RENDERED_ALL_EXTS,
    _ADD_PANEL_BTN,
    _FULL_SORT_DEFS,
    _HEALTH_SORT_INDICES,
    _LIBRARY_PANEL_DEFS,
    _RENDERED_IDLE_FILL_START_MS,
    _SCREENSHOTS_SORT_DEFS,
    _SCREENSHOT_HIDDEN_SORT,
    _screenshots_local_sort_index,
)


class LibraryTabsRouterMixin:
    """Mixin slice extracted from ``steempeg.ui.library.rendered_library.RenderedLibraryMixin``."""

    def _init_rendered_library_state(self):
        self._library_panel_mode = "clips"
        self._library_tabs: dict[str, LibraryTabWidget] = {}
        self._rendered_filter_types: set[str] | None = None
        self._rendered_filter_games: set[str] | None = None
        self._rendered_filter_tags: set[str] | None = None
        self._screenshots_filter_games: set[str] | None = None
        self._screenshots_filter_folders: set[str] | None = None
        self._screenshots_filter_tags: set[str] | None = None
        self._clips_view_mode = "grid"
        self._rendered_view_mode = "grid"
        self._screenshots_view_mode = "grid"
        from steempeg.ui.library.card_sizes import (
            DEFAULT_LIBRARY_CARD_SIZE,
            DEFAULT_SCREENSHOTS_CARD_SIZE,
        )

        self._clips_card_size = DEFAULT_LIBRARY_CARD_SIZE
        self._rendered_card_size = DEFAULT_LIBRARY_CARD_SIZE
        self._screenshots_card_size = DEFAULT_SCREENSHOTS_CARD_SIZE
        self._saved_clips_selection_path = ""
        self._saved_rendered_selection_path = ""
        self._library_ui_restored = False
        self._library_ui_persist_ready = False
        self._library_filters_hydrated = False
        self._rendered_scan_generation = 0
        self._defer_rendered_scan_until_clips_done = False
        self._clips_scan_active = False
        self._rendered_scan_active = False
        self._startup_library_scan_active = False
        # Independent sort choice per library tab (survives tab switches + restart).
        self._sort_index_by_panel = {
            "clips": 0,
            "rendered": 0,
            "screenshots": 8,  # Date newest — matches previous scan order
        }
        # Last sort index actually applied to each panel's data (skip rebuild on tab switch).
        self._sort_applied_by_panel: dict[str, int] = {}
        self._sort_combo_mode: str | None = None
        self._library_rendered_rows: list[ScannedRenderedFile] = []
        # Screenshots viewport lazy-load (placeholders until visible).
        self._screenshots_scroll_active = False
        self._screenshots_viewport_timer: QTimer | None = None
        self._screenshot_live_paths: set[str] = set()
        # Rendered grid: placeholders until viewport / quiet idle fill.
        self._rendered_scroll_active = False
        self._rendered_viewport_timer: QTimer | None = None
        self._rendered_idle_fill_timer: QTimer | None = None
        self._rendered_viewport_lazy = True

    def _library_tab_visual_order(self) -> list[str]:
        host = getattr(self, "library_tabs_host", None)
        if host is None:
            return list(getattr(self, "_library_tabs", {}) or ())
        order: list[str] = []
        for i in range(host.count()):
            item = host.itemAt(i)
            w = item.widget() if item is not None else None
            if isinstance(w, LibraryTabWidget) and w.mode:
                order.append(w.mode)
        return order

    def _apply_library_tab_order(self, wanted: list[str] | None) -> None:
        host = getattr(self, "library_tabs_host", None)
        tabs = getattr(self, "_library_tabs", None)
        if host is None or not tabs:
            return
        catalog = [m for m, _ in _LIBRARY_PANEL_DEFS]
        seen: list[str] = []
        for mode in wanted or ():
            if mode in tabs and mode not in seen:
                seen.append(mode)
        for mode in catalog:
            if mode in tabs and mode not in seen:
                seen.append(mode)
        for mode in list(tabs):
            if mode not in seen:
                seen.append(mode)
        for mode in seen:
            tab = tabs.get(mode)
            if tab is None:
                continue
            host.removeWidget(tab)
        for i, mode in enumerate(seen):
            tab = tabs.get(mode)
            if tab is None:
                continue
            host.insertWidget(i, tab)
            tab.show()
        self._pin_library_add_button_last()

    def _pin_library_add_button_last(self) -> None:
        """Keep ``+`` after every library tab (never between tabs)."""
        host = getattr(self, "library_tabs_host", None)
        btn = getattr(self, "btn_library_add", None)
        if host is None or btn is None:
            return
        host.removeWidget(btn)
        host.addWidget(btn)
        btn.show()

    def _reorder_library_tab_at(self, source: str, insert_idx: int) -> None:
        tabs = getattr(self, "_library_tabs", {})
        if source not in tabs:
            return
        remaining = [m for m in self._library_tab_visual_order() if m != source]
        idx = max(0, min(int(insert_idx), len(remaining)))
        remaining.insert(idx, source)
        if remaining == self._library_tab_visual_order():
            return
        self._apply_library_tab_order(remaining)
        self._schedule_persist_library_ui_state()

    def _make_library_tab_button(self, label: str, mode: str) -> LibraryTabWidget:
        from steempeg.ui.ui_density import COMFORT, tab_label

        dense = getattr(self, "_ui_density", None) or COMFORT
        tab = LibraryTabWidget(tab_label(mode, dense), mode)
        tab.apply_density(dense)
        tab.activated.connect(self.set_library_panel)
        tab.close_requested.connect(self._close_library_tab)
        return tab

    def setup_library_tab_bar(self, cm_row: QHBoxLayout):
        """Chrome-like tab row with a + button to add panels."""
        self._init_rendered_library_state()
        self.library_tab_strip = LibraryTabStrip()
        self.library_tabs_host = self.library_tab_strip.tabs_layout
        self.library_tab_strip.tab_moved.connect(self._reorder_library_tab_at)

        clips_tab = self._make_library_tab_button("📁 Clips Manager", "clips")
        self._library_tabs["clips"] = clips_tab
        self.library_tabs_host.addWidget(clips_tab)

        self.btn_library_add = QPushButton("+")
        self.btn_library_add.setFixedSize(40, 40)
        self.btn_library_add.setToolTip("Add library panel")
        self.btn_library_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_library_add.setStyleSheet(_ADD_PANEL_BTN)
        self.btn_library_add.clicked.connect(self._show_add_library_panel_menu)
        self.library_tabs_host.addWidget(self.btn_library_add)

        cm_row.addStretch()
        cm_row.addWidget(self.library_tab_strip)
        cm_row.addStretch()

        if hasattr(self, "library_toolbar_pill"):
            pass  # live toolbar — never hide
        elif hasattr(self, "mega_top_pill"):
            self.mega_top_pill.hide()

        for key, tab in self._library_tabs.items():
            tab.set_active(key == "clips")

        self._sync_library_add_button()

        if hasattr(self, "_sync_sort_combo_for_panel"):
            self._sync_sort_combo_for_panel()

    def _sync_library_add_button(self):
        """Show + while a panel can still be added; flip to − when the catalog is full."""
        if not hasattr(self, "btn_library_add"):
            return
        total = len(_LIBRARY_PANEL_DEFS)
        open_count = len(self._library_tabs)
        if open_count >= total:
            self.btn_library_add.setText("−")
            self.btn_library_add.setToolTip("Remove library panel")
        else:
            self.btn_library_add.setText("+")
            self.btn_library_add.setToolTip("Add or remove library panels")

    def _show_add_library_panel_menu(self):
        from steempeg.ui import ui_theme as ut

        menu = QMenu(self.ui)
        menu.setStyleSheet(ut.logs_menu_stylesheet())
        actions: dict = {}

        for mode, label in _LIBRARY_PANEL_DEFS:
            if mode in self._library_tabs:
                # Empty chrome is allowed — any open tab can be closed.
                act = menu.addAction(f"−  {label}")
                actions[act] = ("close", mode)
            else:
                act = menu.addAction(f"+  {label}")
                actions[act] = ("open", mode)

        if not actions:
            return

        pos = self.btn_library_add.mapToGlobal(QPoint(0, self.btn_library_add.height()))
        chosen = menu.exec(pos)
        if chosen not in actions:
            return
        kind, mode = actions[chosen]
        if kind == "open":
            self.open_library_panel(mode)
        else:
            self._close_library_tab(mode)

    def _library_chrome_is_empty(self) -> bool:
        return not bool(getattr(self, "_library_tabs", None))

    def _library_toolbar_control_widgets(self) -> list:
        """Controls inside the toolbar pill (shell stays; these hide when empty)."""
        widgets = []
        chrome = getattr(self, "view_mode_chrome", None)
        if chrome is not None:
            for attr in ("lbl_view", "toggle_pill", "lbl_count"):
                w = getattr(chrome, attr, None)
                if w is not None:
                    widgets.append(w)
        else:
            for attr in ("_lbl_view", "toggle_pill", "lbl_clip_count"):
                w = getattr(self, attr, None)
                if w is not None:
                    widgets.append(w)
        group = getattr(self, "_library_sort_filter_group", None)
        if group is not None:
            widgets.append(group)
        else:
            for attr in (
                "_lbl_sorting",
                "combo_sort",
                "btn_search_pill",
                "btn_tags_pill",
                "btn_filter_pill",
            ):
                w = getattr(self, attr, None)
                if w is not None:
                    widgets.append(w)
        return widgets

    def _set_library_chrome_controls_visible(self, visible: bool) -> None:
        """Show/hide toolbar controls + Choose Folder / Refresh (not About row)."""
        pill = getattr(self, "library_toolbar_pill", None)
        if pill is not None:
            try:
                if not visible:
                    # Keep the island height when every control is hidden.
                    if not getattr(self, "_library_toolbar_empty_min_h", None):
                        self._library_toolbar_empty_min_h = max(
                            int(pill.height()),
                            int(pill.sizeHint().height()),
                            40,
                        )
                    pill.setMinimumHeight(int(self._library_toolbar_empty_min_h))
                else:
                    pill.setMinimumHeight(0)
            except RuntimeError:
                pass
        for w in self._library_toolbar_control_widgets():
            try:
                w.setVisible(bool(visible))
            except RuntimeError:
                pass
        for attr in ("folder_picker", "btn_refresh"):
            w = getattr(self, attr, None)
            if w is None:
                continue
            try:
                w.setVisible(bool(visible))
            except RuntimeError:
                pass

    def _ensure_library_empty_page(self) -> None:
        """Queue-style plaque when every chrome tab is closed."""
        if getattr(self, "library_empty_page", None) is not None:
            return
        if not hasattr(self, "library_stack"):
            return
        from steempeg.ui.icon_utils import apply_square_icon, app_logo_pixmap

        page = QWidget()
        page.setObjectName("libraryEmptyPage")
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(12, 24, 12, 24)
        lay.setSpacing(0)

        panel = QFrame()
        panel.setObjectName("libraryEmptyPanel")
        panel.setStyleSheet(
            "QFrame#libraryEmptyPanel {"
            " background-color: #262229; border: 1px solid #3d3d45; border-radius: 18px; }"
        )
        panel.setMaximumWidth(300)
        panel_lay = QVBoxLayout(panel)
        panel_lay.setContentsMargins(20, 18, 20, 16)
        panel_lay.setSpacing(8)
        panel_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        logo = QLabel()
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet("background: transparent; border: none;")
        apply_square_icon(logo, app_logo_pixmap(48, dpr=1.0), 48)
        panel_lay.addWidget(logo, 0, Qt.AlignmentFlag.AlignHCenter)
        panel_lay.addSpacing(4)

        title = QLabel("Select a tab to continue")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setWordWrap(False)
        title.setStyleSheet(
            f"color: #c4b5e8; font-size: 14px; font-weight: bold; border: none;"
            f" background: transparent; font-family: {tok.FONT_APP};"
        )
        hint = QLabel("Use + to choose")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(False)
        hint.setStyleSheet(
            f"color: #8a8a8a; font-size: 12px; border: none; background: transparent;"
            f" font-family: {tok.FONT_APP};"
        )
        panel_lay.addWidget(title)
        panel_lay.addWidget(hint)

        lay.addStretch(1)
        lay.addWidget(panel, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(2)

        self.library_empty_page = page
        self.library_empty_panel = panel
        self.library_empty_logo = logo
        self.library_empty_title = title
        self.library_empty_hint = hint
        self.library_stack.addWidget(page)

    def _apply_empty_library_chrome(self) -> None:
        """No open chrome tabs — keep panel size, empty toolbar shell, placeholder."""
        old_mode = getattr(self, "_library_panel_mode", "clips")
        if old_mode == "clips" and hasattr(self, "cancel_trim_mode"):
            try:
                self.cancel_trim_mode()
            except Exception:
                pass
        self._library_panel_mode = ""
        self._ensure_library_empty_page()
        empty = getattr(self, "library_empty_page", None)
        if empty is not None and hasattr(self, "library_stack"):
            self.library_stack.setCurrentWidget(empty)
        self._set_library_chrome_controls_visible(False)
        self._sync_library_add_button()
        if hasattr(self, "_clear_clips_selection_visual"):
            try:
                self._clear_clips_selection_visual()
            except Exception:
                pass
        if hasattr(self, "_clear_rendered_selection_visual"):
            try:
                self._clear_rendered_selection_visual()
            except Exception:
                pass
        if hasattr(self, "_clear_screenshots_selection_visual"):
            try:
                self._clear_screenshots_selection_visual()
            except Exception:
                pass
        if hasattr(self, "_reset_player_placeholder_default"):
            try:
                self._reset_player_placeholder_default()
            except Exception:
                pass
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()
        if hasattr(self, "sync_filter_pill_badge"):
            try:
                self.sync_filter_pill_badge()
            except Exception:
                pass

    def _sync_sort_combo_for_panel(self):
        if not hasattr(self, "combo_sort"):
            return
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode not in ("clips", "rendered", "screenshots"):
            return
        if mode == "screenshots":
            self._ensure_screenshots_sort_combo()
            return
        self._ensure_full_sort_combo()
        view = self.combo_sort.view()
        for i in range(self.combo_sort.count()):
            view.setRowHidden(i, False)
        if mode == "rendered":
            for i in _HEALTH_SORT_INDICES:
                view.setRowHidden(i, True)
        from steempeg.ui.widgets.combo_chrome import fit_combo_popup_to_contents

        fit_combo_popup_to_contents(self.combo_sort)

    def _rebuild_sort_combo_items(
        self, items: tuple[tuple[str, str], ...], *, mode_key: str
    ) -> None:
        from steempeg.infra.paths import get_resource_path

        combo = self.combo_sort
        if getattr(self, "_sort_combo_mode", None) == mode_key and combo.count() == len(
            items
        ):
            return
        combo.blockSignals(True)
        try:
            combo.clear()
            for icon_name, label in items:
                combo.addItem(QIcon(get_resource_path(icon_name)), label)
            combo.setMaxVisibleItems(max(14, len(items)))
            from steempeg.ui.widgets.combo_chrome import fit_combo_popup_to_contents

            fit_combo_popup_to_contents(combo)
            self._sort_combo_mode = mode_key
        finally:
            combo.blockSignals(False)

    def _ensure_full_sort_combo(self) -> None:
        self._rebuild_sort_combo_items(_FULL_SORT_DEFS, mode_key="full")

    def _ensure_screenshots_sort_combo(self) -> None:
        shot_items = tuple((icon, label) for _g, icon, label in _SCREENSHOTS_SORT_DEFS)
        self._rebuild_sort_combo_items(shot_items, mode_key="screenshots")

    def _screenshots_global_sort_index(self) -> int:
        if not hasattr(self, "combo_sort"):
            return 8
        local = int(self.combo_sort.currentIndex())
        if getattr(self, "_sort_combo_mode", None) == "screenshots":
            if 0 <= local < len(_SCREENSHOTS_SORT_DEFS):
                return int(_SCREENSHOTS_SORT_DEFS[local][0])
            return 8
        idx = local
        if idx not in {g for g, _, _ in _SCREENSHOTS_SORT_DEFS}:
            return 8
        return idx

    def _sort_indices_valid_for_panel(self, mode: str) -> set[int]:
        hidden = set()
        if mode == "screenshots":
            hidden = set(_SCREENSHOT_HIDDEN_SORT)
        elif mode == "rendered":
            hidden = set(_HEALTH_SORT_INDICES)
        total = self.combo_sort.count() if hasattr(self, "combo_sort") else 13
        return {i for i in range(total) if i not in hidden}

    def _stash_sort_for_panel(self, mode: str) -> None:
        if not hasattr(self, "combo_sort") or not mode:
            return
        if not hasattr(self, "_sort_index_by_panel"):
            self._sort_index_by_panel = {}
        if mode == "screenshots":
            self._sort_index_by_panel[mode] = self._screenshots_global_sort_index()
        else:
            self._sort_index_by_panel[mode] = int(self.combo_sort.currentIndex())

    def _restore_sort_for_panel(self, mode: str) -> None:
        if not hasattr(self, "combo_sort") or not mode:
            return
        if not hasattr(self, "_sort_index_by_panel"):
            self._sort_index_by_panel = {"clips": 0, "rendered": 0, "screenshots": 8}
        idx = int(self._sort_index_by_panel.get(mode, 0))
        valid = self._sort_indices_valid_for_panel(mode)
        if idx not in valid:
            idx = 8 if mode == "screenshots" else 0
            self._sort_index_by_panel[mode] = idx
        if mode == "screenshots":
            local = _screenshots_local_sort_index(idx)
            if self.combo_sort.currentIndex() == local:
                return
            self.combo_sort.blockSignals(True)
            self.combo_sort.setCurrentIndex(local)
            self.combo_sort.blockSignals(False)
            return
        if self.combo_sort.currentIndex() == idx:
            return
        self.combo_sort.blockSignals(True)
        self.combo_sort.setCurrentIndex(idx)
        self.combo_sort.blockSignals(False)

    def _remember_current_panel_sort(self) -> None:
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode not in ("clips", "rendered", "screenshots"):
            return
        self._stash_sort_for_panel(mode)

    def _stash_library_tab_selection(self, tab: str) -> None:
        if tab == "rendered" and hasattr(self, "table_rendered"):
            row = self.table_rendered.currentRow()
            if row >= 0:
                cell = self.table_rendered.item(row, 0)
                if cell:
                    self._saved_rendered_selection_path = cell.data(Qt.ItemDataRole.UserRole) or ""
            else:
                self._saved_rendered_selection_path = ""
        elif tab == "clips" and hasattr(self.ui, "table_clips"):
            row = self.ui.table_clips.currentRow()
            if row >= 0:
                cell = self.ui.table_clips.item(row, 0)
                if cell:
                    self._saved_clips_selection_path = cell.data(Qt.ItemDataRole.UserRole) or ""
            else:
                self._saved_clips_selection_path = ""

    def _clear_clips_selection_visual(self) -> None:
        # Bookkeeping + grid/table can diverge after Size rebuild / tab hide —
        # union everything that might still show a purple ring.
        to_clear: set[int] = set(getattr(self, "_clips_visual_selected_rows", None) or set())
        if hasattr(self, "grid_clips"):
            for item in self.grid_clips.selectedItems():
                row = item.data(Qt.ItemDataRole.UserRole)
                if row is not None:
                    try:
                        to_clear.add(int(row))
                    except (TypeError, ValueError):
                        pass
        if hasattr(self.ui, "table_clips"):
            sm = self.ui.table_clips.selectionModel()
            if sm is not None:
                for idx in sm.selectedRows():
                    to_clear.add(int(idx.row()))
            self.ui.table_clips.blockSignals(True)
            self.ui.table_clips.clearSelection()
            self.ui.table_clips.setCurrentCell(-1, -1)
            self.ui.table_clips.blockSignals(False)
        if hasattr(self, "grid_clips"):
            self.grid_clips.blockSignals(True)
            self.grid_clips.clearSelection()
            self.grid_clips.setCurrentItem(None)
            self.grid_clips.blockSignals(False)
            from steempeg.ui.library.grid_view import ClipCard

            # Sweep live cards — clearSelection alone never touches ClipCard chrome.
            for i in range(self.grid_clips.count()):
                item = self.grid_clips.item(i)
                if item is None:
                    continue
                card = self.grid_clips.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                row = item.data(Qt.ItemDataRole.UserRole)
                try:
                    row_i = int(row) if row is not None else None
                except (TypeError, ValueError):
                    row_i = None
                needs = (
                    getattr(card, "_selected", False)
                    or getattr(card, "_hovered", False)
                    or (row_i is not None and row_i in to_clear)
                )
                if not needs:
                    continue
                card.set_selected(False)
                card.clear_chrome_hover()
        self._clips_visual_selected_rows = set()

    def _clear_rendered_selection_visual(self) -> None:
        if hasattr(self, "table_rendered"):
            self.table_rendered.blockSignals(True)
            self.table_rendered.clearSelection()
            self.table_rendered.setCurrentCell(-1, -1)
            self.table_rendered.blockSignals(False)
        if hasattr(self, "grid_rendered"):
            self.grid_rendered.blockSignals(True)
            self.grid_rendered.clearSelection()
            self.grid_rendered.setCurrentItem(None)
            self.grid_rendered.blockSignals(False)
            self._sync_rendered_grid_card_visuals()

    def library_has_item_selection(self) -> bool:
        """True when Clips / Rendered / Screenshots has one or more selected cards."""
        grid = getattr(self, "grid_clips", None)
        if grid is not None and grid.selectedItems():
            return True
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is not None:
            sm = table.selectionModel()
            if sm is not None and sm.hasSelection():
                return True
        rgrid = getattr(self, "grid_rendered", None)
        if rgrid is not None and rgrid.selectedItems():
            return True
        rtable = getattr(self, "table_rendered", None)
        if rtable is not None:
            sm = rtable.selectionModel()
            if sm is not None and sm.hasSelection():
                return True
        sgrid = getattr(self, "grid_screenshots", None)
        if sgrid is not None and sgrid.selectedItems():
            return True
        return False

    def clear_library_item_selection(self) -> bool:
        """Esc: drop Ctrl/Shift multi-select (and single select). Returns True if cleared."""
        if not self.library_has_item_selection():
            return False
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()
        if hasattr(self, "_clear_rendered_selection_visual"):
            self._clear_rendered_selection_visual()
        if hasattr(self, "_clear_screenshots_selection_visual"):
            self._clear_screenshots_selection_visual()
        return True

    def _restore_library_tab_selection(self, tab: str) -> None:
        """Re-paint the saved row highlight after a tab switch (preview keeps playing)."""
        if tab == "rendered":
            path = getattr(self, "_saved_rendered_selection_path", "")
            if path:
                self._highlight_rendered_path(path)
            else:
                self._clear_rendered_selection_visual()
        elif tab == "screenshots":
            # Screenshots grid selection is independent; do not re-paint Clips.
            return
        else:
            # Force a full card chrome pass after tab restore — row ids / widgets
            # may have shifted while Clips was hidden (sort, viewport refresh).
            self._clips_visual_selected_rows = None
            path = getattr(self, "_saved_clips_selection_path", "")
            if path:
                self._highlight_clip_path(path)
            else:
                self._clear_clips_selection_visual()

    def _highlight_clip_path(self, clip_path: str) -> bool:
        """Select clip in table/grid for display only — does not change preview or other panel."""
        if not self._is_valid_clip_path(clip_path) or not hasattr(self.ui, "table_clips"):
            return False
        norm = os.path.normpath(clip_path)
        for row in range(self.ui.table_clips.rowCount()):
            cell = self.ui.table_clips.item(row, 0)
            if not cell:
                continue
            row_path = cell.data(Qt.ItemDataRole.UserRole)
            if row_path and os.path.normpath(row_path) == norm:
                self.ui.table_clips.blockSignals(True)
                self.ui.table_clips.selectRow(row)
                self.ui.table_clips.setCurrentCell(row, 0)
                self.ui.table_clips.blockSignals(False)
                if hasattr(self, "sync_grid_from_table_selection"):
                    self.sync_grid_from_table_selection()
                return True
        return False

    def _highlight_rendered_path(self, file_path: str) -> bool:
        """Select rendered row in table/grid for display only."""
        if not file_path or not hasattr(self, "table_rendered"):
            return False
        norm = os.path.normpath(file_path)
        for row in range(self.table_rendered.rowCount()):
            cell = self.table_rendered.item(row, 0)
            if not cell:
                continue
            row_path = cell.data(Qt.ItemDataRole.UserRole)
            if row_path and os.path.normpath(row_path) == norm:
                sm = self.table_rendered.selectionModel()
                self.table_rendered.blockSignals(True)
                if sm is not None:
                    sm.blockSignals(True)
                try:
                    self.table_rendered.selectRow(row)
                    self.table_rendered.setCurrentCell(row, 0)
                finally:
                    if sm is not None:
                        sm.blockSignals(False)
                    self.table_rendered.blockSignals(False)
                self._sync_rendered_grid_from_table()
                return True
        return False

    def _close_library_tab(self, mode: str):
        if mode not in self._library_tabs:
            return
        was_active = getattr(self, "_library_panel_mode", "") == mode
        tab = self._library_tabs.pop(mode)
        self.library_tabs_host.removeWidget(tab)
        tab.deleteLater()
        self._sync_library_add_button()
        if not self._library_tabs:
            self._apply_empty_library_chrome()
            self._schedule_persist_library_ui_state()
            return
        if was_active:
            visual = self._library_tab_visual_order()
            fallback = visual[0] if visual else next(iter(self._library_tabs))
            self.set_library_panel(fallback)
        else:
            self._persist_library_ui_state()

    def open_library_panel(self, mode: str):
        self._ensure_library_tab(mode)
        self.set_library_panel(mode)

    def _ensure_library_tab(self, mode: str):
        if mode in self._library_tabs:
            return
        labels = dict(_LIBRARY_PANEL_DEFS)
        if mode not in labels:
            return
        if mode == "rendered":
            self._ensure_rendered_widgets()
        elif mode == "screenshots":
            self._ensure_screenshots_widgets()
        tab = self._make_library_tab_button(labels[mode], mode)
        # Insert before ``+`` so the add button stays last (Chrome-like).
        host = self.library_tabs_host
        add_btn = getattr(self, "btn_library_add", None)
        insert_at = host.count()
        if add_btn is not None:
            for i in range(host.count()):
                item = host.itemAt(i)
                if item is not None and item.widget() is add_btn:
                    insert_at = i
                    break
        host.insertWidget(insert_at, tab)
        self._library_tabs[mode] = tab
        self._pin_library_add_button_last()
        self._sync_library_add_button()
        # Leaving empty chrome — restore toolbar + footer folder/refresh.
        if getattr(self, "_library_panel_mode", None) == "":
            self._set_library_chrome_controls_visible(True)
        if not getattr(self, "_restoring_library_state", False):
            self._persist_library_ui_state()

    def _ensure_rendered_tab(self):
        self._ensure_library_tab("rendered")

    def _wants_rendered_library_ui(self, state: dict) -> bool:
        return bool(
            state.get("rendered_tab_open")
            or state.get("library_panel_mode") == "rendered"
            or state.get("preview_kind") == "rendered"
        )

    def set_library_panel(self, mode: str):
        if mode not in self._library_tabs:
            return
        # Leaving empty chrome (panel size unchanged; controls come back).
        if getattr(self, "_library_panel_mode", None) == "":
            self._set_library_chrome_controls_visible(True)
        old_mode = getattr(self, "_library_panel_mode", "clips")
        if old_mode != mode:
            if hasattr(self, "stop_clip_card_hover_preview"):
                self.stop_clip_card_hover_preview()
            if old_mode in ("clips", "rendered", "screenshots"):
                self._stash_library_tab_selection(old_mode)
                self._stash_sort_for_panel(old_mode)
            # Trim belongs to a clip preview; leaving the Clips tab must drop the trim
            # handles/button so they don't linger over a rendered preview.
            if old_mode == "clips" and hasattr(self, "cancel_trim_mode"):
                self.cancel_trim_mode()
        self._library_panel_mode = mode
        for key, tab in self._library_tabs.items():
            tab.set_active(key == mode)
        if hasattr(self, "sync_filter_pill_badge"):
            self.sync_filter_pill_badge()
        if hasattr(self, "library_stack"):
            self.library_stack.setCurrentIndex(self._library_stack_index_for(mode))
        if mode == "rendered":
            self._clear_clips_selection_visual()
            self._clear_screenshots_selection_visual()
            self._ensure_rendered_widgets()
            self._apply_rendered_view_mode(relayout=False)
            if hasattr(self, "_schedule_rendered_viewport_refresh"):
                self._schedule_rendered_viewport_refresh(40)
            if hasattr(self, "_schedule_rendered_poster_backfill"):
                QTimer.singleShot(400, self._schedule_rendered_poster_backfill)
            if hasattr(self, "_schedule_rendered_idle_fill"):
                QTimer.singleShot(
                    _RENDERED_IDLE_FILL_START_MS, self._schedule_rendered_idle_fill
                )
        elif mode == "screenshots":
            self._clear_clips_selection_visual()
            self._clear_rendered_selection_visual()
            self._ensure_screenshots_widgets()
            self._apply_screenshots_view_mode(relayout=False)
            if not getattr(self, "_restoring_library_state", False):
                self._ensure_screenshots_shelf_for_tab()
            else:
                self._schedule_screenshots_viewport_refresh(50)
            self._screenshots_last_reflow_w = None
            self._schedule_screenshots_grid_reflow(50)
        else:
            self._clear_rendered_selection_visual()
            self._clear_screenshots_selection_visual()
            if hasattr(self, "grid_clips"):
                # Same as Open related: keep cards where they are; no full relayout.
                self.apply_clips_view_mode(
                    getattr(self, "_clips_view_mode", "grid"), relayout=False
                )
            if hasattr(self, "_schedule_clips_viewport_refresh"):
                self._schedule_clips_viewport_refresh(50)
        self._sync_library_view_toggle_for_mode()
        self._sync_sort_combo_for_panel()
        if old_mode != mode and mode in ("clips", "rendered", "screenshots"):
            self._restore_sort_for_panel(mode)
            self._restore_library_tab_selection(mode)
            # Re-sort only when this panel's data isn't already in the combo order.
            # Full apply_rendered_sorting rebuilds every grid card — too slow on tab flip.
            want = (
                self._screenshots_global_sort_index()
                if mode == "screenshots" and hasattr(self, "_screenshots_global_sort_index")
                else int(self.combo_sort.currentIndex())
                if hasattr(self, "combo_sort")
                else 0
            )
            last = getattr(self, "_sort_applied_by_panel", {}).get(mode)
            if last != want and hasattr(self, "apply_sorting"):
                self.apply_sorting()
        self._update_library_count_label()
        self._sync_library_mode_chrome()
        self._sync_library_footer_for_mode()
        if hasattr(self, "update_final_setup"):
            # Defer summary rebuild — sync update_final_setup on every tab flip
            # fights splitter glue and feels like UI-thread lag.
            if hasattr(self, "_schedule_update_final_setup"):
                self._schedule_update_final_setup(0)
            else:
                self.update_final_setup()
            if hasattr(self, "_update_start_button_label"):
                self._update_start_button_label()
        self._schedule_persist_library_ui_state()
        # Library tab flips resize chrome / clear hover without a fresh Enter on the
        # traffic lights — re-sync so close/minimize glyphs work after a tab click.
        # Use module-level QTimer — a local import here makes QTimer unbound above.
        try:
            from steempeg.ui.window_chrome import (
                force_app_cursor_resync,
                refresh_traffic_lights_under_cursor,
            )

            ui = getattr(self, "ui", None)
            if ui is not None:
                QTimer.singleShot(0, lambda w=ui: refresh_traffic_lights_under_cursor(w))
                QTimer.singleShot(0, force_app_cursor_resync)
        except Exception:
            pass

    def _library_stack_index_for(self, mode: str) -> int:
        if not hasattr(self, "library_stack"):
            return 0
        if mode == "rendered":
            self._ensure_rendered_widgets()
            idx = self.library_stack.indexOf(self.rendered_page)
            return idx if idx >= 0 else 0
        if mode == "screenshots":
            self._ensure_screenshots_widgets()
            idx = self.library_stack.indexOf(self.screenshots_page)
            return idx if idx >= 0 else 0
        idx = self.library_stack.indexOf(getattr(self, "clips_page", None))
        return idx if idx >= 0 else 0

    def _sync_library_footer_for_mode(self) -> None:
        """Swap Choose Folder / Refresh chrome to match the active library tab."""
        from steempeg.ui.ui_density import (
            COMFORT,
            folder_button_label,
            records_folder_button_label,
            screenshots_folder_button_label,
        )

        if self._library_chrome_is_empty() or getattr(self, "_library_panel_mode", "") == "":
            self._set_library_chrome_controls_visible(False)
            return

        mode = getattr(self, "_library_panel_mode", "clips")
        dense = (
            getattr(self, "_ui_density", None)
            or COMFORT
        )
        picker = getattr(self, "folder_picker", None)
        refresh = getattr(self, "btn_refresh", None)

        # Empty chrome may have hidden these — restore when a tab is active.
        if picker is not None:
            picker.setVisible(True)
        if refresh is not None:
            refresh.setVisible(True)

        if picker is not None:
            from steempeg.ui.signal_utils import safe_disconnect

            safe_disconnect(picker.main_btn.clicked)
            safe_disconnect(picker.add_btn.clicked)

            if mode == "rendered":
                path = getattr(self, "custom_destination", "") or ""
                tip = path or "Export / Records folder"
                picker.set_folder_label(records_folder_button_label(dense), tip)
                picker.set_add_visible(False)
                picker.main_btn.clicked.connect(self.choose_records_folder)
            elif mode == "screenshots":
                folder = self._screenshots_folder_path()
                tip = folder or "Screenshots folder"
                picker.set_folder_label(screenshots_folder_button_label(dense), tip)
                picker.set_add_visible(False)
                picker.main_btn.clicked.connect(self.choose_screenshots_folder)
            else:
                folders = getattr(self, "clips_folders", []) or []
                tip = ("Library folders:\n" + "\n".join(folders)) if len(folders) > 1 else ""
                picker.set_folder_label(folder_button_label(len(folders), dense), tip)
                # Always show + — empty library still needs Discover / Add panel.
                picker.set_add_visible(True)
                picker.main_btn.clicked.connect(self.choose_folder)
                picker.add_btn.clicked.connect(self.show_folders_panel)

        if refresh is not None:
            # Keep the ▾ split on every tab (hiding it made Refresh stretch weirdly).
            if hasattr(refresh, "set_menu_visible"):
                refresh.set_menu_visible(True)
            refresh.main_btn.setToolTip(
                "Rescan Clips Manager, Rendered videos, and Screenshots"
            )
            if hasattr(refresh, "menu_btn"):
                if mode == "rendered":
                    refresh.menu_btn.setToolTip(
                        "Refresh Rendered videos only… (and health re-check)"
                    )
                elif mode == "screenshots":
                    refresh.menu_btn.setToolTip("Refresh Screenshots only…")
                else:
                    refresh.menu_btn.setToolTip(
                        "Refresh Clips Manager only… (and Steam icons / names / health)"
                    )

    def _sync_library_mode_chrome(self):
        """Hide export settings while previewing finished media, not only on the tab."""
        show_bottom = self._should_show_render_dock()
        prev_show = getattr(self, "_render_dock_visible", None)
        self._render_dock_visible = show_bottom

        portable_like = False
        if hasattr(self, "_desktop_render_layout_is_portable_like"):
            try:
                portable_like = bool(self._desktop_render_layout_is_portable_like())
            except Exception:
                portable_like = False

        # Desktop: player wrapper reserves a 10px gap above the splitter handle.
        # Like a Portable: gap lives on bottom_v_wrap (or the middle handle) — keep
        # top_v_wrap flush so library sync cannot fight portable glue.
        if hasattr(self, "top_v_wrap") and self.top_v_wrap.layout() is not None:
            m = self.top_v_wrap.layout().contentsMargins()
            if portable_like:
                self.top_v_wrap.layout().setContentsMargins(
                    m.left(), m.top(), m.right(), 0
                )
            else:
                self.top_v_wrap.layout().setContentsMargins(
                    m.left(), m.top(), m.right(), 10 if show_bottom else 0
                )

        immersive = getattr(self, "is_theater", False) or getattr(
            self, "is_fullscreen", False
        )
        # Theatre / fullscreen own dock visibility — don't fight their layout
        # (Like a Portable glue + bottom show/hide made theatre enter ragged).
        if immersive:
            self._render_dock_visible = False
            return

        # Snapshot a usable dock height before mode-hide. Suppress HideWatcher so its
        # Hide/Show setSizes cannot race Like a Portable glue / our restore.
        hw = getattr(self, "hide_watcher", None)
        if (
            not show_bottom
            and prev_show is not False
            and hasattr(self, "main_v_splitter")
        ):
            try:
                cur = list(self.main_v_splitter.sizes())
            except RuntimeError:
                cur = []
            if len(cur) >= 2 and cur[1] > 0:
                self._render_dock_saved_sizes = cur

        if hw is not None and hasattr(hw, "set_suppressed"):
            hw.set_suppressed(True)
        try:
            if hasattr(self, "bottom_v_wrap"):
                self.bottom_v_wrap.setVisible(show_bottom)
            if hasattr(self, "main_v_splitter") and not immersive:
                sizes = self.main_v_splitter.sizes()
                total = sum(sizes) if sum(sizes) > 0 else self.main_v_splitter.height()
                total = max(int(total), 1)
                if show_bottom:
                    # Only restore when leaving a mode-hide (Screenshots / rendered
                    # preview), NOT on every sync while the user collapsed by hand.
                    if (
                        prev_show is False
                        and len(sizes) >= 2
                        and sizes[1] <= 0
                    ):
                        saved = getattr(self, "_render_dock_saved_sizes", None)
                        if portable_like and hasattr(
                            self, "_glue_portable_like_dash_open"
                        ):
                            self._portable_like_dash_closed = False
                            self._glue_portable_like_dash_open()
                        elif (
                            saved
                            and len(saved) >= 2
                            and saved[1] > 0
                        ):
                            self.main_v_splitter.setSizes(saved)
                        elif hasattr(self, "_apply_desktop_main_v_splitter_sizes"):
                            self._apply_desktop_main_v_splitter_sizes()
                        else:
                            from steempeg.ui.layout_defaults import (
                                restore_v_splitter_sizes,
                            )

                            self.main_v_splitter.setSizes(
                                restore_v_splitter_sizes(total)
                            )
                        self._render_dock_saved_sizes = None
                else:
                    self.main_v_splitter.setSizes([total, 0])
        finally:
            if hw is not None and hasattr(hw, "set_suppressed"):
                hw.set_suppressed(
                    bool(portable_like)
                    or bool(getattr(self, "_portable_shell", False))
                )

        # Classic Desktop: if neo was left in the Like-a-Portable garage, the
        # bottom dock shows a tall empty black void above the dash — reclaim it.
        if show_bottom and hasattr(self, "_ensure_docked_neo_visible_for_context"):
            try:
                self._ensure_docked_neo_visible_for_context()
            except Exception:
                pass

        # Like a Portable: clip select / mode sync can leave a tall bottom pane
        # (inflated dash height or unlocked glue). Re-pin buttons and re-glue.
        if (
            show_bottom
            and portable_like
            and not immersive
            and not getattr(self, "_portable_like_dash_closed", False)
        ):
            if hasattr(self, "_pin_dash_queue_header_buttons"):
                try:
                    self._pin_dash_queue_header_buttons()
                except Exception:
                    pass
            if hasattr(self, "_glue_portable_like_dash_open"):
                try:
                    self._glue_portable_like_dash_open()
                except Exception:
                    pass

        # Clip select / Screenshots dock hide-show churns geometry; IconMode wrap
        # must recalculate against the settled library width (empty right gap).
        if (
            getattr(self, "_library_panel_mode", "") == "screenshots"
            and prev_show is not None
            and prev_show != show_bottom
        ):
            self._schedule_screenshots_grid_reflow(0)
            self._schedule_screenshots_grid_reflow(80)

    def _is_previewing_rendered_media(self) -> bool:
        if getattr(self, "_rendered_media_path", None):
            return True
        path = getattr(self, "_preview_clip_path", None)
        if path and os.path.isfile(path):
            ext = os.path.splitext(path)[1].lower()
            return ext in RENDERED_ALL_EXTS
        return False

    def _has_active_raw_clip(self) -> bool:
        """True when a Clips Manager Steam clip (folder / .mpd) is the active preview.

        Screenshots tab clears the Clips grid highlight but keeps the player on the
        loaded clip — export chrome must stay available in that case.
        """
        if getattr(self, "_rendered_media_path", None):
            return False
        path = getattr(self, "_preview_clip_path", None)
        if not path:
            return False
        try:
            if os.path.isdir(path):
                return True
            if os.path.isfile(path) and path.lower().endswith(".mpd"):
                return True
        except OSError:
            return False
        return False

    def _render_dock_kept_alive(self) -> bool:
        """True while the user still needs Start / Pause / Cancel / Logs.

        Render Queue open (any jobs) or an in-flight single/batch render must keep
        the bottom dock visible even on the Rendered Videos tab. Theatre and
        fullscreen still hide it via ``_should_show_render_dock``.
        """
        if getattr(self, "_is_rendering", False):
            return True
        if getattr(self, "_queue_batch_active", False):
            return True
        rq = getattr(self, "render_queue", None)
        return bool(rq) and len(rq) > 0

    def _should_show_render_dock(self) -> bool:
        if getattr(self, "is_theater", False) or getattr(self, "is_fullscreen", False):
            return False
        if self._render_dock_kept_alive():
            return True
        # No library chrome tabs — nothing to export from an empty shelf.
        if self._library_chrome_is_empty() or getattr(self, "_library_panel_mode", "") == "":
            return False
        # Loaded Clips Manager .mpd or playable rendered export keeps dash + settings.
        if self._has_active_raw_clip():
            return True
        if self._is_previewing_rendered_media():
            return True
        # Screenshots-only (no raw clip or rendered export): nothing to export.
        if getattr(self, "_library_panel_mode", "clips") == "screenshots":
            return False
        # Clips Manager keeps the stock render dashboard visible even before a clip is selected.
        if getattr(self, "_library_panel_mode", "clips") == "clips":
            return True
        # Idle Rendered Videos with nothing selected: hide settings + controls.
        return False

    def _meta_from_render_job(self, job) -> dict:
        clip_name = os.path.basename(job.clip_path or "")
        app_id = parse_app_id_from_name(clip_name) or parse_app_id_from_clip_folder(clip_name)
        return {
            "app_id": app_id or "",
            "game_name": getattr(job, "game_name", "") or "",
            "clip_path": getattr(job, "clip_path", "") or "",
            "game_icon_path": getattr(job, "game_icon_path", "") or "",
        }

    def _build_rendered_output_meta_index(self) -> dict[str, dict]:
        index: dict[str, dict] = {}
        for job in getattr(self, "render_queue", []):
            out = getattr(job, "output_file", "") or ""
            if out:
                index[os.path.normcase(os.path.normpath(out))] = self._meta_from_render_job(job)
        try:
            from steempeg.render.queue_history import load_history

            hist_path = os.path.join(self.cache_dir, "render_queue_history.json")
            batches = getattr(self, "_render_history_cache", None)
            if batches is None:
                batches = load_history(hist_path)
                self._render_history_cache = batches
            for batch in batches:
                for jdict in batch.jobs:
                    out = jdict.get("output_file")
                    if not out:
                        continue
                    from steempeg.render.queue_history import parse_history_job

                    job, _status = parse_history_job(jdict)
                    if job:
                        index[os.path.normcase(os.path.normpath(out))] = self._meta_from_render_job(job)
        except Exception as exc:
            logging.debug("Rendered output meta index skipped: %s", exc)
        return index

    def _lookup_rendered_source_meta(self, file_path: str, basename: str) -> dict:
        companion = load_rendered_companion_meta(
            file_path, cache_dir=getattr(self, "cache_dir", None)
        )
        if companion:
            return companion

        norm = os.path.normcase(os.path.normpath(file_path))
        index = getattr(self, "_rendered_output_meta_index", None)
        if index is None:
            index = self._build_rendered_output_meta_index()
            self._rendered_output_meta_index = index
        if norm in index:
            return index[norm]

        app_id = parse_app_id_from_name(basename)
        if app_id:
            return {"app_id": app_id}
        return {}

    def _game_icon_path_for_rendered(self, app_id: str | None, fallback: str = "") -> str:
        if app_id:
            cache_icon = game_icon_cache_path(self.cache_dir, app_id)
            if os.path.isfile(cache_icon) and os.path.getsize(cache_icon) > 100:
                return cache_icon
        return fallback if fallback and os.path.isfile(fallback) else ""

    def _library_ui_path(self) -> str:
        return os.path.join(self.cache_dir, "library_ui.json")

    def _load_library_ui_state(self) -> dict:
        path = self._library_ui_path()
        data = cache.read_json(path)
        if data:
            return data
        legacy = {}
        if hasattr(self, "load_user_settings"):
            legacy = self.load_user_settings().get("library_ui") or {}
        if legacy:
            try:
                cache.write_json(path, legacy)
            except OSError:
                pass
        return legacy

    def _persist_library_ui_state(self):
        if getattr(self, "_restoring_library_state", False):
            return
        if not getattr(self, "_library_ui_persist_ready", False):
            return
        if not hasattr(self, "save_user_settings"):
            return

        clips_selected = ""
        rendered_selected = ""
        panel_mode = getattr(self, "_library_panel_mode", "clips")
        if panel_mode == "rendered" and hasattr(self, "table_rendered") and self.table_rendered.currentRow() >= 0:
            cell = self.table_rendered.item(self.table_rendered.currentRow(), 0)
            if cell:
                rendered_selected = cell.data(Qt.ItemDataRole.UserRole) or ""

        preview_kind = ""
        preview_path = ""
        if getattr(self, "_rendered_media_path", None):
            preview_kind = "rendered"
            preview_path = self._rendered_media_path

        rendered_tab_open = "rendered" in getattr(self, "_library_tabs", {})
        screenshots_tab_open = "screenshots" in getattr(self, "_library_tabs", {})
        clips_tab_open = "clips" in getattr(self, "_library_tabs", {})
        self._remember_current_panel_sort()
        sorts = getattr(self, "_sort_index_by_panel", {}) or {}
        payload = {
            "library_panel_mode": getattr(self, "_library_panel_mode", "clips") or "",
            "clips_view_mode": getattr(self, "_clips_view_mode", "grid"),
            "rendered_view_mode": getattr(self, "_rendered_view_mode", "grid"),
            "screenshots_view_mode": getattr(self, "_screenshots_view_mode", "grid"),
            "clips_card_size": getattr(self, "_clips_card_size", "big"),
            "rendered_card_size": getattr(self, "_rendered_card_size", "big"),
            "screenshots_card_size": getattr(self, "_screenshots_card_size", "medium"),
            "clips_tab_open": clips_tab_open,
            "rendered_tab_open": rendered_tab_open,
            "screenshots_tab_open": screenshots_tab_open,
            "library_tab_order": self._library_tab_visual_order(),
            "clips_selected_path": clips_selected,
            "rendered_selected_path": rendered_selected,
            "preview_kind": preview_kind,
            "preview_path": preview_path,
            "clips_sort_index": int(sorts.get("clips", 0)),
            "rendered_sort_index": int(sorts.get("rendered", 0)),
            "screenshots_sort_index": int(sorts.get("screenshots", 8)),
        }
        payload.update(self._library_filter_memory_payload())
        try:
            cache.write_json(self._library_ui_path(), payload)
        except OSError as exc:
            logging.warning("Could not save library_ui.json: %s", exc)
        self.save_user_settings("library_ui", payload)
        logging.info(
            "Saved library_ui (clips_tab_open=%s, rendered_tab_open=%s, mode=%s)",
            payload["clips_tab_open"],
            payload["rendered_tab_open"],
            payload["library_panel_mode"],
        )

    def _schedule_persist_library_ui_state(self, delay_ms: int = 180) -> None:
        """Debounce library_ui.json + settings writes off the click/tab stack."""
        if getattr(self, "_restoring_library_state", False):
            return
        if not getattr(self, "_library_ui_persist_ready", False):
            return
        timer = getattr(self, "_library_ui_persist_timer", None)
        if timer is None:
            timer = QTimer(getattr(self, "ui", None))
            timer.setSingleShot(True)
            timer.timeout.connect(self._persist_library_ui_state)
            self._library_ui_persist_timer = timer
        timer.start(max(0, int(delay_ms)))

    def _library_filter_memory_payload(self) -> dict:
        """Filter-memory keys for ``library_ui.json`` (omit = cleared / all-on)."""
        from steempeg.ui.library import filter_persist as fpersist

        payload: dict = {}
        clips = fpersist.encode_clips_filters(getattr(self, "saved_filter_state", None))
        if clips:
            payload["clips_filters"] = clips
        rendered = fpersist.encode_rendered_filters(
            getattr(self, "_rendered_filter_games", None),
            getattr(self, "_rendered_filter_types", None),
            getattr(self, "_rendered_filter_tags", None),
        )
        if rendered:
            payload["rendered_filters"] = rendered
        shots = fpersist.encode_screenshots_filters(
            getattr(self, "_screenshots_filter_games", None),
            getattr(self, "_screenshots_filter_folders", None),
            getattr(self, "_screenshots_filter_tags", None),
        )
        if shots:
            payload["screenshots_filters"] = shots
        return payload

    def _hydrate_library_filters_from_state(self, state: dict | None) -> None:
        """Load filter memory into session attrs (before library paint / scan)."""
        from steempeg.ui.library import filter_persist as fpersist

        data = state if isinstance(state, dict) else {}
        self.saved_filter_state = fpersist.decode_clips_filters(data.get("clips_filters"))
        rgames, types = fpersist.decode_rendered_filters(data.get("rendered_filters"))
        self._rendered_filter_games = rgames
        self._rendered_filter_types = types
        self._rendered_filter_tags = fpersist.decode_rendered_tag_filter(
            data.get("rendered_filters")
        )
        sgames, folders = fpersist.decode_screenshots_filters(
            data.get("screenshots_filters")
        )
        self._screenshots_filter_games = sgames
        self._screenshots_filter_folders = folders
        self._screenshots_filter_tags = fpersist.decode_screenshots_tag_filter(
            data.get("screenshots_filters")
        )
        if hasattr(self, "sync_filter_pill_badge"):
            QTimer.singleShot(0, self.sync_filter_pill_badge)

    def _persist_library_filter_memory(self) -> None:
        """Write filter memory without waiting for the full UI-persist gate.

        Used after Apply / Clear so Clear wipes disk even during the short
        startup window where tab/view restore still holds the gate closed.
        """
        if getattr(self, "_restoring_library_state", False):
            return
        if not hasattr(self, "save_user_settings"):
            return
        state = dict(self._load_library_ui_state() or {})
        for key in ("clips_filters", "rendered_filters", "screenshots_filters"):
            state.pop(key, None)
        state.update(self._library_filter_memory_payload())
        try:
            cache.write_json(self._library_ui_path(), state)
        except OSError as exc:
            logging.warning("Could not save library filter memory: %s", exc)
        self.save_user_settings("library_ui", state)

    def _restore_library_ui_state(self):
        # Filter memory can hydrate before the tab host exists — Skip paint may
        # race the first restore retry.
        if not getattr(self, "_library_filters_hydrated", False):
            early = self._load_library_ui_state()
            if early:
                self._hydrate_library_filters_from_state(early)
                self._library_filters_hydrated = True

        if not hasattr(self, "library_stack") or not hasattr(self, "library_tabs_host"):
            QTimer.singleShot(50, self._restore_library_ui_state)
            return
        state = self._load_library_ui_state()
        if not state:
            return

        logging.info(
            "Restore library_ui (clips_tab_open=%s, rendered_tab_open=%s, mode=%s)",
            state.get("clips_tab_open", True),
            state.get("rendered_tab_open"),
            state.get("library_panel_mode", "clips"),
        )

        # Default True for older saves that never persisted clips_tab_open.
        wants_clips = bool(state.get("clips_tab_open", True))
        wants_rendered = self._wants_rendered_library_ui(state)
        wants_shots = bool(
            state.get("screenshots_tab_open")
            or state.get("library_panel_mode") == "screenshots"
        )

        if wants_rendered and "rendered" not in self._library_tabs:
            self._ensure_rendered_tab()
            logging.info(
                "Restored Rendered videos tab (panel_mode=%s)",
                state.get("library_panel_mode", "clips"),
            )

        if wants_shots and "screenshots" not in self._library_tabs:
            self._ensure_library_tab("screenshots")

        if getattr(self, "_library_ui_restored", False):
            if wants_rendered and "rendered" not in self._library_tabs:
                self._ensure_rendered_tab()
            if wants_shots and "screenshots" not in self._library_tabs:
                self._ensure_library_tab("screenshots")
            return

        self._saved_clips_selection_path = ""
        self._saved_rendered_selection_path = state.get("rendered_selected_path") or ""
        self._restoring_library_state = True
        try:
            clips_vm = state.get("clips_view_mode")
            rendered_vm = state.get("rendered_view_mode")
            screenshots_vm = state.get("screenshots_view_mode")
            from steempeg.ui.library.card_sizes import normalize_card_size
            from steempeg.ui.settings_prefs import load_library_allow_list_view

            allow_list = False
            try:
                allow_list = load_library_allow_list_view(self.load_user_settings() or {})
            except Exception:
                allow_list = False

            if clips_vm in ("grid", "list"):
                # Migrate orphan List → grid unless Settings restored List.
                if clips_vm == "list" and not allow_list:
                    clips_vm = "grid"
                self._clips_view_mode = clips_vm
            if rendered_vm in ("grid", "list"):
                if rendered_vm == "list" and not allow_list:
                    rendered_vm = "grid"
                self._rendered_view_mode = rendered_vm
            if screenshots_vm in ("grid", "list"):
                if screenshots_vm == "list" and not allow_list:
                    screenshots_vm = "grid"
                self._screenshots_view_mode = screenshots_vm

            self._clips_card_size = normalize_card_size(state.get("clips_card_size"))
            self._rendered_card_size = normalize_card_size(state.get("rendered_card_size"))
            from steempeg.ui.library.card_sizes import DEFAULT_SCREENSHOTS_CARD_SIZE

            self._screenshots_card_size = normalize_card_size(
                state.get("screenshots_card_size"),
                default=DEFAULT_SCREENSHOTS_CARD_SIZE,
            )

            def _restore_active_card_size() -> None:
                mode = getattr(self, "_library_panel_mode", "clips")
                if mode == "rendered":
                    key = getattr(self, "_rendered_card_size", "big")
                elif mode == "screenshots":
                    key = getattr(self, "_screenshots_card_size", "medium")
                else:
                    key = getattr(self, "_clips_card_size", "big")
                self.set_card_size(key, persist=False)

            QTimer.singleShot(0, _restore_active_card_size)

            if not hasattr(self, "_sort_index_by_panel"):
                self._sort_index_by_panel = {}
            for key, field, default in (
                ("clips", "clips_sort_index", 0),
                ("rendered", "rendered_sort_index", 0),
                ("screenshots", "screenshots_sort_index", 8),
            ):
                raw = state.get(field)
                try:
                    self._sort_index_by_panel[key] = int(raw) if raw is not None else default
                except (TypeError, ValueError):
                    self._sort_index_by_panel[key] = default

            # Startup always seeds Clips — drop it when the user closed every tab
            # (or closed Clips while leaving others open).
            if not wants_clips and "clips" in getattr(self, "_library_tabs", {}):
                tab = self._library_tabs.pop("clips")
                self.library_tabs_host.removeWidget(tab)
                tab.deleteLater()
                self._sync_library_add_button()

            if not getattr(self, "_library_tabs", {}):
                self._apply_empty_library_chrome()
            else:
                saved_order = state.get("library_tab_order")
                if isinstance(saved_order, list):
                    self._apply_library_tab_order(
                        [str(m) for m in saved_order if isinstance(m, str)]
                    )
                mode = state.get("library_panel_mode", "clips") or ""
                try:
                    from steempeg.ui.settings_prefs import load_remember_library_tab

                    settings = {}
                    if hasattr(self, "load_user_settings"):
                        settings = self.load_user_settings() or {}
                    if not load_remember_library_tab(settings):
                        mode = (
                            "clips"
                            if "clips" in self._library_tabs
                            else next(iter(self._library_tabs))
                        )
                except Exception:
                    pass
                if mode in getattr(self, "_library_tabs", {}):
                    self.open_library_panel(mode)
                else:
                    # Saved mode missing — pick any open tab.
                    self.open_library_panel(next(iter(self._library_tabs)))

            QTimer.singleShot(
                0,
                lambda s=dict(state): self._restore_library_selections(s),
            )
            self._library_ui_restored = True
        finally:
            self._restoring_library_state = False

    def _restore_library_selections(self, state: dict):
        """Restore rendered-tab highlight only — clips start clean until the user picks one."""
        if self._library_chrome_is_empty():
            if hasattr(self, "_sync_library_mode_chrome"):
                self._sync_library_mode_chrome()
            return
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()
        self._saved_clips_selection_path = ""
        if hasattr(self, "_preview_clip_path"):
            self._preview_clip_path = None

        preview_kind = state.get("preview_kind") or ""
        preview_path = (state.get("preview_path") or "").strip()
        mode = state.get("library_panel_mode", "clips") or ""

        if preview_kind == "rendered" and preview_path and os.path.isfile(preview_path):
            self._select_rendered_path(preview_path, play=False)
        elif mode == "rendered":
            rendered_path = (state.get("rendered_selected_path") or "").strip()
            if rendered_path:
                self._select_rendered_path(rendered_path, play=False)

        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()

    def _is_valid_clip_path(self, clip_path: str) -> bool:
        if not clip_path or not os.path.isdir(clip_path):
            return False
        norm = os.path.normpath(clip_path)
        if os.path.basename(norm).lower() in ("gamerecordings", "clips", "video"):
            return False
        for root in getattr(self, "clips_folders", []):
            if root and norm == os.path.normpath(root):
                return False
        if hasattr(self, "_is_steam_clip_container_folder") and self._is_steam_clip_container_folder(clip_path):
            return False
        if hasattr(self, "_is_clip_library_root") and self._is_clip_library_root(clip_path):
            return False
        return self._looks_like_single_clip_folder(clip_path)

    def _select_clip_path(self, clip_path: str, *, play: bool) -> bool:
        if not self._is_valid_clip_path(clip_path):
            return False
        if hasattr(self, "_clear_rendered_selection_visual"):
            self._clear_rendered_selection_visual()
        self._saved_rendered_selection_path = ""
        if not self._highlight_clip_path(clip_path):
            return False
        if play and hasattr(self, "update_quality_options"):
            self.update_quality_options()
        return True

    def _select_rendered_path(self, file_path: str, *, play: bool) -> bool:
        if not file_path or not hasattr(self, "table_rendered"):
            return False
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()
        self._saved_clips_selection_path = ""
        if not self._highlight_rendered_path(file_path):
            return False
        if play:
            self.update_rendered_selection()
        return True

    def register_new_rendered_output(self, file_path: str) -> bool:
        """Insert one freshly exported file into Rendered videos without a full rescan."""
        if not file_path or not os.path.isfile(file_path):
            return False
        self._ensure_rendered_widgets()
        norm = os.path.normcase(os.path.normpath(file_path))
        for row in range(self.table_rendered.rowCount()):
            cell = self.table_rendered.item(row, 0)
            if not cell:
                continue
            row_path = cell.data(Qt.ItemDataRole.UserRole)
            if row_path and os.path.normcase(os.path.normpath(row_path)) == norm:
                return True

        from steempeg.library.rendered_scan import RENDERED_ALL_EXTS, scan_single_rendered_file

        ext = os.path.splitext(file_path)[1].lower()
        if ext not in RENDERED_ALL_EXTS:
            return False

        try:
            stat = os.stat(file_path)
        except OSError:
            return False

        icons_cache = self._seed_rendered_icons_cache() if hasattr(self, "_seed_rendered_icons_cache") else {}
        scanned = scan_single_rendered_file(
            file_path,
            stat.st_mtime,
            stat.st_size,
            ext,
            meta_index={},
            cache_dir=self.cache_dir,
            game_names_cache=self.game_names_cache,
            icons_cache=icons_cache,
            friendly_repeats=self._friendly_repeat_render_titles(),
        )
        table_row = self._insert_rendered_file_row(scanned)
        if table_row >= 0:
            self._append_rendered_grid_card_for_row(table_row)
            rows = getattr(self, "_library_rendered_rows", None)
            if isinstance(rows, list):
                rows.append(scanned)
            # Append lands at the bottom — re-apply current sort so Newest/Default
            # put the fresh export at the top (same as a full scan).
            if hasattr(self, "_sort_applied_by_panel"):
                self._sort_applied_by_panel.pop("rendered", None)
            if hasattr(self, "apply_rendered_sorting"):
                self.apply_rendered_sorting()
            if hasattr(self, "_persist_rendered_library_snapshot"):
                QTimer.singleShot(1500, self._persist_rendered_library_snapshot)
        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if table_row >= 0 and scanned.needs_poster and hasattr(self, "_schedule_rendered_poster_backfill"):
            self._schedule_rendered_poster_backfill()
        return table_row >= 0

    def open_in_rendered_videos(self, file_path: str, *, play: bool = True) -> bool:
        """Switch to Rendered videos, select the file, and optionally start preview."""
        if not file_path or not os.path.isfile(file_path):
            return False
        self.open_library_panel("rendered")
        if self._select_rendered_path(file_path, play=play):
            return True
        if hasattr(self, "register_new_rendered_output"):
            if self.register_new_rendered_output(file_path):
                return self._select_rendered_path(file_path, play=play)
        from steempeg.ui.message_dialog import steempeg_warning

        steempeg_warning(
            self.ui,
            "Rendered videos",
            "This file is not in the library scan folders.\n\n"
            "Check that it still exists and that your export folder in render settings "
            "matches where the file was saved.",
        )
        return False

    def open_source_clip(
        self,
        clip_path: str,
        *,
        play: bool = True,
        seek_sec: float | None = None,
    ) -> bool:
        """Switch to Clips Manager and select the original Steam clip folder.

        ``seek_sec`` — optional playhead offset after the clip finishes loading
        (screenshot → related clip). ``None`` / non-positive → open at start.
        """
        from steempeg.ui.message_dialog import steempeg_warning

        if not clip_path or not self._is_valid_clip_path(clip_path):
            steempeg_warning(
                self.ui,
                "Source clip",
                "The original clip folder was not found.\n\n"
                "It may have been moved or deleted from your library folders.",
            )
            return False

        # Light tab flip — skip grid relayout / sort / selection restore thrash.
        self._show_clips_panel_for_source_jump()

        # Already on this clip: seek in place (fixes lag + second-open EOF snap).
        if (
            play
            and seek_sec is not None
            and float(seek_sec) > 0
            and hasattr(self, "_is_clip_actively_previewing")
            and self._is_clip_actively_previewing(clip_path)
        ):
            if hasattr(self, "_clear_rendered_selection_visual"):
                self._clear_rendered_selection_visual()
            self._saved_rendered_selection_path = ""
            self._highlight_clip_path(clip_path)
            if hasattr(self, "_seek_active_clip_to_sec"):
                self._seek_active_clip_to_sec(float(seek_sec))
            if hasattr(self, "_persist_library_ui_state"):
                self._persist_library_ui_state()
            return True

        # Stash before select — update_quality_options opens the clip synchronously.
        if hasattr(self, "_stash_pending_open_seek"):
            self._stash_pending_open_seek(clip_path, seek_sec)
        elif seek_sec is not None and float(seek_sec) > 0:
            key = (
                self._norm_clip_path_key(clip_path)
                if hasattr(self, "_norm_clip_path_key")
                else os.path.normcase(os.path.normpath(clip_path))
            )
            self._pending_open_seek = (key, float(seek_sec))
        else:
            self._pending_open_seek = None
        if self._select_clip_path(clip_path, play=play):
            if hasattr(self, "_persist_library_ui_state"):
                self._persist_library_ui_state()
            return True
        self._pending_open_seek = None
        if hasattr(self, "_open_seek_timer_armed"):
            self._open_seek_timer_armed = False
        steempeg_warning(
            self.ui,
            "Source clip",
            "Could not select this clip in the library.\n\n"
            "Make sure its folder is still in your Clips Manager scan list.",
        )
        return False

    def _show_clips_panel_for_source_jump(self) -> None:
        """Switch to Clips without grid relayout, sort, or selection restore.

        Open related clip already knows the target path — a full ``set_library_panel``
        freezes the UI on large libraries (doItemsLayout + restore + sort) before
        play/seek even starts.
        """
        self._ensure_library_tab("clips")
        if getattr(self, "_library_panel_mode", None) == "":
            self._set_library_chrome_controls_visible(True)
        old_mode = getattr(self, "_library_panel_mode", "clips")
        if old_mode == "clips":
            return
        if old_mode in self._library_tabs:
            self._stash_library_tab_selection(old_mode)
            self._stash_sort_for_panel(old_mode)
        self._library_panel_mode = "clips"
        for key, tab in self._library_tabs.items():
            tab.set_active(key == "clips")
        if hasattr(self, "library_stack"):
            self.library_stack.setCurrentIndex(self._library_stack_index_for("clips"))
        self._clear_rendered_selection_visual()
        self._clear_screenshots_selection_visual()
        # Keep existing list/grid visibility — do not call set_view_mode (relayout).
        self._sync_library_view_toggle_for_mode()
        self._sync_sort_combo_for_panel()
        self._restore_sort_for_panel("clips")
        self._update_library_count_label()
        self._sync_library_mode_chrome()
        self._sync_library_footer_for_mode()
        if hasattr(self, "update_final_setup"):
            self.update_final_setup()
            if hasattr(self, "_update_start_button_label"):
                self._update_start_button_label()

    def _show_rendered_panel_for_source_jump(self) -> None:
        """Switch to Rendered videos without clearing filters or interrupting playback."""
        self._ensure_library_tab("rendered")
        if getattr(self, "_library_panel_mode", None) == "":
            self._set_library_chrome_controls_visible(True)
        old_mode = getattr(self, "_library_panel_mode", "clips")
        if old_mode == "rendered":
            return
        if old_mode in self._library_tabs:
            self._stash_library_tab_selection(old_mode)
            self._stash_sort_for_panel(old_mode)
        self._library_panel_mode = "rendered"
        for key, tab in self._library_tabs.items():
            tab.set_active(key == "rendered")
        if hasattr(self, "library_stack"):
            self.library_stack.setCurrentIndex(self._library_stack_index_for("rendered"))
        self._ensure_rendered_widgets()
        self._sync_library_view_toggle_for_mode()
        self._sync_sort_combo_for_panel()
        self._restore_sort_for_panel("rendered")
        self._update_library_count_label()
        self._sync_library_mode_chrome()
        self._sync_library_footer_for_mode()
        if hasattr(self, "update_final_setup"):
            self.update_final_setup()
            if hasattr(self, "_update_start_button_label"):
                self._update_start_button_label()
        self._sync_library_selection_jumps()

    def _sync_library_selection_jumps(self, *, theme: bool = False, scale=None) -> None:
        """Refresh installed scrollbar beacons and floating jump buttons."""
        ui = getattr(self, "ui", None)
        views = (
            getattr(self, "grid_clips", None),
            getattr(ui, "table_clips", None) if ui is not None else None,
            getattr(self, "grid_rendered", None),
            getattr(self, "table_rendered", None),
        )
        for view in views:
            ctl = getattr(view, "_selection_jump_ctl", None) if view is not None else None
            if ctl is None:
                continue
            if scale is not None and hasattr(ctl, "apply_scale"):
                ctl.apply_scale(scale)
            if theme and hasattr(ctl, "refresh_theme"):
                ctl.refresh_theme()
            if hasattr(ctl, "schedule_sync"):
                ctl.schedule_sync()

    def wrap_library_views_in_stack(self, views_layout: QVBoxLayout):
        """Move clips table/grid into page 0 of a stacked widget."""
        self.clips_page = QWidget()
        self.clips_page.setStyleSheet("background: transparent;")
        clips_layout = QVBoxLayout(self.clips_page)
        clips_layout.setContentsMargins(0, 0, 0, 0)
        clips_layout.setSpacing(0)
        views_layout.removeWidget(self.ui.table_clips)
        views_layout.removeWidget(self.grid_clips)
        clips_layout.addWidget(self.ui.table_clips)
        clips_layout.addWidget(self.grid_clips)
        self.library_stack = QStackedWidget()
        self.library_stack.setStyleSheet("QStackedWidget { background: transparent; border: none; }")
        self.library_stack.addWidget(self.clips_page)
        views_layout.addWidget(self.library_stack)

    def _ensure_rendered_widgets(self):
        if hasattr(self, "table_rendered"):
            return

        self.rendered_page = QWidget()
        self.rendered_page.setStyleSheet("background: transparent;")
        rendered_layout = QVBoxLayout(self.rendered_page)
        rendered_layout.setContentsMargins(0, 0, 0, 0)
        rendered_layout.setSpacing(0)

        self.table_rendered = QTableWidget()
        self.table_rendered.setColumnCount(4)
        self.table_rendered.setHorizontalHeaderLabels(["Game Name", "Type", "Date", "Size"])
        self.table_rendered.setShowGrid(False)
        self.table_rendered.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table_rendered.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table_rendered.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table_rendered.verticalHeader().setVisible(False)
        self.table_rendered.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_rendered.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_rendered.setWordWrap(False)
        self.table_rendered.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table_rendered.setFrameShape(QFrame.Shape.NoFrame)
        self.table_rendered.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table_rendered.verticalHeader().setDefaultSectionSize(46)
        self.table_rendered.setIconSize(QSize(26, 26))
        self.table_rendered.setFont(tok.ui_qfont(10, weight=QFont.Weight.DemiBold))
        header = self.table_rendered.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table_rendered.setColumnWidth(1, 100)
        self.table_rendered.setColumnWidth(2, 160)
        self.table_rendered.setColumnWidth(3, 100)
        self.table_rendered.setStyleSheet(library_table_stylesheet())
        install_library_vertical_scrollbar(self.table_rendered)

        from steempeg.ui.library.selection_jump import install_selection_jump_controller

        def _rendered_busy() -> bool:
            return bool(
                getattr(self, "_rendered_scan_active", False)
                and not getattr(self, "_rendered_scan_append_new_only", False)
            )

        install_selection_jump_controller(
            self.table_rendered,
            item_label="video",
            is_busy_fn=_rendered_busy,
        )

        self.grid_rendered = QListWidget()
        self.grid_rendered.setViewMode(QListWidget.ViewMode.IconMode)
        self.grid_rendered.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.grid_rendered.setSpacing(15)
        self.grid_rendered.setUniformItemSizes(True)
        self.grid_rendered.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid_rendered.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.grid_rendered.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.grid_rendered.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.grid_rendered.setMovement(QListWidget.Movement.Static)
        self.grid_rendered.setStyleSheet(library_grid_stylesheet())
        install_library_vertical_scrollbar(self.grid_rendered)

        def _materialize_rendered_target(item) -> None:
            if hasattr(self, "_materialize_rendered_grid_item"):
                self._materialize_rendered_grid_item(item)
            if hasattr(self, "_schedule_rendered_viewport_refresh"):
                self._schedule_rendered_viewport_refresh(0)

        install_selection_jump_controller(
            self.grid_rendered,
            item_label="video",
            on_jump_materialize=_materialize_rendered_target,
            is_busy_fn=_rendered_busy,
        )

        self.table_rendered.itemSelectionChanged.connect(self.update_rendered_selection)
        self.table_rendered.itemSelectionChanged.connect(self._sync_rendered_grid_from_table)
        self.grid_rendered.itemSelectionChanged.connect(self._on_rendered_grid_selection_changed)

        self.grid_rendered.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid_rendered.viewport().installEventFilter(self)
        self.table_rendered.viewport().installEventFilter(self)
        self.grid_rendered.installEventFilter(self)
        self.table_rendered.installEventFilter(self)
        self._ensure_rendered_viewport_lazy_hooks()

        rendered_layout.addWidget(self.table_rendered)
        rendered_layout.addWidget(self.grid_rendered)
        self.library_stack.addWidget(self.rendered_page)

        self.table_rendered.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid_rendered.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def set_view_mode(self, mode):
        if self._library_chrome_is_empty() or getattr(self, "_library_panel_mode", "") == "":
            return
        if mode == "list":
            from steempeg.ui.settings_prefs import load_library_allow_list_view

            allow = False
            try:
                allow = load_library_allow_list_view(self.load_user_settings() or {})
            except Exception:
                allow = False
            if not allow:
                mode = "grid"
        panel = getattr(self, "_library_panel_mode", "clips")
        if panel == "screenshots":
            self._screenshots_view_mode = mode
            self._apply_screenshots_view_mode(relayout=True)
            self._schedule_persist_library_ui_state()
            return
        if panel == "rendered":
            self._rendered_view_mode = mode
            self._apply_rendered_view_mode(relayout=True)
            self._schedule_persist_library_ui_state()
            return
        self._clips_view_mode = mode
        self.apply_clips_view_mode(mode, relayout=True)
        self._schedule_persist_library_ui_state()

    def set_card_size(self, size: str, *, persist: bool = True) -> None:
        """Apply Big/Medium/Small to the active library panel grid."""
        from steempeg.ui.library.card_sizes import normalize_card_size
        from steempeg.ui.library.controller import LibraryMixin

        key = normalize_card_size(size)
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode == "screenshots":
            if getattr(self, "_screenshots_card_size", None) == key:
                chrome = getattr(self, "card_size_chrome", None) or getattr(
                    self, "view_mode_chrome", None
                )
                if chrome is not None and hasattr(chrome, "set_size"):
                    chrome.set_size(key, emit=False)
                return
            self._screenshots_card_size = key
            self._apply_screenshots_card_size()
        elif mode == "rendered":
            if getattr(self, "_rendered_card_size", None) == key:
                chrome = getattr(self, "card_size_chrome", None) or getattr(
                    self, "view_mode_chrome", None
                )
                if chrome is not None and hasattr(chrome, "set_size"):
                    chrome.set_size(key, emit=False)
                return
            self._rendered_card_size = key
            self._apply_rendered_card_size()
        else:
            if getattr(self, "_clips_card_size", None) == key:
                chrome = getattr(self, "card_size_chrome", None) or getattr(
                    self, "view_mode_chrome", None
                )
                if chrome is not None and hasattr(chrome, "set_size"):
                    chrome.set_size(key, emit=False)
                return
            self._clips_card_size = key
            LibraryMixin.apply_clips_card_size(self)
        chrome = getattr(self, "card_size_chrome", None) or getattr(
            self, "view_mode_chrome", None
        )
        if chrome is not None and hasattr(chrome, "set_size"):
            chrome.set_size(key, emit=False)
        if persist:
            self._schedule_persist_library_ui_state()

    def _apply_screenshots_card_size(self) -> None:
        """Re-grid Screenshots photos for the current ``_screenshots_card_size``."""
        from steempeg.ui.library.card_sizes import (
            screenshot_card_size_spec,
            screenshot_cell_size,
            screenshot_grid_size,
        )

        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return
        size = getattr(self, "_screenshots_card_size", "medium")
        spec = screenshot_card_size_spec(size)
        cell = screenshot_cell_size(size)
        grid.setSpacing(spec.spacing)
        grid.setGridSize(screenshot_grid_size(size))
        live = getattr(self, "_screenshot_live_paths", None)
        if isinstance(live, set):
            live.clear()
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            item.setSizeHint(cell)
            w = grid.itemWidget(item)
            if w is not None:
                grid.removeItemWidget(item)
                w.deleteLater()
        self._screenshots_last_reflow_w = None
        if hasattr(self, "_schedule_screenshots_grid_reflow"):
            self._schedule_screenshots_grid_reflow(0)
        elif hasattr(self, "_schedule_screenshots_viewport_refresh"):
            self._schedule_screenshots_viewport_refresh(0)
        grid.doItemsLayout()
        QTimer.singleShot(0, self._sync_library_scrollbars)

    def _apply_rendered_card_size(self) -> None:
        from steempeg.ui.library.card_sizes import card_cell_size, card_grid_size, card_size_spec

        grid = getattr(self, "grid_rendered", None)
        if grid is None:
            return
        size = getattr(self, "_rendered_card_size", "big")
        spec = card_size_spec(size)
        grid.setSpacing(spec.spacing)
        grid.setGridSize(card_grid_size(size))
        # Force rematerialize so ClipCards rebuild at the new footprint.
        if hasattr(self, "_rendered_live_paths"):
            try:
                self._rendered_live_paths.clear()
            except Exception:
                pass
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            item.setSizeHint(card_cell_size(size))
            w = grid.itemWidget(item)
            if w is not None:
                grid.removeItemWidget(item)
                w.deleteLater()
        # Rebuild cards from the table rows at the new footprint.
        if hasattr(self, "build_rendered_grid"):
            self.build_rendered_grid()
        grid.doItemsLayout()
        QTimer.singleShot(0, self._sync_library_scrollbars)

    def _sync_library_view_toggle_for_mode(self) -> None:
        """Screenshots: size-only. Clips/Rendered: Size + optional List."""
        if self._library_chrome_is_empty() or getattr(self, "_library_panel_mode", "") == "":
            return
        mode = getattr(self, "_library_panel_mode", "clips")
        chrome = getattr(self, "card_size_chrome", None) or getattr(
            self, "view_mode_chrome", None
        )
        from steempeg.ui.settings_prefs import load_library_allow_list_view

        allow_list = False
        try:
            allow_list = load_library_allow_list_view(self.load_user_settings() or {})
        except Exception:
            allow_list = False
        # Choose a Clip (Portable): Size yes, List never — grid picker only.
        if getattr(self, "_portable_clip_picker_open", False):
            allow_list = False

        if chrome is not None:
            # Screenshots List is opt-in via the same Settings toggle as Clips/Rendered.
            portable_picker = bool(getattr(self, "_portable_clip_picker_open", False))
            if hasattr(chrome, "set_grid_only"):
                chrome.set_grid_only(portable_picker)
            if hasattr(chrome, "set_allow_list"):
                chrome.set_allow_list(allow_list and not portable_picker)
            if mode == "screenshots":
                if hasattr(chrome, "set_size"):
                    chrome.set_size(
                        getattr(self, "_screenshots_card_size", "medium"), emit=False
                    )
                if hasattr(chrome, "set_mode"):
                    chrome.set_mode(
                        getattr(self, "_screenshots_view_mode", "grid"), emit=False
                    )
            elif mode == "rendered":
                if hasattr(chrome, "set_size"):
                    chrome.set_size(
                        getattr(self, "_rendered_card_size", "big"), emit=False
                    )
                if hasattr(chrome, "set_mode"):
                    chrome.set_mode(
                        getattr(self, "_rendered_view_mode", "grid"), emit=False
                    )
            else:
                if hasattr(chrome, "set_size"):
                    chrome.set_size(getattr(self, "_clips_card_size", "big"), emit=False)
                if hasattr(chrome, "set_mode"):
                    chrome.set_mode(
                        getattr(self, "_clips_view_mode", "grid"), emit=False
                    )
            self.toggle_style_active = getattr(
                chrome, "toggle_style_active", self.toggle_style_active
            )
            self.toggle_style_inactive = getattr(
                chrome, "toggle_style_inactive", self.toggle_style_inactive
            )
            return
        list_btn = getattr(self, "btn_view_list", None)
        grid_btn = getattr(self, "btn_view_grid", None)
        if list_btn is None or grid_btn is None:
            return
        from steempeg.ui.ui_theme import set_stylesheet_if_changed

        if not allow_list:
            list_btn.hide()
            grid_btn.show()
            set_stylesheet_if_changed(grid_btn, self.toggle_style_active)
            set_stylesheet_if_changed(list_btn, self.toggle_style_inactive)
            return
        list_btn.show()
        grid_btn.show()
        if mode == "screenshots":
            current = getattr(self, "_screenshots_view_mode", "grid")
            if current == "list":
                set_stylesheet_if_changed(list_btn, self.toggle_style_active)
                set_stylesheet_if_changed(grid_btn, self.toggle_style_inactive)
            else:
                set_stylesheet_if_changed(grid_btn, self.toggle_style_active)
                set_stylesheet_if_changed(list_btn, self.toggle_style_inactive)
        elif mode == "rendered":
            self._apply_rendered_view_mode()
        else:
            current = getattr(self, "_clips_view_mode", "grid")
            if current == "list":
                set_stylesheet_if_changed(list_btn, self.toggle_style_active)
                set_stylesheet_if_changed(grid_btn, self.toggle_style_inactive)
            else:
                set_stylesheet_if_changed(grid_btn, self.toggle_style_active)
                set_stylesheet_if_changed(list_btn, self.toggle_style_inactive)

    def apply_sorting(self):
        if self._library_chrome_is_empty() or getattr(self, "_library_panel_mode", "") == "":
            return
        self._remember_current_panel_sort()
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode == "rendered":
            self.apply_rendered_sorting()
            self._persist_library_ui_state()
            return
        if mode == "screenshots":
            self.apply_screenshots_sorting()
            if not hasattr(self, "_sort_applied_by_panel"):
                self._sort_applied_by_panel = {}
            if hasattr(self, "combo_sort"):
                self._sort_applied_by_panel["screenshots"] = (
                    self._screenshots_global_sort_index()
                )
            menu = getattr(self, "screenshots_filter_menu", None)
            if menu is not None and menu.isVisible() and hasattr(menu, "gather_statistics"):
                menu.gather_statistics(self)
            self._persist_library_ui_state()
            return
        self.apply_clips_sorting()
        if not hasattr(self, "_sort_applied_by_panel"):
            self._sort_applied_by_panel = {}
        if hasattr(self, "combo_sort"):
            self._sort_applied_by_panel["clips"] = int(self.combo_sort.currentIndex())
        self._persist_library_ui_state()

    def show_filter_menu(self):
        if self._library_chrome_is_empty() or getattr(self, "_library_panel_mode", "") == "":
            return
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode == "rendered":
            self.show_rendered_filter_menu()
            return
        if mode == "screenshots":
            self.show_screenshots_filter_menu()
            return
        self.show_clips_filter_menu()

    def refresh_library(self):
        """Main Refresh button: light refresh across loaded library tabs."""
        self.light_refresh_all_libraries()
