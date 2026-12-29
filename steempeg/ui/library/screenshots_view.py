"""Screenshots shelf UI: table/grid views, viewport-lazy reflow, thumbs, identity matching, selection, context menus."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
from datetime import datetime
from PySide6.QtCore import Qt, QPoint, QSize, QTimer
from PySide6.QtGui import QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QFrame,
)
from steempeg.core import games as _games_mod
from steempeg.core.games import game_icon_cache_path
from steempeg.infra.locale_time import to_display_datetime
from steempeg.library.rendered_scan import _format_file_size
from steempeg.library.screenshots_library_cache import screenshot_thumb_path_nostat
from steempeg.ui.library.screenshot_photo import ScreenshotPhoto
from steempeg.ui.message_dialog import steempeg_information, steempeg_question
from steempeg.ui.library.rendered_constants import (
    _GENERIC_SCREENSHOT_GAMES,
    _SCREENSHOT_EXTS,
    _SHOT_APP_ID_ROLE,
    _SHOT_GAME_ROLE,
    _SHOT_KEEP_OVERSCAN_BOTTOM_PX,
    _SHOT_KEEP_OVERSCAN_TOP_PX,
    _SHOT_MAX_LIVE_WIDGETS,
    _SHOT_MTIME_ROLE,
    _SHOT_SCROLL_IDLE_MS,
    _SHOT_SOURCE_ROLE,
    _SHOT_THUMB_ROLE,
    _SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX,
    _SHOT_VIEWPORT_OVERSCAN_TOP_PX,
    _normalize_screenshot_game_key,
    _parse_screenshot_game_name,
    match_screenshot_game_in_cache,
)


class ScreenshotsViewMixin:
    """Mixin slice extracted from ``steempeg.ui.library.rendered_library.RenderedLibraryMixin``."""

    def _ensure_screenshots_widgets(self):
        if hasattr(self, "grid_screenshots"):
            return

        self.screenshots_page = QWidget()
        self.screenshots_page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(self.screenshots_page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        from steempeg.ui.library.library_styles import (
            LIBRARY_SCROLLBAR_VERTICAL,
            install_library_vertical_scrollbar,
            library_table_stylesheet,
        )

        self.table_screenshots = QTableWidget()
        self.table_screenshots.setColumnCount(4)
        self.table_screenshots.setHorizontalHeaderLabels(
            ["Game Name", "Source", "Date", "Size"]
        )
        self.table_screenshots.setShowGrid(False)
        self.table_screenshots.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table_screenshots.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.table_screenshots.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        self.table_screenshots.verticalHeader().setVisible(False)
        self.table_screenshots.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_screenshots.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table_screenshots.setWordWrap(False)
        self.table_screenshots.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table_screenshots.setFrameShape(QFrame.Shape.NoFrame)
        self.table_screenshots.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.table_screenshots.verticalHeader().setDefaultSectionSize(46)
        self.table_screenshots.setIconSize(QSize(26, 26))
        self.table_screenshots.setFont(tok.ui_qfont(10, weight=QFont.Weight.DemiBold))
        header = self.table_screenshots.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionsClickable(False)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.table_screenshots.setColumnWidth(1, 100)
        self.table_screenshots.setColumnWidth(2, 160)
        self.table_screenshots.setColumnWidth(3, 100)
        self.table_screenshots.setStyleSheet(library_table_stylesheet())
        install_library_vertical_scrollbar(self.table_screenshots)
        self.table_screenshots.hide()

        self.grid_screenshots = QListWidget()
        self.grid_screenshots.setViewMode(QListWidget.ViewMode.IconMode)
        self.grid_screenshots.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.grid_screenshots.setWrapping(True)
        from steempeg.ui.library.card_sizes import (
            screenshot_card_size_spec,
            screenshot_grid_size,
        )

        _ss_spec = screenshot_card_size_spec(
            getattr(self, "_screenshots_card_size", "medium")
        )
        self.grid_screenshots.setSpacing(_ss_spec.spacing)
        self.grid_screenshots.setGridSize(
            screenshot_grid_size(getattr(self, "_screenshots_card_size", "medium"))
        )
        self.grid_screenshots.setUniformItemSizes(True)
        # Extended multi-select for paint-drag; keep rubber-band ghost off
        # (SelectionRectVisible False + viewport MouseMove swallow in lifecycle).
        self.grid_screenshots.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid_screenshots.setSelectionRectVisible(False)
        self.grid_screenshots.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.grid_screenshots.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.grid_screenshots.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.grid_screenshots.setMovement(QListWidget.Movement.Static)
        self.grid_screenshots.setDragEnabled(False)

        # Transparent cells — ScreenshotPhoto draws the framed image itself.
        self.grid_screenshots.setStyleSheet(
            """
            QListWidget { background: transparent; border: none; outline: none; }
            QListWidget::item {
                background: transparent;
                border: none;
                padding: 0px;
                margin: 0px;
            }
            QListWidget::item:selected { background: transparent; }
            QListWidget::item:focus { outline: none; }
            """
            + LIBRARY_SCROLLBAR_VERTICAL
        )
        install_library_vertical_scrollbar(self.grid_screenshots)
        # Start hidden; sync_screenshots_vertical_scrollbar switches to AlwaysOn
        # once content overflows (stable wrap width — no AsNeeded 3→2 sticky).
        self.grid_screenshots.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table_screenshots.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.grid_screenshots.itemSelectionChanged.connect(
            self._on_screenshots_grid_selection_changed
        )
        self.table_screenshots.itemSelectionChanged.connect(
            self._on_screenshots_table_selection_changed
        )
        self.table_screenshots.itemDoubleClicked.connect(
            self._on_screenshots_table_activated
        )
        self.grid_screenshots.viewport().installEventFilter(self)
        self.grid_screenshots.installEventFilter(self)
        self.table_screenshots.viewport().installEventFilter(self)
        self.table_screenshots.installEventFilter(self)
        self.table_screenshots.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.table_screenshots.customContextMenuRequested.connect(
            self.show_screenshots_table_context_menu
        )
        self._screenshots_grid_anchor_index = -1
        self._screenshots_grid_select_in_progress = False
        self._screenshots_table_select_in_progress = False
        self._last_opened_screenshot_path = ""
        self._screenshot_live_paths = set()
        self._screenshots_scroll_active = False
        idle = QTimer(self.grid_screenshots)
        idle.setSingleShot(True)
        idle.setInterval(_SHOT_SCROLL_IDLE_MS)
        idle.timeout.connect(self._screenshots_on_scroll_idle)
        self._screenshots_viewport_timer = idle
        bar = self.grid_screenshots.verticalScrollBar()
        if bar is not None:
            bar.valueChanged.connect(self._on_screenshots_scroll)

        lay.addWidget(self.table_screenshots)
        lay.addWidget(self.grid_screenshots)
        if hasattr(self, "library_stack"):
            self.library_stack.addWidget(self.screenshots_page)
        self._apply_screenshots_view_mode(relayout=False)

    def _clear_screenshots_selection_visual(self) -> None:
        grid = getattr(self, "grid_screenshots", None)
        if grid is not None:
            grid.blockSignals(True)
            grid.clearSelection()
            grid.setCurrentItem(None)
            grid.blockSignals(False)
            self._sync_screenshot_photo_visuals()
        table = getattr(self, "table_screenshots", None)
        if table is not None:
            table.blockSignals(True)
            table.clearSelection()
            table.setCurrentCell(-1, -1)
            table.blockSignals(False)

    def _apply_screenshots_view_mode(self, *, relayout: bool = True) -> None:
        mode = getattr(self, "_screenshots_view_mode", "grid")
        grid = getattr(self, "grid_screenshots", None)
        table = getattr(self, "table_screenshots", None)
        if grid is None or table is None:
            return
        if mode == "list":
            grid.hide()
            table.show()
            if table.rowCount() != grid.count():
                self._rebuild_screenshots_table_from_grid()
        else:
            table.hide()
            grid.show()
            if relayout:
                try:
                    grid.doItemsLayout()
                except Exception:
                    pass
                if hasattr(self, "_schedule_screenshots_viewport_refresh"):
                    self._schedule_screenshots_viewport_refresh(0)

        chrome = getattr(self, "card_size_chrome", None) or getattr(
            self, "view_mode_chrome", None
        )
        if chrome is not None and hasattr(chrome, "set_mode"):
            chrome.set_mode(mode, emit=False)
        QTimer.singleShot(0, self._sync_library_scrollbars)

    def _fill_screenshots_table_row(
        self,
        row: int,
        *,
        path: str,
        game: str,
        source: str,
        mtime: float,
        app_id: str = "",
        hidden: bool = False,
    ) -> None:
        table = getattr(self, "table_screenshots", None)
        if table is None:
            return
        source_key = (source or "steempeg").strip().lower() or "steempeg"
        source_label = "Steam" if source_key == "steam" else "Steempeg"
        label = (game or "").strip() or _parse_screenshot_game_name(path) or "Unknown"

        list_icon = QIcon()
        resolved_id = self._screenshot_app_id_for_game_label(
            label, app_id=app_id, source=source_key
        )
        if resolved_id:
            icon_path = self._screenshot_icon_path_for_app_id(resolved_id)
            if icon_path and os.path.isfile(icon_path):
                try:
                    from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon

                    pix = QPixmap(icon_path)
                    if not pix.isNull():
                        list_icon = shaped_game_icon(pix, ICON_SHAPE_CIRCLE)
                except Exception:
                    list_icon = QIcon(icon_path)

        name_item = QTableWidgetItem(list_icon, f"   {label}")
        name_item.setData(Qt.ItemDataRole.UserRole, path)
        name_item.setData(_SHOT_GAME_ROLE, label)
        name_item.setData(_SHOT_SOURCE_ROLE, source_key)
        name_item.setData(_SHOT_APP_ID_ROLE, str(app_id or ""))
        name_item.setData(_SHOT_MTIME_ROLE, float(mtime or 0.0))
        name_item.setToolTip(path)
        table.setItem(row, 0, name_item)

        src_item = QTableWidgetItem(source_label)
        src_item.setTextAlignment(
            Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter
        )
        table.setItem(row, 1, src_item)

        when_date = ""
        when_time = ""
        if mtime:
            try:
                dt = to_display_datetime(datetime.fromtimestamp(float(mtime)))
                when_date = dt.strftime("%d %b %Y")
                when_time = dt.strftime("%I:%M %p").lstrip("0")
            except (OSError, OverflowError, ValueError, TypeError):
                pass
        date_item = QTableWidgetItem(
            f"{when_date}\n{when_time}".strip() if when_date or when_time else ""
        )
        date_item.setTextAlignment(
            Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter
        )
        date_item.setData(Qt.ItemDataRole.UserRole, float(mtime or 0.0))
        table.setItem(row, 2, date_item)

        size_str = ""
        try:
            size_str = _format_file_size(int(os.path.getsize(path)))
        except OSError:
            size_str = ""
        size_item = QTableWidgetItem(size_str)
        size_item.setTextAlignment(
            Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter
        )
        table.setItem(row, 3, size_item)
        table.setRowHidden(row, bool(hidden))

    def _append_screenshots_table_row_from_grid_item(self, item: QListWidgetItem) -> None:
        table = getattr(self, "table_screenshots", None)
        if table is None or item is None:
            return
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not path:
            return
        try:
            mtime = float(item.data(_SHOT_MTIME_ROLE) or 0.0)
        except (TypeError, ValueError):
            mtime = 0.0
        row = table.rowCount()
        table.insertRow(row)
        self._fill_screenshots_table_row(
            row,
            path=path,
            game=str(item.data(_SHOT_GAME_ROLE) or ""),
            source=str(item.data(_SHOT_SOURCE_ROLE) or "steempeg"),
            mtime=mtime,
            app_id=str(item.data(_SHOT_APP_ID_ROLE) or ""),
            hidden=item.isHidden(),
        )

    def _rebuild_screenshots_table_from_grid(self) -> None:
        table = getattr(self, "table_screenshots", None)
        grid = getattr(self, "grid_screenshots", None)
        if table is None or grid is None:
            return
        table.setUpdatesEnabled(False)
        table.blockSignals(True)
        try:
            table.setRowCount(0)
            n = grid.count()
            table.setRowCount(n)
            for i in range(n):
                item = grid.item(i)
                if item is None:
                    continue
                path = str(item.data(Qt.ItemDataRole.UserRole) or "")
                try:
                    mtime = float(item.data(_SHOT_MTIME_ROLE) or 0.0)
                except (TypeError, ValueError):
                    mtime = 0.0
                self._fill_screenshots_table_row(
                    i,
                    path=path,
                    game=str(item.data(_SHOT_GAME_ROLE) or ""),
                    source=str(item.data(_SHOT_SOURCE_ROLE) or "steempeg"),
                    mtime=mtime,
                    app_id=str(item.data(_SHOT_APP_ID_ROLE) or ""),
                    hidden=item.isHidden(),
                )
        finally:
            table.blockSignals(False)
            table.setUpdatesEnabled(True)

    def _sync_screenshots_table_hidden_from_grid(self) -> None:
        table = getattr(self, "table_screenshots", None)
        grid = getattr(self, "grid_screenshots", None)
        if table is None or grid is None:
            return
        n = min(table.rowCount(), grid.count())
        for i in range(n):
            item = grid.item(i)
            if item is None:
                continue
            table.setRowHidden(i, item.isHidden())

    def _on_screenshots_table_selection_changed(self) -> None:
        if getattr(self, "_screenshots_table_select_in_progress", False):
            return
        if getattr(self, "_screenshots_grid_select_in_progress", False):
            return
        table = getattr(self, "table_screenshots", None)
        grid = getattr(self, "grid_screenshots", None)
        if table is None or grid is None:
            return
        selected_rows = {
            idx.row() for idx in table.selectionModel().selectedRows()
        }
        self._screenshots_grid_select_in_progress = True
        try:
            grid.blockSignals(True)
            grid.clearSelection()
            for row in selected_rows:
                item = grid.item(row)
                if item is not None and not item.isHidden():
                    item.setSelected(True)
            grid.blockSignals(False)
            self._sync_screenshot_photo_visuals()
        finally:
            self._screenshots_grid_select_in_progress = False
        self._update_library_count_label()

    def _on_screenshots_table_activated(self, table_item: QTableWidgetItem) -> None:
        if table_item is None:
            return
        row = table_item.row()
        cell = self.table_screenshots.item(row, 0) if hasattr(self, "table_screenshots") else None
        path = cell.data(Qt.ItemDataRole.UserRole) if cell is not None else None
        if path:
            self._on_screenshot_open(str(path))

    def show_screenshots_table_context_menu(self, pos) -> None:
        table = getattr(self, "table_screenshots", None)
        if table is None:
            return
        hit = table.itemAt(pos)
        selected = {idx.row() for idx in table.selectionModel().selectedRows()}
        rows = sorted(selected) if hit is None or hit.row() in selected else [hit.row()]
        paths: list[str] = []
        seen: set[str] = set()
        for row in rows:
            cell = table.item(row, 0)
            path = cell.data(Qt.ItemDataRole.UserRole) if cell else None
            if not path:
                continue
            norm = os.path.normpath(str(path))
            if norm in seen or not os.path.isfile(str(path)):
                continue
            seen.add(norm)
            paths.append(str(path))
        if not paths:
            hit = table.itemAt(pos)
            if hit is not None:
                cell = table.item(hit.row(), 0)
                path = cell.data(Qt.ItemDataRole.UserRole) if cell else None
                if path and os.path.isfile(str(path)):
                    paths = [str(path)]
        if not paths:
            return
        from steempeg.ui import ui_theme as ut

        menu = QMenu(table)
        menu.setStyleSheet(ut.library_menu_stylesheet())
        self._populate_screenshot_context_menu(menu, paths)
        self._run_media_context_menu(menu, table.viewport().mapToGlobal(pos), paths, screenshots=True)

    def _attach_screenshot_photo(
        self,
        item: QListWidgetItem,
        path: str,
        thumb_path: str = "",
        *,
        title: str = "",
        mtime: float = 0.0,
        source: str = "steempeg",
        app_id: str = "",
    ) -> ScreenshotPhoto:
        from steempeg.ui.library.card_sizes import screenshot_card_size_spec

        label = (title or "").strip() or os.path.splitext(os.path.basename(path))[0]
        source_key = (source or "steempeg").strip().lower()
        source_label = "Steam" if source_key == "steam" else "Steempeg"
        card_size = getattr(self, "_screenshots_card_size", "medium")
        spec = screenshot_card_size_spec(card_size)

        when_date = ""
        when_time = ""
        if mtime:
            try:
                from datetime import datetime

                dt = to_display_datetime(datetime.fromtimestamp(float(mtime)))
                when_date = dt.strftime("%d %b %Y")
                when_time = dt.strftime("%I:%M %p").lstrip("0")
            except (OSError, OverflowError, ValueError, TypeError):
                when_date = ""
                when_time = ""

        size_str = ""
        if spec.footer_mode in ("full", "info"):
            try:
                size_str = _format_file_size(int(os.path.getsize(path)))
            except OSError:
                size_str = ""

        if spec.footer_mode == "full":
            # Big: created time + file size (source via icon).
            bits = [b for b in (when_date, when_time, size_str) if b]
            subtitle = " · ".join(bits) if bits else source_label
        elif spec.footer_mode == "info":
            bits = [source_label]
            if when_date:
                bits.append(when_date)
            if when_time:
                bits.append(when_time)
            if size_str:
                bits.append(size_str)
            subtitle = " · ".join(bits)
        else:
            # Medium stock: Steam · date
            subtitle = source_label
            if when_date:
                subtitle = f"{source_label} · {when_date}"

        info_tip = f"{label}\n{subtitle}".strip()
        icon_path = ""
        resolved_id = self._screenshot_app_id_for_game_label(
            label, app_id=app_id, source=source_key
        )
        if resolved_id:
            icon_path = self._screenshot_icon_path_for_app_id(resolved_id)
        photo = ScreenshotPhoto(
            "",
            title=label,
            subtitle=subtitle,
            game_icon_path=icon_path,
            card_size=card_size,
            info_tip=info_tip,
            source=source_key,
            tags=(
                self.item_tag_badges("screenshots", path)
                if hasattr(self, "item_tag_badges")
                else ()
            ),
            note=(
                self.item_note_text("screenshots", path)
                if hasattr(self, "item_note_text")
                else ""
            ),
            on_left_click=lambda ev, grid_item=item: self._screenshot_grid_select_item(
                grid_item, ev
            ),
            on_right_click=lambda ev, grid_item=item: self._handle_screenshot_photo_context_menu(
                grid_item, ev
            ),
            on_activate=lambda p=path: self._on_screenshot_open(p),
            on_drag_over=lambda gp: self._screenshot_paint_select_at(gp),
        )
        self.grid_screenshots.setItemWidget(item, photo)
        opened = os.path.normpath(path) == os.path.normpath(
            getattr(self, "_last_opened_screenshot_path", "") or ""
        )
        photo.set_opened(opened)
        if thumb_path:
            photo.set_thumbnail(thumb_path)
        elif item.data(_SHOT_THUMB_ROLE):
            photo.set_thumbnail(str(item.data(_SHOT_THUMB_ROLE)))
        key = self._screenshot_path_key(path)
        live = getattr(self, "_screenshot_live_paths", None)
        if not isinstance(live, set):
            live = set()
            self._screenshot_live_paths = live
        live.add(key)
        return photo

    def _dematerialize_screenshot_item(self, item: QListWidgetItem) -> None:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None or item is None:
            return
        photo = grid.itemWidget(item)
        if photo is None:
            return
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        grid.removeItemWidget(item)
        photo.deleteLater()
        # Keep UniformItemSizes / IconMode wrap on the photo cell, not a stale
        # widget footprint after removeItemWidget.
        item.setSizeHint(self._screenshots_cell_qsize())
        if path:
            live = getattr(self, "_screenshot_live_paths", None)
            if isinstance(live, set):
                live.discard(self._screenshot_path_key(path))

    def _screenshots_cell_qsize(self) -> QSize:
        from steempeg.ui.library.card_sizes import screenshot_cell_size

        return screenshot_cell_size(getattr(self, "_screenshots_card_size", "medium"))

    def _materialize_screenshot_item(
        self, item: QListWidgetItem, *, load_thumb: bool = True
    ) -> ScreenshotPhoto | None:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None or item is None:
            return None
        existing = grid.itemWidget(item)
        if isinstance(existing, ScreenshotPhoto):
            return existing
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not path:
            return None
        try:
            mtime = float(item.data(_SHOT_MTIME_ROLE) or 0.0)
        except (TypeError, ValueError):
            mtime = 0.0
        game = str(item.data(_SHOT_GAME_ROLE) or "") or _parse_screenshot_game_name(path)
        source = str(item.data(_SHOT_SOURCE_ROLE) or "steempeg")
        app_id = str(item.data(_SHOT_APP_ID_ROLE) or "")
        game, app_id = self._enrich_steempeg_screenshot_identity(
            path, game, app_id, source=source
        )
        item.setData(_SHOT_GAME_ROLE, game)
        item.setData(_SHOT_APP_ID_ROLE, app_id)
        thumb = str(item.data(_SHOT_THUMB_ROLE) or "")
        item.setSizeHint(self._screenshots_cell_qsize())
        photo = self._attach_screenshot_photo(
            item,
            path,
            thumb,
            title=game,
            mtime=mtime,
            source=source,
            app_id=app_id,
        )
        if load_thumb and not thumb:
            self._queue_screenshot_thumb_for_item(item)
        return photo

    def _screenshot_path_key(self, path: str) -> str:
        return os.path.normcase(os.path.normpath(str(path or "")))

    def _schedule_screenshots_grid_reflow(self, delay_ms: int = 0) -> None:
        """Debounce IconMode wrap against the current viewport width."""
        timer = getattr(self, "_screenshots_reflow_timer", None)
        if timer is None:
            grid = getattr(self, "grid_screenshots", None)
            timer = QTimer(grid if grid is not None else self.ui)
            timer.setSingleShot(True)
            timer.timeout.connect(self._reflow_screenshots_grid)
            self._screenshots_reflow_timer = timer
        timer.start(max(0, int(delay_ms)))

    def _reflow_screenshots_grid(self) -> None:
        """Force Screenshots IconMode to re-wrap columns for the live width.

        After tab hide/show, splitter widen/narrow, clip-select chrome, or
        scrollbar policy settle, QListWidget Adjust can keep a stale wrap
        (empty right gap, or failing to grow 3→4 when the pane gets wider).
        """
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return
        if getattr(self, "_library_panel_mode", "") != "screenshots" and not grid.isVisible():
            return

        from steempeg.ui.library.library_styles import sync_screenshots_vertical_scrollbar

        # Reserve scrollbar gutter before measuring wrap width (AlwaysOn when needed).
        sync_screenshots_vertical_scrollbar(grid)

        vp_w = int(grid.viewport().width()) if grid.viewport() is not None else 0
        last_w = getattr(self, "_screenshots_last_reflow_w", None)
        # Same width + already laid out → skip doItemsLayout (huge on 8k shelves).
        if (
            last_w is not None
            and last_w == vp_w
            and vp_w > 0
            and grid.count() > 0
        ):
            if hasattr(self, "_schedule_screenshots_viewport_refresh"):
                self._schedule_screenshots_viewport_refresh(0)
            return

        bar = grid.verticalScrollBar()
        scroll_val = int(bar.value()) if bar is not None else 0

        spacing = max(0, int(grid.spacing()))
        from steempeg.ui.library.card_sizes import screenshot_grid_size

        # Explicit cell size + wrapping toggle invalidates Qt's IconMode cache
        # more reliably than spacing nudge alone when width *increases*.
        grid.setGridSize(screenshot_grid_size(getattr(self, "_screenshots_card_size", "medium")))
        grid.setWrapping(False)
        grid.setWrapping(True)
        grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        # Spacing nudge still helps after zero-delta geometry restore.
        grid.setSpacing(spacing + 1)
        grid.setSpacing(spacing)
        try:
            grid.doItemsLayout()
        except Exception:
            pass
        self._screenshots_last_reflow_w = vp_w

        # Column count may change overflow → keep AlwaysOn/Off in sync.
        sync_screenshots_vertical_scrollbar(grid)
        if bar is not None:
            bar.setValue(scroll_val)

        if hasattr(self, "_schedule_screenshots_viewport_refresh"):
            self._schedule_screenshots_viewport_refresh(0)

    def _rebuild_screenshot_path_index(self) -> None:
        index: dict[str, QListWidgetItem] = {}
        grid = getattr(self, "grid_screenshots", None)
        if grid is not None:
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                path = item.data(Qt.ItemDataRole.UserRole) or ""
                if path:
                    index[self._screenshot_path_key(str(path))] = item
        self._screenshot_items_by_path = index

    def _on_screenshots_scroll(self, *_args) -> None:
        """While scrolling: pause UI thumb chunks; reload visible tiles on idle."""
        self._screenshots_scroll_active = True
        self._pending_cached_screenshot_thumbs = []
        self._screenshot_thumb_chunk_scheduled = False
        timer = getattr(self, "_screenshots_viewport_timer", None)
        if timer is not None:
            timer.start()

    def _screenshots_on_scroll_idle(self) -> None:
        self._screenshots_scroll_active = False
        self._screenshots_refresh_viewport()

    def _schedule_screenshots_viewport_refresh(self, delay_ms: int = 0) -> None:
        timer = getattr(self, "_screenshots_viewport_timer", None)
        if timer is None:
            QTimer.singleShot(max(0, int(delay_ms)), self._screenshots_refresh_viewport)
            return
        if delay_ms <= 0:
            timer.start(1)
        else:
            timer.start(int(delay_ms))

    def _screenshots_items_in_band(
        self,
        *,
        overscan_top: int = _SHOT_VIEWPORT_OVERSCAN_TOP_PX,
        overscan_bottom: int = _SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX,
    ) -> list[QListWidgetItem]:
        """Compute items intersecting viewport + overscan in O(1) without full scan."""
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return []
        vp = grid.viewport()
        if vp is None:
            return []
        total = grid.count()
        if total <= 0:
            return []
        unhidden = getattr(self, "_screenshots_unhidden_indices", None)
        use_unhidden = (
            isinstance(unhidden, list)
            and (not unhidden or (0 <= unhidden[0] and unhidden[-1] < total))
        )
        if use_unhidden:
            if not unhidden:
                return []
            seq_len = len(unhidden)
        else:
            seq_len = total

        model = grid.model()
        area = vp.rect().adjusted(0, -int(overscan_top), 0, int(overscan_bottom))

        def _brute_force() -> list[QListWidgetItem]:
            out_bf: list[QListWidgetItem] = []
            for k in range(seq_len):
                raw_i = unhidden[k] if use_unhidden else k
                item = grid.item(raw_i)
                if item is None or item.isHidden():
                    continue
                rect = grid.visualRect(model.index(raw_i, 0))
                if rect.isValid() and area.intersects(rect):
                    out_bf.append(item)
            return out_bf

        first_raw = unhidden[0] if use_unhidden else 0
        r0 = grid.visualRect(model.index(first_raw, 0))
        if not r0.isValid() or r0.height() <= 0:
            try:
                grid.doItemsLayout()
            except Exception:
                pass
            r0 = grid.visualRect(model.index(first_raw, 0))
            if not r0.isValid() or r0.height() <= 0:
                return _brute_force()

        row0_top = r0.top()
        cols = 0
        row_step = 0
        probe_limit = min(seq_len, 256)
        for k in range(1, probe_limit):
            raw_i = unhidden[k] if use_unhidden else k
            rk = grid.visualRect(model.index(raw_i, 0))
            if rk.isValid() and rk.top() > row0_top + 2:
                cols = k
                row_step = max(1, rk.top() - row0_top)
                break

        if cols <= 0 or row_step <= 0:
            if seq_len <= 256:
                return _brute_force()
            return _brute_force()

        if area.bottom() < row0_top:
            return []

        first_row = max(0, ((area.top() - row0_top) // row_step) - 1)
        last_row = max(0, ((area.bottom() - row0_top) // row_step) + 1)
        start_k = max(0, first_row * cols)
        end_k = min(seq_len, (last_row + 1) * cols)

        out: list[QListWidgetItem] = []
        for k in range(start_k, end_k):
            raw_i = unhidden[k] if use_unhidden else k
            item = grid.item(raw_i)
            if item is None or item.isHidden():
                continue
            rect = grid.visualRect(model.index(raw_i, 0))
            if rect.isValid() and area.intersects(rect):
                out.append(item)
        return out

    def _screenshots_visible_items(self) -> list[QListWidgetItem]:
        return self._screenshots_items_in_band(
            overscan_top=_SHOT_VIEWPORT_OVERSCAN_TOP_PX,
            overscan_bottom=_SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX,
        )

    def _screenshots_refresh_viewport(self) -> None:
        """Materialize visible (+overscan) tiles; prune far widgets; load thumbs."""
        if getattr(self, "_screenshots_scroll_active", False):
            return
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return
        if getattr(self, "_library_panel_mode", "") != "screenshots":
            if not grid.isVisible():
                return

        vp = grid.viewport()
        vp_rect = vp.rect() if vp is not None else None
        keep_band = self._screenshots_items_in_band(
            overscan_top=_SHOT_KEEP_OVERSCAN_TOP_PX,
            overscan_bottom=_SHOT_KEEP_OVERSCAN_BOTTOM_PX,
        )
        area_mat = (
            vp_rect.adjusted(
                0, -_SHOT_VIEWPORT_OVERSCAN_TOP_PX, 0, _SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX
            )
            if vp_rect is not None
            else None
        )
        model = grid.model()

        exact_vp: list[QListWidgetItem] = []
        overscan_mat: list[QListWidgetItem] = []
        keep_keys: set[str] = set()
        for item in keep_band:
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if path:
                keep_keys.add(self._screenshot_path_key(path))
            if vp_rect is None or area_mat is None:
                overscan_mat.append(item)
                continue
            rect = grid.visualRect(model.index(grid.row(item), 0))
            if vp_rect.intersects(rect):
                exact_vp.append(item)
            elif area_mat.intersects(rect):
                overscan_mat.append(item)

        materialize_items = exact_vp + overscan_mat
        for item in materialize_items:
            self._materialize_screenshot_item(item, load_thumb=False)

        # Dematerialize widgets outside the wider keep band (cap live QWidget count).
        live = getattr(self, "_screenshot_live_paths", None)
        if isinstance(live, set) and live:
            index = getattr(self, "_screenshot_items_by_path", None)
            if not isinstance(index, dict):
                self._rebuild_screenshot_path_index()
                index = getattr(self, "_screenshot_items_by_path", {}) or {}
            for key in list(live):
                if key in keep_keys:
                    continue
                item = index.get(key)
                if item is not None and not item.isSelected():
                    self._dematerialize_screenshot_item(item)

        live = getattr(self, "_screenshot_live_paths", None)
        if isinstance(live, set) and len(live) > _SHOT_MAX_LIVE_WIDGETS:
            mat_keys = {
                self._screenshot_path_key(str(it.data(Qt.ItemDataRole.UserRole) or ""))
                for it in materialize_items
            }
            index = getattr(self, "_screenshot_items_by_path", {}) or {}
            for key in list(live):
                if len(live) <= _SHOT_MAX_LIVE_WIDGETS:
                    break
                if key in mat_keys:
                    continue
                item = index.get(key)
                if item is not None and not item.isSelected():
                    self._dematerialize_screenshot_item(item)

        self._sync_screenshot_photo_visuals()
        self._load_thumbs_for_visible_screenshots(materialize_items)

    def _queue_screenshot_thumb_for_item(self, item: QListWidgetItem) -> None:
        if item is None:
            return
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if not path:
            return
        existing = str(item.data(_SHOT_THUMB_ROLE) or "")
        if existing and os.path.isfile(existing):
            self._apply_screenshot_thumb(item, existing, animate=False)
            return
        cache_dir = getattr(self, "cache_dir", None) or ""
        if not cache_dir:
            return
        try:
            mtime = float(item.data(_SHOT_MTIME_ROLE) or 0.0)
        except (TypeError, ValueError):
            mtime = 0.0
        candidate = screenshot_thumb_path_nostat(cache_dir, path, mtime)
        if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
            item.setData(_SHOT_THUMB_ROLE, candidate)
            self._schedule_cached_screenshot_thumbs([(path, candidate)])
        else:
            pending_miss = getattr(self, "_viewport_thumb_missing", None)
            if not isinstance(pending_miss, list):
                pending_miss = []
                self._viewport_thumb_missing = pending_miss
            pending_miss.append((path, mtime))

    def _load_thumbs_for_visible_screenshots(
        self, items: list[QListWidgetItem] | None = None
    ) -> None:
        if getattr(self, "_screenshots_scroll_active", False):
            return
        if items is None:
            items = self._screenshots_visible_items()
        self._viewport_thumb_missing = []
        for item in items:
            self._queue_screenshot_thumb_for_item(item)
        missing = list(getattr(self, "_viewport_thumb_missing", None) or [])
        self._viewport_thumb_missing = []
        if missing:
            # Replace any full-shelf backfill with viewport-only work.
            self._schedule_screenshot_thumb_backfill(missing)

    def _schedule_cached_screenshot_thumbs(
        self, entries: list[tuple[str, str]]
    ) -> None:
        """Apply already-on-disk thumbs in small UI chunks (viewport paths only)."""
        if not entries or getattr(self, "_screenshots_scroll_active", False):
            return
        pending = getattr(self, "_pending_cached_screenshot_thumbs", None)
        if not isinstance(pending, list):
            pending = []
        pending.extend(entries)
        self._pending_cached_screenshot_thumbs = pending
        if getattr(self, "_screenshot_thumb_chunk_scheduled", False):
            return
        self._screenshot_thumb_chunk_scheduled = True
        QTimer.singleShot(16, self._apply_cached_screenshot_thumbs_chunk)

    def _apply_cached_screenshot_thumbs_chunk(self) -> None:
        if getattr(self, "_screenshots_scroll_active", False):
            self._pending_cached_screenshot_thumbs = []
            self._screenshot_thumb_chunk_scheduled = False
            return
        pending = getattr(self, "_pending_cached_screenshot_thumbs", None) or []
        if not pending:
            self._screenshot_thumb_chunk_scheduled = False
            return
        chunk = pending[:64]
        del pending[:64]
        self._pending_cached_screenshot_thumbs = pending
        for file_path, thumb_path in chunk:
            self._apply_screenshot_thumb_by_path(file_path, thumb_path)
        if pending:
            QTimer.singleShot(16, self._apply_cached_screenshot_thumbs_chunk)
        else:
            self._screenshot_thumb_chunk_scheduled = False

    def _apply_screenshot_thumb_by_path(
        self, file_path: str, thumb_path: str, *, animate: bool = False
    ) -> None:
        if not file_path or not thumb_path:
            return
        index = getattr(self, "_screenshot_items_by_path", None)
        if not isinstance(index, dict):
            self._rebuild_screenshot_path_index()
            index = getattr(self, "_screenshot_items_by_path", {}) or {}
        item = index.get(self._screenshot_path_key(file_path))
        if item is not None:
            item.setData(_SHOT_THUMB_ROLE, thumb_path)
            self._apply_screenshot_thumb(item, thumb_path, animate=animate)

    def _invalidate_screenshot_game_lookup_memo(self) -> None:
        self._screenshot_game_to_app_id = {}
        self._invalidate_screenshot_norm_app_id_map()

    def _screenshot_app_id_for_game_name(self, game_name: str) -> str:
        """Best-effort app_id from games.json (Steempeg shots only store game name)."""
        app_id, _canonical = self._screenshot_identity_for_game_name(game_name)
        return app_id

    def _screenshot_app_id_for_game_label(
        self, game_name: str, *, app_id: str = "", source: str = "steempeg"
    ) -> str:
        """Resolve app_id from games.json, grid item data, or a Steam sibling."""
        aid = str(app_id or "").strip()
        label = str(game_name or "").strip()
        if aid:
            return aid
        if label:
            aid = self._screenshot_app_id_for_game_name(label)
            if aid:
                return aid
        norm = _normalize_screenshot_game_key(label)
        if not norm:
            return ""
        memo = getattr(self, "_screenshot_norm_to_app_id", None)
        if isinstance(memo, dict):
            cached = str(memo.get(norm) or "").strip()
            if cached:
                return cached
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return ""
        found = ""
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            row_name = str(item.data(_SHOT_GAME_ROLE) or "").strip()
            row_id = str(item.data(_SHOT_APP_ID_ROLE) or "").strip()
            if not row_id:
                continue
            row_norm = _normalize_screenshot_game_key(row_name)
            if row_norm and row_norm == norm:
                found = row_id
                break
        if found and isinstance(memo, dict):
            memo[norm] = found
        return found

    def _invalidate_screenshot_norm_app_id_map(self) -> None:
        self._screenshot_norm_to_app_id = {}

    def _iter_screenshots_filter_rows(self):
        """Iterate every row planted in the Screenshots shelf."""
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            raw_name = str(item.data(_SHOT_GAME_ROLE) or "").strip() or "Unknown"
            source = str(item.data(_SHOT_SOURCE_ROLE) or "steempeg")
            app_id = str(item.data(_SHOT_APP_ID_ROLE) or "").strip()
            try:
                mtime = float(item.data(_SHOT_MTIME_ROLE) or 0.0)
            except (TypeError, ValueError):
                mtime = 0.0
            yield {
                "path": str(item.data(Qt.ItemDataRole.UserRole) or ""),
                "game_name": raw_name,
                "source": source,
                "app_id": app_id,
                "mtime": mtime,
            }

    def _count_screenshots_matching_filters(
        self,
        games: set[str] | None = None,
        folders: set[str] | None = None,
        tags: object = ...,
    ) -> int:
        """Match count for Apply label across the whole shelf."""
        if games is None:
            games = getattr(self, "_screenshots_filter_games", None)
        if folders is None:
            folders = getattr(self, "_screenshots_filter_folders", None)
        if tags is ...:
            tags = getattr(self, "_screenshots_filter_tags", None)
        tag_store = getattr(self, "tag_store", None)
        count = 0
        for row in self._iter_screenshots_filter_rows():
            raw = str(row.get("game_name") or "").strip() or "Unknown"
            source = str(row.get("source") or "steempeg")
            app_id = str(row.get("app_id") or "").strip()
            game, _aid = self._resolve_screenshot_row_identity(
                raw, app_id, source=source
            )
            label = (game or raw).strip() or "Unknown"
            if games is not None and label not in games and raw not in games:
                continue
            if folders is not None:
                src = (source or "steempeg").strip().lower() or "steempeg"
                if src not in folders:
                    continue
            if tags is not None and tag_store is not None:
                fpath = str(row.get("path") or "")
                if not tag_store.item_matches_tag_filter("screenshots", fpath, tags):
                    continue
            count += 1
        return count

    def _collect_screenshot_games_catalog(self) -> dict[str, dict]:
        """Canonical game → {app_id, count, max_mtime}."""
        cached = getattr(self, "_screenshots_games_catalog", None)
        # Session catalog is complete; pending is only a plant queue from it.
        if isinstance(cached, dict) and cached:
            return dict(cached)

        catalog: dict[str, dict] = {}
        for row in self._iter_screenshots_filter_rows():
            raw_name = str(row.get("game_name") or "").strip() or "Unknown"
            source = str(row.get("source") or "steempeg")
            app_id = str(row.get("app_id") or "").strip()
            game, app_id = self._resolve_screenshot_row_identity(
                raw_name, app_id, source=source
            )
            if not app_id:
                app_id = self._screenshot_app_id_for_game_label(
                    game, app_id="", source=source
                )
            canon = (game or raw_name).strip() or "Unknown"
            try:
                mtime = float(row.get("mtime") or 0.0)
            except (TypeError, ValueError):
                mtime = 0.0
            norm = _normalize_screenshot_game_key(canon)
            rec = catalog.get(canon)
            if rec is None:
                rec = {"app_id": app_id, "count": 0, "max_mtime": 0.0, "norm": norm}
                catalog[canon] = rec
            rec["count"] = int(rec.get("count") or 0) + 1
            rec["max_mtime"] = max(float(rec.get("max_mtime") or 0.0), mtime)
            if app_id and not rec.get("app_id"):
                rec["app_id"] = app_id
        by_norm: dict[str, str] = {}
        for rec in catalog.values():
            aid = str(rec.get("app_id") or "").strip()
            norm = str(rec.get("norm") or "").strip()
            if aid and norm:
                by_norm.setdefault(norm, aid)
        for rec in catalog.values():
            if not rec.get("app_id"):
                norm = str(rec.get("norm") or "").strip()
                sibling = by_norm.get(norm, "")
                if sibling:
                    rec["app_id"] = sibling
        return catalog

    def _sort_screenshot_game_catalog_items(
        self, catalog: dict[str, dict]
    ) -> list[tuple[str, dict]]:
        idx = self._screenshots_global_sort_index()

        def name_key(row: tuple[str, dict]) -> str:
            return row[0].lower()

        def recent_key(row: tuple[str, dict]) -> float:
            return float(row[1].get("max_mtime") or 0.0)

        items = list(catalog.items())
        if idx == 1:
            items.sort(key=name_key)
        elif idx == 2:
            items.sort(key=name_key, reverse=True)
        elif idx == 7:
            items.sort(key=recent_key)
        elif idx == 8:
            items.sort(key=recent_key, reverse=True)
        else:
            items.sort(key=name_key)
        return items

    def _screenshot_identity_for_game_name(self, game_name: str) -> tuple[str, str]:
        """Return ``(app_id, canonical Steam name)`` for a filename/display label."""
        name = str(game_name or "").strip()
        if not name:
            return "", ""
        memo = getattr(self, "_screenshot_game_to_app_id", None)
        if not isinstance(memo, dict):
            memo = {}
            self._screenshot_game_to_app_id = memo
        key = name.casefold()
        cached = memo.get(key)
        if isinstance(cached, tuple) and len(cached) == 2:
            return str(cached[0] or ""), str(cached[1] or "")
        if isinstance(cached, str):
            # Older memo stored app_id only.
            aid = cached.strip()
            return aid, (self._screenshot_game_name_for_app_id(aid) if aid else "")
        cache = getattr(self, "game_names_cache", None) or {}
        found_id, found_name = match_screenshot_game_in_cache(name, cache)
        if not found_id and not cache:
            # games.json not loaded yet — don't cache a miss.
            return "", ""
        memo[key] = (found_id, found_name)
        return found_id, found_name

    def _resolve_screenshot_row_identity(
        self, game: str, app_id: str, *, source: str = "steempeg"
    ) -> tuple[str, str]:
        """Fill missing Steempeg app_id + prefer the games.json display name."""
        label = str(game or "").strip()
        aid = str(app_id or "").strip()
        source_key = (source or "steempeg").strip().lower()
        if source_key != "steam":
            if not aid and label:
                aid, canonical = self._screenshot_identity_for_game_name(label)
                if canonical and not self._is_screenshot_placeholder_name(
                    canonical, aid
                ):
                    label = canonical
            elif aid:
                canonical = self._screenshot_game_name_for_app_id(aid)
                if canonical and not self._is_screenshot_placeholder_name(
                    canonical, aid
                ):
                    # Filename sanitizer turns ``:`` into ``_`` — same game, nicer label.
                    # Generic ``Clip`` / ``Unknown`` also upgrade when we know app_id
                    # (sidecar or ``__clip_<appid>_…`` suffix).
                    if (
                        not label
                        or self._is_screenshot_placeholder_name(label, aid)
                        or _normalize_screenshot_game_key(label)
                        == _normalize_screenshot_game_key(canonical)
                    ):
                        label = canonical
        elif aid and (
            not label or self._is_screenshot_placeholder_name(label, aid)
        ):
            label = self._screenshot_game_name_for_app_id(aid)
        return label, aid

    def _enrich_steempeg_screenshot_identity(
        self,
        path: str,
        game: str,
        app_id: str,
        *,
        source: str = "steempeg",
    ) -> tuple[str, str]:
        """Merge sidecar / ``__clipfolder`` app_id, then games.json reverse-lookup."""
        source_key = (source or "steempeg").strip().lower()
        label = str(game or "").strip()
        aid = str(app_id or "").strip()
        if source_key != "steam" and path:
            try:
                from steempeg.core.screenshot_clip_link import (
                    collect_screenshot_clip_hint,
                )

                hint = collect_screenshot_clip_hint(
                    path, source=source_key, app_id=aid, game_name=label
                )
                if hint.app_id:
                    aid = str(hint.app_id).strip() or aid
                hint_game = str(hint.game_name or "").strip()
                if hint_game and (
                    not label
                    or label.casefold() in _GENERIC_SCREENSHOT_GAMES
                    or self._is_screenshot_placeholder_name(label, aid)
                ):
                    label = hint_game
            except Exception:
                logging.debug(
                    "Screenshot identity hint failed for %s", path, exc_info=True
                )
        return self._resolve_screenshot_row_identity(label, aid, source=source_key)

    def _backfill_steempeg_screenshot_identities(self) -> int:
        """Re-resolve Steempeg rows after games.json fills; update live cards."""
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return 0
        filters = getattr(self, "_screenshots_filter_games", None)
        touched = 0
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            source = str(item.data(_SHOT_SOURCE_ROLE) or "steempeg")
            if source.strip().lower() == "steam":
                continue
            path = str(item.data(Qt.ItemDataRole.UserRole) or "")
            old_name = str(item.data(_SHOT_GAME_ROLE) or "").strip()
            old_id = str(item.data(_SHOT_APP_ID_ROLE) or "").strip()
            game, app_id = self._enrich_steempeg_screenshot_identity(
                path, old_name, old_id, source=source
            )
            if game == old_name and app_id == old_id:
                # Still try the logo if we already knew the app but the widget
                # was painted before cache/{appid}.jpg existed.
                resolved_id = app_id or self._screenshot_app_id_for_game_label(
                    old_name, app_id="", source=source
                )
                if resolved_id:
                    photo = grid.itemWidget(item)
                    if isinstance(photo, ScreenshotPhoto):
                        icon = self._screenshot_icon_path_for_app_id(resolved_id)
                        if icon:
                            photo.set_game_icon(icon)
                continue
            item.setData(_SHOT_GAME_ROLE, game)
            item.setData(_SHOT_APP_ID_ROLE, app_id)
            touched += 1
            if isinstance(filters, set) and old_name and old_name in filters:
                filters.discard(old_name)
                if game:
                    filters.add(game)
            photo = grid.itemWidget(item)
            if isinstance(photo, ScreenshotPhoto):
                if game:
                    photo.set_title(game)
                resolved_id = app_id or self._screenshot_app_id_for_game_label(
                    game, app_id="", source=source
                )
                if resolved_id:
                    icon = self._screenshot_icon_path_for_app_id(resolved_id)
                    if icon:
                        photo.set_game_icon(icon)
        if touched:
            self._apply_screenshots_filters(refresh_viewport=False)
            menu = getattr(self, "screenshots_filter_menu", None)
            if (
                menu is not None
                and menu.isVisible()
                and hasattr(menu, "gather_statistics")
            ):
                menu.gather_statistics(self)
        return touched

    def _screenshot_game_name_for_app_id(self, app_id: str) -> str:
        """Resolve display name: games.json → local appmanifest → ``App {id}``.

        No network on the UI thread — Steam API backfill runs async after scan.
        """
        aid = str(app_id or "").strip()
        if not aid:
            return "Unknown"
        cache = getattr(self, "game_names_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self.game_names_cache = cache
        name = cache.get(aid)
        if name and not _games_mod.is_unresolved_game_name(name, aid):
            return str(name).strip()
        local = _games_mod.find_local_steam_game_name(aid)
        if local:
            cache[aid] = local
            # Persist later with scan/backfill finish — avoid write storms while painting.
            return local
        return f"App {aid}"

    def _screenshot_icon_path_for_app_id(self, app_id: str) -> str:
        """Local game logo path only (cache jpg or Steam librarycache). No download."""
        aid = str(app_id or "").strip()
        if not aid:
            return ""
        memo = getattr(self, "_screenshot_icon_path_memo", None)
        if not isinstance(memo, dict):
            memo = {}
            self._screenshot_icon_path_memo = memo
        if aid in memo:
            return memo[aid]

        cache_dir = getattr(self, "cache_dir", None) or ""
        if cache_dir:
            cache_icon = game_icon_cache_path(cache_dir, aid)
            if os.path.isfile(cache_icon) and os.path.getsize(cache_icon) > 100:
                memo[aid] = cache_icon
                return cache_icon

        try:
            if cache_dir and _games_mod.download_icon(aid, cache_dir, allow_network=False):
                icon_path = game_icon_cache_path(cache_dir, aid)
                memo[aid] = icon_path
                return icon_path
            local = _games_mod.find_local_steam_icon(aid)
        except Exception:
            local = None
        if local and os.path.isfile(local):
            memo[aid] = local
            return local

        memo[aid] = ""
        return ""

    def _is_screenshot_placeholder_name(self, name: str, app_id: str = "") -> bool:
        text = str(name or "").strip()
        if text.casefold() in _GENERIC_SCREENSHOT_GAMES:
            return True
        return _games_mod.is_unresolved_game_name(name, app_id)

    def _collect_steempeg_screenshot_rows(self, folder: str) -> list[dict]:
        rows: list[dict] = []
        if not folder or not os.path.isdir(folder):
            return rows
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    name = entry.name
                    ext = os.path.splitext(name)[1].lower()
                    if ext not in _SCREENSHOT_EXTS:
                        continue
                    try:
                        if not entry.is_file():
                            continue
                        mtime = float(entry.stat().st_mtime)
                    except OSError:
                        continue
                    path = entry.path
                    game = _parse_screenshot_game_name(path)
                    game, app_id = self._enrich_steempeg_screenshot_identity(
                        path, game, "", source="steempeg"
                    )
                    rows.append(
                        {
                            "full_path": os.path.normpath(path),
                            "mtime": mtime,
                            "game_name": game,
                            "source": "steempeg",
                            "app_id": app_id,
                        }
                    )
        except OSError as exc:
            logging.warning("Screenshots scan failed for %s: %s", folder, exc)
        return rows

    def _sync_screenshot_photo_visuals(self) -> None:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return
        opened_norm = os.path.normpath(getattr(self, "_last_opened_screenshot_path", "") or "")
        # Only live (materialized) tiles — placeholders have no widget.
        live = getattr(self, "_screenshot_live_paths", None)
        index = getattr(self, "_screenshot_items_by_path", None)
        if isinstance(live, set) and isinstance(index, dict) and live:
            items_iter = (index.get(k) for k in live)
        else:
            items_iter = (grid.item(i) for i in range(grid.count()))
        for item in items_iter:
            if item is None:
                continue
            photo = grid.itemWidget(item)
            if not isinstance(photo, ScreenshotPhoto):
                continue
            photo.set_selected(item.isSelected())
            path = item.data(Qt.ItemDataRole.UserRole) or ""
            photo.set_opened(bool(path) and os.path.normpath(str(path)) == opened_norm)

    def _on_screenshots_grid_selection_changed(self) -> None:
        if getattr(self, "_screenshots_grid_select_in_progress", False):
            return
        self._sync_screenshot_photo_visuals()
        # Mirror selection into the List table when both views share row order.
        table = getattr(self, "table_screenshots", None)
        grid = getattr(self, "grid_screenshots", None)
        if (
            table is not None
            and grid is not None
            and not getattr(self, "_screenshots_table_select_in_progress", False)
            and table.rowCount() == grid.count()
        ):
            self._screenshots_table_select_in_progress = True
            try:
                table.blockSignals(True)
                table.clearSelection()
                for item in grid.selectedItems():
                    row = grid.row(item)
                    if row >= 0:
                        table.selectRow(row)
                table.blockSignals(False)
            finally:
                self._screenshots_table_select_in_progress = False
        self._update_library_count_label()

    def _screenshot_paint_select_at(self, global_pos: QPoint) -> None:
        """Add-select the card under the cursor (paint / rubber-band style)."""
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return
        vp = grid.viewport()
        if vp is None:
            return
        local = vp.mapFromGlobal(global_pos)
        if not vp.rect().contains(local):
            return
        item = grid.itemAt(local)
        if item is None or item.isHidden():
            return
        if grid.itemWidget(item) is None and hasattr(self, "_materialize_screenshot_item"):
            self._materialize_screenshot_item(item)
        if item.isSelected():
            # Still refresh chrome if we just materialized a selected placeholder.
            photo = grid.itemWidget(item)
            if isinstance(photo, ScreenshotPhoto):
                photo.set_selected(True)
            return

        self._screenshots_grid_select_in_progress = True
        try:
            grid.blockSignals(True)
            item.setSelected(True)
            grid.blockSignals(False)
        finally:
            self._screenshots_grid_select_in_progress = False

        photo = grid.itemWidget(item)
        if isinstance(photo, ScreenshotPhoto):
            photo.set_selected(True)
        self._update_library_count_label()

    def _screenshot_grid_select_item(
        self, item, event=None, *, force_single: bool = False
    ) -> None:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None or item is None:
            return
        mods = (
            self._event_modifiers(event)
            if hasattr(self, "_event_modifiers")
            else Qt.KeyboardModifier.NoModifier
        )
        if force_single:
            mods = Qt.KeyboardModifier.NoModifier

        multi_mods = getattr(
            self,
            "_MULTI_SELECT_MODIFIERS",
            Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.AltModifier,
        )
        toggle_mods = getattr(
            self,
            "_TOGGLE_SELECT_MODIFIERS",
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
        )
        idx = (
            self._list_widget_item_index(grid, item)
            if hasattr(self, "_list_widget_item_index")
            else grid.row(item)
        )

        self._screenshots_grid_select_in_progress = True
        try:
            grid.blockSignals(True)
            if mods & toggle_mods:
                item.setSelected(not item.isSelected())
            elif mods & Qt.KeyboardModifier.ShiftModifier:
                anchor_idx = getattr(self, "_screenshots_grid_anchor_index", -1)
                if anchor_idx < 0:
                    anchor_idx = idx
                lo, hi = sorted((anchor_idx, idx))
                grid.clearSelection()
                for i in range(lo, hi + 1):
                    row_item = grid.item(i)
                    if row_item and not row_item.isHidden():
                        row_item.setSelected(True)
            else:
                grid.clearSelection()
                item.setSelected(True)

            if not (mods & multi_mods):
                self._screenshots_grid_anchor_index = idx

            grid.blockSignals(False)
        finally:
            self._screenshots_grid_select_in_progress = False

        self._sync_screenshot_photo_visuals()
        self._update_library_count_label()

    def _handle_screenshot_photo_context_menu(self, item, event) -> None:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None or item is None:
            return
        viewport_pos = grid.viewport().mapFromGlobal(event.globalPosition().toPoint())
        self.show_screenshots_grid_context_menu(viewport_pos)

    def _context_menu_screenshot_paths(self, pos) -> list[str]:
        grid = getattr(self, "grid_screenshots", None)
        if grid is None:
            return []
        hit = grid.itemAt(pos)
        selected = list(grid.selectedItems())
        if hit is not None and hit in selected and len(selected) > 1:
            items = selected
        elif hit is not None:
            items = [hit]
        else:
            items = selected
        paths: list[str] = []
        seen: set[str] = set()
        for item in items:
            path = item.data(Qt.ItemDataRole.UserRole) if item else None
            if not path:
                continue
            norm = os.path.normpath(str(path))
            if norm in seen or not os.path.isfile(str(path)):
                continue
            seen.add(norm)
            paths.append(str(path))
        return paths

    def show_screenshots_grid_context_menu(self, pos) -> None:
        paths = self._context_menu_screenshot_paths(pos)
        if not paths:
            return
        from steempeg.ui import ui_theme as ut

        menu = QMenu(self.grid_screenshots)
        menu.setStyleSheet(ut.library_menu_stylesheet())
        self._populate_screenshot_context_menu(menu, paths)
        self._run_media_context_menu(menu, self.grid_screenshots.viewport().mapToGlobal(pos), paths, screenshots=True)

    def _populate_screenshot_context_menu(self, menu, paths: list[str]) -> None:
        if not paths:
            return
        action_open = menu.addAction("📂 Open" if len(paths) == 1 else f"📂 Open files ({len(paths)})")
        action_folder = menu.addAction("📁 Open folder")
        action_open.triggered.connect(
            lambda _checked=False, selected=tuple(paths): self._open_selected_library_files(selected, screenshots=True)
        )
        action_folder.triggered.connect(
            lambda _checked=False, selected=tuple(paths): self._open_selected_library_folders(selected)
        )
        if len(paths) == 1:
            path = paths[0]
            action_related = menu.addAction("🎬 Open related clip")
            action_related.setEnabled(self._screenshot_related_clip_action_enabled(path))
            action_related.triggered.connect(
                lambda _checked=False, p=path: self._on_screenshot_open_related_clip(p)
            )
        else:
            related = menu.addMenu("🎬 Open related clip")
            related.setStyleSheet(menu.styleSheet())
            available = False
            for path in paths:
                item = self._screenshot_item_for_path(path)
                game = str(item.data(_SHOT_GAME_ROLE) or "").strip() if item is not None else ""
                name = os.path.basename(path)
                action = related.addAction(f"{game} — {name}" if game else name)
                action.setToolTip(path)
                enabled = self._screenshot_related_clip_action_enabled(path)
                action.setEnabled(enabled)
                available = available or enabled
                action.triggered.connect(
                    lambda _checked=False, p=path: self._on_screenshot_open_related_clip(p)
                )
            related.menuAction().setEnabled(available)
        if hasattr(self, "_populate_tags_submenu"):
            self._populate_tags_submenu(menu, "screenshots", paths)
        if hasattr(self, "_populate_note_menu_action"):
            self._populate_note_menu_action(menu, "screenshots", paths)

    def _library_clip_refs_for_screenshot_link(self) -> list:
        """Clips Manager rows as ``LibraryClipRef`` for screenshot → clip matching."""
        from steempeg.core.rendered_media import parse_app_id_from_clip_folder
        from steempeg.core.screenshot_clip_link import LibraryClipRef

        refs: list[LibraryClipRef] = []
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return refs
        for row in range(table.rowCount()):
            cell = table.item(row, 0)
            if cell is None:
                continue
            path = cell.data(Qt.ItemDataRole.UserRole)
            if not path:
                continue
            path_s = os.path.normpath(str(path))
            app_id = parse_app_id_from_clip_folder(os.path.basename(path_s)) or ""
            game_name = (cell.text() or "").strip()
            duration_sec = None
            dur_item = table.item(row, 3)
            if dur_item is not None:
                from steempeg.core.screenshot_clip_link import parse_library_duration_sec

                duration_sec = parse_library_duration_sec(dur_item.text())
            refs.append(
                LibraryClipRef(
                    path=path_s,
                    app_id=str(app_id or ""),
                    duration_sec=duration_sec,
                    game_name=game_name,
                )
            )
        return refs

    def _screenshot_item_for_path(self, path: str):
        grid = getattr(self, "grid_screenshots", None)
        if grid is None or not path:
            return None
        index = getattr(self, "_screenshot_items_by_path", None)
        if isinstance(index, dict):
            key = self._screenshot_path_key(path)
            hit = index.get(key)
            if hit is not None:
                return hit
        want = os.path.normcase(os.path.normpath(path))
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            row_path = item.data(Qt.ItemDataRole.UserRole) or ""
            if os.path.normcase(os.path.normpath(str(row_path))) == want:
                return item
        return None

    def _screenshot_related_clip_action_enabled(self, path: str) -> bool:
        from steempeg.core.screenshot_clip_link import (
            collect_screenshot_clip_hint,
            hint_suggests_related_clip,
        )

        item = self._screenshot_item_for_path(path)
        source = ""
        app_id = ""
        game = ""
        if item is not None:
            source = str(item.data(_SHOT_SOURCE_ROLE) or "")
            app_id = str(item.data(_SHOT_APP_ID_ROLE) or "")
            game = str(item.data(_SHOT_GAME_ROLE) or "")
        hint = collect_screenshot_clip_hint(
            path, source=source, app_id=app_id, game_name=game
        )
        return hint_suggests_related_clip(hint)

    def _open_related_clip_from_screenshot(
        self,
        clip_path: str,
        screenshot_path: str,
        *,
        source: str = "",
        app_id: str = "",
        game_name: str = "",
        hint=None,
    ) -> bool:
        """Open a library clip and seek to the screenshot's capture time when known."""
        from steempeg.core.screenshot_clip_link import related_clip_seek_offset_sec

        clip_dur = None
        if hasattr(self, "current_clip_duration_sec"):
            try:
                cand = float(getattr(self, "current_clip_duration_sec", 0) or 0)
                if (
                    cand > 0
                    and hasattr(self, "_is_clip_actively_previewing")
                    and self._is_clip_actively_previewing(clip_path)
                ):
                    clip_dur = cand
            except (TypeError, ValueError):
                clip_dur = None
        if clip_dur is None:
            # Library duration cell — avoid probing MPD on the UI thread.
            table = getattr(getattr(self, "ui", None), "table_clips", None)
            if table is not None:
                from steempeg.core.screenshot_clip_link import parse_library_duration_sec

                want = os.path.normcase(os.path.normpath(clip_path))
                for row in range(table.rowCount()):
                    cell = table.item(row, 0)
                    if cell is None:
                        continue
                    row_path = cell.data(Qt.ItemDataRole.UserRole)
                    if not row_path:
                        continue
                    if os.path.normcase(os.path.normpath(str(row_path))) != want:
                        continue
                    dur_item = table.item(row, 3)
                    if dur_item is not None:
                        clip_dur = parse_library_duration_sec(dur_item.text())
                    break

        seek_sec = related_clip_seek_offset_sec(
            screenshot_path,
            clip_path,
            source=source,
            app_id=app_id,
            game_name=game_name,
            hint=hint,
            clip_duration_sec=clip_dur,
        )
        from steempeg.core.steam_screenshots import clip_media_start_local

        media_start = clip_media_start_local(clip_path)
        shot_s = "—"
        if hint is not None and getattr(hint, "steam_shot_local", None) is not None:
            shot_s = hint.steam_shot_local.isoformat(sep=" ", timespec="seconds")
        logging.info(
            "Open related clip %s ← %s media_start=%s shot_time=%s seek_sec=%s "
            "(library_dur=%s timeline=%s tt_ms=%s)",
            os.path.basename(clip_path),
            os.path.basename(screenshot_path),
            media_start.isoformat(sep=" ", timespec="seconds") if media_start else "—",
            shot_s,
            f"{seek_sec:.2f}" if seek_sec is not None else "None",
            f"{clip_dur:.2f}" if clip_dur is not None else "None",
            getattr(hint, "steam_timeline_id", "") or "—",
            getattr(hint, "steam_timeline_time_ms", None),
        )
        return self.open_source_clip(clip_path, play=True, seek_sec=seek_sec)

    def _on_screenshot_open_related_clip(self, path: str) -> None:
        """Resolve screenshot → clip, switch to Clips, load preview at capture time."""
        from steempeg.core.screenshot_clip_link import (
            collect_screenshot_clip_hint,
            resolve_related_clip_paths,
        )
        from steempeg.ui.message_dialog import steempeg_information

        if not path or not os.path.isfile(path):
            return
        item = self._screenshot_item_for_path(path)
        source = str(item.data(_SHOT_SOURCE_ROLE) or "") if item else ""
        app_id = str(item.data(_SHOT_APP_ID_ROLE) or "") if item else ""
        game = str(item.data(_SHOT_GAME_ROLE) or "") if item else ""
        hint = collect_screenshot_clip_hint(
            path, source=source, app_id=app_id, game_name=game
        )
        # Sidecar / known folder: skip building LibraryClipRef for every table row.
        if hint.clip_path and self._is_valid_clip_path(hint.clip_path):
            self._open_related_clip_from_screenshot(
                hint.clip_path,
                path,
                source=source,
                app_id=app_id,
                game_name=game,
                hint=hint,
            )
            return
        if hint.clip_folder:
            by_name = ""
            table = getattr(getattr(self, "ui", None), "table_clips", None)
            want = hint.clip_folder.strip().casefold()
            if table is not None and want:
                for row in range(table.rowCount()):
                    cell = table.item(row, 0)
                    if cell is None:
                        continue
                    row_path = cell.data(Qt.ItemDataRole.UserRole)
                    if not row_path:
                        continue
                    if os.path.basename(str(row_path)).casefold() == want:
                        by_name = os.path.normpath(str(row_path))
                        break
            if by_name and self._is_valid_clip_path(by_name):
                self._open_related_clip_from_screenshot(
                    by_name,
                    path,
                    source=source,
                    app_id=app_id,
                    game_name=game,
                    hint=hint,
                )
                return

        matches = resolve_related_clip_paths(
            path,
            self._library_clip_refs_for_screenshot_link(),
            source=source,
            app_id=app_id,
            game_name=game,
        )
        # Prefer library-valid folders; drop missing paths.
        matches = [p for p in matches if self._is_valid_clip_path(p)]
        if not matches:
            steempeg_information(
                self.ui,
                "Related clip",
                "No related clip was found for this screenshot.\n\n"
                "Steempeg shots need a clip link (new captures store it) or a "
                "single matching game in Clips Manager. Steam shots match only "
                "when a library clip's media window actually contains that "
                "moment (Steam may still have the shot on a timeline that was "
                "never saved as a clip).",
            )
            return
        if len(matches) == 1:
            self._open_related_clip_from_screenshot(
                matches[0],
                path,
                source=source,
                app_id=app_id,
                game_name=game,
                hint=hint,
            )
            return

        # Ambiguous: let Emily pick (same pattern as multi Steam screenshot files).
        from PySide6.QtGui import QCursor
        from steempeg.ui import ui_theme as ut

        pick = QMenu(self.ui)
        pick.setStyleSheet(ut.library_menu_stylesheet())
        for clip_path in matches:
            label = os.path.basename(clip_path)
            action = pick.addAction(f"🎮  {label}")
            action.triggered.connect(
                lambda _checked=False, p=clip_path: self._open_related_clip_from_screenshot(
                    p, path, source=source, app_id=app_id, game_name=game, hint=hint
                )
            )
        pick.exec(QCursor.pos())

    def _on_screenshot_open(self, path: str) -> None:
        if not path or not os.path.isfile(path):
            return
        self._last_opened_screenshot_path = os.path.normpath(path)
        self._sync_screenshot_photo_visuals()
        if hasattr(self, "_open_file_with_default_app"):
            self._open_file_with_default_app(path)
        else:
            try:
                os.startfile(path)  # type: ignore[attr-defined]
            except Exception as exc:
                logging.warning("Could not open screenshot %s: %s", path, exc)

    def choose_records_folder(self) -> None:
        """Change the export / Records folder from the Rendered tab footer."""
        old = os.path.normpath(getattr(self, "custom_destination", "") or "")
        if hasattr(self, "choose_destination"):
            self.choose_destination()
        new = os.path.normpath(getattr(self, "custom_destination", "") or "")
        if new and old and new != old:
            # Full migrate UX is v44/45 — ask but keep it soft for now.
            try:
                move = steempeg_question(
                    self.ui,
                    "Move existing exports?",
                    "Records folder changed.\n\n"
                    "Move existing rendered files into the new folder?\n\n"
                    "Yes = remember for later (migrate not built yet).\n"
                    "No = just change the path; files stay where they are.",
                )
                if move:
                    steempeg_information(
                        self.ui,
                        "Move exports",
                        "File move isn’t in this spike yet — path is updated. "
                        "Migrate lands with the v44/45 library chrome overhaul.",
                    )
            except Exception:
                pass
        if hasattr(self, "refresh_rendered_library"):
            self.refresh_rendered_library()
        self._sync_library_footer_for_mode()
