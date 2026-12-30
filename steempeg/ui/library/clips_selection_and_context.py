"""Clips folder detection, context menus, grid/table selection sync, delete, and fades."""
from __future__ import annotations

import logging
import os
import time
import shutil
from PySide6.QtCore import (
    Qt,
    QEasingCurve,
    QPropertyAnimation,
    QTimer,
    QItemSelection,
    QItemSelectionModel,
)
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QGraphicsOpacityEffect, QMenu
from steempeg.ui import design_tokens as tok
from steempeg.ui.library.grid_view import ClipCard
from steempeg.ui.message_dialog import steempeg_confirm_delete, steempeg_critical
from steempeg.ui import ui_theme as ut
from steempeg.ui.library.clips_viewport import _CLIP_SELECTION_PRIORITY_S
from steempeg.ui.library.clips_constants import _CLIP_CURED_ROLE


_CLIP_CARD_FADE_OUT_MS = 200


_CLIP_CARD_FADE_IN_MS = 220


_CLIP_CARD_CASCADE_STEP_MS = 16


_CLIP_CARD_CASCADE_MAX_MS = 140


_CLIP_CARD_CASCADE_WINDOW_S = 0.25


class LibrarySelectionContextMixin:
    """Mixin slice extracted from ``steempeg.ui.library.controller.LibraryMixin``."""

    @staticmethod
    def _folder_has_dash_recording(folder_path: str, max_depth: int = 4) -> bool:
        """True when a folder itself (within a few levels) contains DASH manifests/chunks."""
        from steempeg.library.scan import folder_has_dash_recording

        return folder_has_dash_recording(folder_path, max_depth=max_depth)

    @staticmethod
    def _is_steam_clip_container_folder(folder_path: str) -> bool:
        """Steam wrapper ``<appid>_<date>_<time>/clips/fg_…`` — not a clip itself."""
        if not folder_path or not os.path.isdir(folder_path):
            return False
        base = os.path.basename(folder_path).lower()
        if base.startswith(("clip_", "bg_", "fg_")):
            return False
        parts = base.split("_")
        if not (len(parts) == 3 and parts[0].isdigit() and len(parts[1]) == 8 and parts[2].isdigit()):
            return False
        for sub in ("clips", "video"):
            sub_path = os.path.join(folder_path, sub)
            if not os.path.isdir(sub_path):
                continue
            try:
                for item in os.listdir(sub_path):
                    if item.lower().startswith(("clip_", "bg_", "fg_")):
                        return True
            except OSError:
                pass
        return False

    @staticmethod
    def _is_clip_library_root(folder_path: str) -> bool:
        """Folder that groups recordings (``CLIPS``, ``clips``, …) — not a clip itself."""
        if not folder_path or not os.path.isdir(folder_path):
            return False
        base = os.path.basename(folder_path).lower()
        if base in ("clips", "video", "gamerecordings"):
            return True
        try:
            entries = [
                name
                for name in os.listdir(folder_path)
                if os.path.isdir(os.path.join(folder_path, name))
            ]
        except OSError:
            return False
        if not entries:
            return False
        steam_like = [n for n in entries if n.lower().startswith(("clip_", "bg_", "fg_"))]
        return len(steam_like) == len(entries)

    def _looks_like_single_clip_folder(self, folder_path: str) -> bool:
        if self._is_steam_clip_container_folder(folder_path):
            return False
        if self._is_clip_library_root(folder_path):
            return False
        name = os.path.basename(folder_path).lower()
        if name.startswith(("clip_", "bg_", "fg_")):
            return True
        return self._folder_has_dash_recording(folder_path)

    def _context_menu_clip_paths_table(self, pos) -> list:
        item = self.ui.table_clips.itemAt(pos)
        if not item:
            return []

        clicked_row = item.row()
        selected_rows = {idx.row() for idx in self.ui.table_clips.selectionModel().selectedRows()}
        if clicked_row in selected_rows and len(selected_rows) > 1:
            rows = sorted(selected_rows)
        else:
            rows = [clicked_row]

        paths = []
        seen = set()
        for row in rows:
            cell = self.ui.table_clips.item(row, 0)
            if not cell:
                continue
            path = cell.data(Qt.UserRole)
            if not path:
                continue
            norm = os.path.normpath(path)
            if norm in seen or not os.path.exists(path):
                continue
            seen.add(norm)
            paths.append(path)
        return paths

    def _context_menu_clip_paths_grid(self, pos) -> list:
        item = self.grid_clips.itemAt(pos)
        return self._context_menu_clip_paths_from_grid_item(item)

    def _context_menu_clip_paths_from_grid_item(self, item) -> list:
        """Resolve delete/open targets from a known grid item (no itemAt re-hit)."""
        if not item:
            return []

        clicked_path = item.data(Qt.UserRole + 1)
        selected_items = self.grid_clips.selectedItems()
        selected_paths = [
            it.data(Qt.UserRole + 1) for it in selected_items if it.data(Qt.UserRole + 1)
        ]

        if clicked_path in selected_paths and len(selected_paths) > 1:
            candidates = selected_paths
        else:
            candidates = [clicked_path]

        paths = []
        seen = set()
        for path in candidates:
            if not path:
                continue
            norm = os.path.normpath(path)
            if norm in seen or not os.path.exists(path):
                continue
            seen.add(norm)
            paths.append(path)
        return paths

    def _populate_library_context_menu(self, menu, clip_paths: list):
        count = len(clip_paths)
        if count == 0:
            return

        self._library_menu_queue_action = None
        self._library_menu_queue_paths = None

        queueable = [p for p in clip_paths if self._clip_can_queue(p)]

        if queueable:
            count_q = len(queueable)
            queue_label = "📋 Add to queue" if count_q == 1 else f"📋 Add to queue ({count_q})"
            action_queue = menu.addAction(queue_label)
            action_queue.setData("add_to_queue")
            if len(queueable) < len(clip_paths):
                action_queue.setToolTip(
                    "Unverified dead clips in the selection will be skipped"
                )
            action_queue.triggered.connect(
                lambda _checked=False, paths=list(queueable): self.add_clips_to_render_queue(paths)
            )
            self._library_menu_queue_action = action_queue
            self._library_menu_queue_paths = list(queueable)
            menu.hovered.connect(self._on_library_context_hovered)
            menu.aboutToShow.connect(self._on_library_context_shown)
            menu.aboutToHide.connect(self._on_library_context_hidden)

        self._populate_tags_submenu(menu, "clips", clip_paths)
        self._populate_note_menu_action(menu, "clips", clip_paths)

        menu.addSeparator()
        action_open = menu.addAction("📂 Open in folder")
        action_delete = menu.addAction("🗑️ Delete Clip" if count == 1 else f"🗑️ Delete Clips ({count})")

        if count == 1:
            clip_path = clip_paths[0]
            action_open.triggered.connect(lambda: self.open_clip_folder(clip_path))
            action_delete.triggered.connect(lambda: self.delete_clip(clip_path))
        else:
            paths = list(clip_paths)
            action_open.triggered.connect(lambda: self.open_clip_folders(paths))
            action_delete.triggered.connect(lambda: self.delete_clips(paths))

    def _clip_cards_for_keys(self, keys: set[str]) -> list:
        """Grid ClipCards whose clip path is in ``keys``."""
        if not keys or not hasattr(self, "grid_clips"):
            return []
        found = []
        for i in range(self.grid_clips.count()):
            item = self.grid_clips.item(i)
            if self._grid_item_clip_key(item) not in keys:
                continue
            card = self.grid_clips.itemWidget(item)
            if isinstance(card, ClipCard):
                found.append(card)
        return found

    def _arm_library_context_cards(self, paths: list) -> None:
        """Light every card the menu covers. A multi-selection lights all of them."""
        self._disarm_library_context_cards()
        keys = [self._clip_key(path) for path in paths if path]
        self._library_context_card_keys = keys
        for card in self._clip_cards_for_keys(set(keys)):
            card.set_context_target(True)

    def _context_menu_cards(self) -> list:
        keys = getattr(self, "_library_context_card_keys", None) or []
        return self._clip_cards_for_keys(set(keys))

    def _set_context_card_blink(self, blinking: bool) -> None:
        """Breathe every card in the open menu, not only the one under the cursor."""
        for card in self._context_menu_cards():
            card.set_context_blink(bool(blinking))
        for card in getattr(self, "_media_context_cards", None) or []:
            if not hasattr(card, "set_context_blink"):
                continue
            try:
                card.set_context_blink(bool(blinking))
            except RuntimeError:
                pass

    def _disarm_library_context_cards(self) -> None:
        keys = list(getattr(self, "_library_context_card_keys", None) or [])
        self._library_context_card_keys = []
        for card in self._clip_cards_for_keys(set(keys)):
            card.set_context_target(False)

    def _run_library_context_menu(self, menu, anchor, paths: list) -> None:
        """Show the menu. Every covered card stays lit until the menu closes."""
        self._arm_library_context_cards(paths)
        try:
            menu.exec(anchor)
        finally:
            self._disarm_library_context_cards()

    def _on_library_context_shown(self) -> None:
        QTimer.singleShot(0, self._peek_queue_if_cursor_on_add_action)

    def _peek_queue_if_cursor_on_add_action(self) -> None:
        action = getattr(self, "_library_menu_queue_action", None)
        paths = getattr(self, "_library_menu_queue_paths", None) or []
        if action is None or not paths:
            self._set_context_card_blink(False)
            return
        menu = action.parent()
        if not isinstance(menu, QMenu):
            return
        try:
            at = menu.actionAt(menu.mapFromGlobal(QCursor.pos()))
        except RuntimeError:
            return
        on_add = at is action
        self._set_context_card_blink(on_add)
        if on_add:
            self._peek_hover_queue_for_add(paths)

    def _on_library_context_hovered(self, action) -> None:
        target = getattr(self, "_library_menu_queue_action", None)
        paths = getattr(self, "_library_menu_queue_paths", None) or []
        on_add = target is not None and action is target
        self._set_context_card_blink(on_add)
        if on_add:
            self._peek_hover_queue_for_add(paths)
        else:
            self._clear_hover_queue_add_peek()

    def _on_library_context_hidden(self) -> None:
        self._library_menu_queue_action = None
        self._library_menu_queue_paths = None
        self._clear_hover_queue_add_peek()
        self._set_context_card_blink(False)

    def _peek_hover_queue_for_add(self, clip_paths: list) -> None:
        ctrl = getattr(self, "_queue_hover", None)
        if ctrl is not None and hasattr(ctrl, "peek_add_to_queue"):
            try:
                ctrl.peek_add_to_queue(list(clip_paths or []))
                return
            except RuntimeError:
                pass
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None and hasattr(panel, "set_add_peek"):
            try:
                panel.set_add_peek(list(clip_paths or []))
            except RuntimeError:
                pass

    def _clear_hover_queue_add_peek(self) -> None:
        ctrl = getattr(self, "_queue_hover", None)
        if ctrl is not None and hasattr(ctrl, "clear_add_peek"):
            try:
                ctrl.clear_add_peek()
                return
            except RuntimeError:
                pass
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None and hasattr(panel, "clear_add_peek"):
            try:
                panel.clear_add_peek()
            except RuntimeError:
                pass

    def sync_grid_from_table_selection(self):
        """Mirror multi-selection from the list into the grid."""
        if getattr(self, "_library_panel_mode", "clips") != "clips":
            return
        if not hasattr(self, 'grid_clips') or not hasattr(self.ui, 'table_clips'):
            return

        selected_keys = self._table_selected_clip_keys()

        self.grid_clips.blockSignals(True)
        self.grid_clips.clearSelection()
        for i in range(self.grid_clips.count()):
            item = self.grid_clips.item(i)
            if self._grid_item_clip_key(item) in selected_keys:
                item.setSelected(True)
        self.grid_clips.blockSignals(False)
        self._sync_grid_card_visuals()
        row = self.ui.table_clips.currentRow()
        if row >= 0:
            cell = self.ui.table_clips.item(row, 0)
            if cell:
                self._saved_clips_selection_path = cell.data(Qt.UserRole) or ""
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()

    def _sync_grid_card_visuals(self) -> None:
        """Paint selection on ClipCard widgets for every selected table row."""
        if not hasattr(self, 'grid_clips'):
            return
        selected_keys: set[str] = set()
        if (
            getattr(self, "_library_panel_mode", "clips") == "clips"
            and hasattr(self.ui, "table_clips")
        ):
            selected_keys = self._table_selected_clip_keys()
        prev = getattr(self, "_clips_visual_selected_rows", None)
        # Fast path: bookkeeping matches. Still scan for ghost rings — tab
        # restore / viewport rematerialize can leave `_selected` on a card
        # that bookkeeping no longer tracks.
        if prev == selected_keys:
            ghost = False
            for i in range(self.grid_clips.count()):
                item = self.grid_clips.item(i)
                if item is None:
                    continue
                card = self.grid_clips.itemWidget(item)
                if isinstance(card, ClipCard) and bool(
                    getattr(card, "_selected", False)
                ) != (self._grid_item_clip_key(item) in selected_keys):
                    ghost = True
                    break
            if not ghost:
                return
        for i in range(self.grid_clips.count()):
            item = self.grid_clips.item(i)
            if item is None:
                continue
            card = self.grid_clips.itemWidget(item)
            if not isinstance(card, ClipCard):
                continue
            want = self._grid_item_clip_key(item) in selected_keys
            if bool(getattr(card, "_selected", False)) != want:
                card.set_selected(want)
        self._clips_visual_selected_rows = set(selected_keys)
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()

    @staticmethod
    def _clip_key(path) -> str:
        return os.path.normcase(os.path.normpath(str(path))) if path else ""

    def _grid_item_clip_key(self, item) -> str:
        return self._clip_key(item.data(Qt.UserRole + 1)) if item is not None else ""

    def _table_selected_clip_keys(self) -> set[str]:
        """Selected clips by path — row ids drift whenever the table re-orders."""
        table = getattr(self.ui, "table_clips", None)
        sm = table.selectionModel() if table is not None else None
        if sm is None:
            return set()
        keys: set[str] = set()
        for idx in sm.selectedRows():
            cell = table.item(idx.row(), 0)
            key = self._clip_key(cell.data(Qt.UserRole)) if cell is not None else ""
            if key:
                keys.add(key)
        return keys

    def sync_table_from_grid_selection(self, *, keep_current_cell: bool = False) -> None:
        """Mirror multi-selection from the grid into the list."""
        if not hasattr(self, 'grid_clips') or not hasattr(self.ui, 'table_clips'):
            return

        selected_items = self.grid_clips.selectedItems()
        table = self.ui.table_clips
        if not selected_items:
            table.blockSignals(True)
            table.clearSelection()
            table.blockSignals(False)
            return

        wanted = {self._grid_item_clip_key(item) for item in selected_items}
        wanted.discard("")
        rows = []
        for row in range(table.rowCount()):
            cell = table.item(row, 0)
            if cell is not None and self._clip_key(cell.data(Qt.UserRole)) in wanted:
                rows.append(row)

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

    def _schedule_clips_selection_preview(self) -> None:
        """Open/load the selected clip after press anim + selection chrome.

        Clip open (XML / remux / MPV) is slow; it must not run on the mouse-press
        stack or even on the same tick as selection chrome. Delay past
        CARD_PRESS_DURATION_MS so the press scale can paint; a generation token
        drops stale loads when the user spam-clicks.

        Multi-select modifiers are checked here (not inside the deferred tick) so
        releasing Ctrl/Shift before the timer fires cannot thrash the preview.
        """
        if QApplication.keyboardModifiers() & self._MULTI_SELECT_MODIFIERS:
            self.update_playback_badge()
            self._update_start_button_label()
            return
        self._clips_preview_gen = getattr(self, "_clips_preview_gen", 0) + 1
        gen = self._clips_preview_gen
        # One frame lets the selection ring paint before clip open starts.
        delay_ms = 16
        QTimer.singleShot(delay_ms, lambda g=gen: self._run_clips_selection_preview(g))

    def _show_pending_clip_open_loading(self) -> None:
        """Card busy feedback just before deferred open work runs."""
        if not hasattr(self, "set_clip_open_loading"):
            return
        if not hasattr(self.ui, "table_clips"):
            return
        row = self.ui.table_clips.currentRow()
        if row < 0:
            return
        cell = self.ui.table_clips.item(row, 0)
        if cell is None:
            return
        path = cell.data(Qt.UserRole)
        if not path:
            return
        # Resolve from this path — never pass a stale `_selected_queue_job_id`
        # from a previous queue card (that painted % on the wrong hosts).
        job_id = None
        if hasattr(self, "_resolve_queue_job_for_library_clip"):
            job = self._resolve_queue_job_for_library_clip(path)
            if job is not None:
                job_id = job.id
        self.set_clip_open_loading(path, job_id=job_id)
        # Paint spinner before synchronous XML / remux / MPV work blocks the UI.
        if hasattr(self, "grid_clips") and self.grid_clips is not None:
            try:
                self.grid_clips.viewport().repaint()
            except RuntimeError:
                pass

    def _cancel_pending_clips_preview(self) -> None:
        """Bump the open-generation token and clear any card open-spinner."""
        self._clips_preview_gen = getattr(self, "_clips_preview_gen", 0) + 1
        self._clips_quality_gen = getattr(self, "_clips_quality_gen", 0) + 1
        self._preview_post_open_gen = getattr(self, "_preview_post_open_gen", 0) + 1
        self._timeline_markers_load_gen = getattr(self, "_timeline_markers_load_gen", 0) + 1
        self._clip_size_label_gen = getattr(self, "_clip_size_label_gen", 0) + 1
        # Invalidate in-flight MPV/remux/reveal work from a superseded click.
        self._media_switch_gen = getattr(self, "_media_switch_gen", 0) + 1
        self._pending_preview_post_open = None
        self._pending_quality_populate = None
        self._deferred_quality_populate = None
        self._pending_timeline_thumbs = None
        # Bumping media gen orphans the soft 800ms finish — clear BOTH gates here
        # or a cancelled rapid switch leaves _is_switching stuck and ignores clicks.
        self._is_switching = False
        self._awaiting_first_frame = False
        progressive = getattr(self, "_progressive_remux", None)
        if progressive is not None:
            try:
                _gen, job = progressive
                if hasattr(job, "abort"):
                    job.abort()
            except Exception:
                pass
            self._progressive_remux = None
        if hasattr(self, "_stop_timeline_thumb_batch"):
            try:
                self._stop_timeline_thumb_batch()
            except Exception:
                pass
        if hasattr(self, "_stop_timeline_markers_worker"):
            try:
                self._stop_timeline_markers_worker()
            except Exception:
                pass
        if hasattr(self, "clear_clip_open_loading"):
            self.clear_clip_open_loading()

    def _run_clips_selection_preview(self, gen: int) -> None:
        """Latest scheduled clip open wins; ignore superseded spam-clicks."""
        if gen != getattr(self, "_clips_preview_gen", 0):
            return
        # Spinner first (ends press-snapshot hide), then heavy open.
        self._show_pending_clip_open_loading()
        self.update_quality_options()

    def _defer_grid_select_item(self, item, event=None) -> None:
        """Schedule grid selection off the ClipCard mouse-press stack.

        Press anim + first paint must finish returning before table sync /
        purple ring / clip open. Capture modifiers now — keys may be released
        before the timer fires.
        """
        mods = self._event_modifiers(event)
        self._clips_card_select_gen = getattr(self, "_clips_card_select_gen", 0) + 1
        self._clips_selection_priority_until = time.monotonic() + _CLIP_SELECTION_PRIORITY_S
        # Invalidate any pending open immediately so spam-clicks don't start a
        # stale load while the new selection is still queued.
        self._cancel_pending_clips_preview()
        gen = self._clips_card_select_gen
        QTimer.singleShot(
            0, lambda g=gen, it=item, m=mods: self._run_deferred_grid_select(g, it, m)
        )

    def _run_deferred_grid_select(self, gen: int, item, mods) -> None:
        if gen != getattr(self, "_clips_card_select_gen", 0):
            return
        try:
            if item is None or not hasattr(self, "grid_clips") or self.grid_clips is None:
                return
            # Drop stale callbacks after a library rebuild destroyed the item.
            _ = item.data(Qt.UserRole)
        except RuntimeError:
            return
        self._grid_select_item(item, mods=mods)

    def _publish_grid_selection(self, *, update_preview: bool = True) -> None:
        """Mirror grid selection into the table; reload preview only on plain LMB clicks."""
        if not self._clips_library_accepts_selection():
            return
        if getattr(self, "_library_panel_mode", "clips") != "clips":
            return
        if hasattr(self, "_clear_rendered_selection_visual"):
            self._clear_rendered_selection_visual()
        self._saved_rendered_selection_path = ""
        if not self.grid_clips.selectedItems():
            self.sync_table_from_grid_selection()
            self._sync_grid_card_visuals()
            return
        self.sync_table_from_grid_selection(keep_current_cell=not update_preview)
        # Selection chrome first — do not wait on generate_and_play_preview.
        self._sync_grid_card_visuals()
        if hasattr(self, "grid_clips") and self.grid_clips is not None:
            # Paint the purple ring before the delayed clip open starts.
            self.grid_clips.viewport().repaint()
        row = self.ui.table_clips.currentRow()
        if row >= 0:
            cell = self.ui.table_clips.item(row, 0)
            if cell:
                self._saved_clips_selection_path = cell.data(Qt.UserRole) or ""
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps()
        if update_preview and hasattr(self.ui, 'table_clips') and self.ui.table_clips.currentRow() >= 0:
            self._schedule_clips_selection_preview()
        else:
            # Multi-select / no preview — drop any pending open from a prior plain click.
            self._cancel_pending_clips_preview()

    def _on_clips_table_item_clicked(self, item) -> None:
        """Re-click on the already-selected table row is a no-op (clip already open)."""
        return

    def _list_widget_item_index(self, list_widget, item) -> int:
        """Linear list index — QListWidget::row() is wrong in multi-column IconMode."""
        if item is None:
            return -1
        return list_widget.indexFromItem(item).row()

    @staticmethod
    def _event_modifiers(event=None):
        mods = QApplication.keyboardModifiers()
        if event is not None:
            mods |= event.modifiers()
        return mods

    def _table_apply_click_modifiers(self, table, pos, mods) -> None:
        """Ctrl/Alt toggle or Shift-range select a table row (Ctrl/Alt/Shift+LMB)."""
        if table is None:
            return
        index = table.indexAt(pos)
        if not index.isValid():
            return
        sm = table.selectionModel()
        model = table.model()
        if sm is None or model is None:
            return
        if (mods & self._TOGGLE_SELECT_MODIFIERS) and not (mods & Qt.ShiftModifier):
            sm.select(
                index,
                QItemSelectionModel.SelectionFlag.Toggle
                | QItemSelectionModel.SelectionFlag.Rows,
            )
            sm.setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
            return
        if mods & Qt.ShiftModifier:
            from PySide6.QtCore import QItemSelection

            anchor = table.currentIndex()
            if not anchor.isValid():
                anchor = index
            lo, hi = sorted((anchor.row(), index.row()))
            selection = QItemSelection()
            last_col = max(0, table.columnCount() - 1)
            for row in range(lo, hi + 1):
                if table.isRowHidden(row):
                    continue
                selection.select(model.index(row, 0), model.index(row, last_col))
            sm.select(
                selection,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows,
            )
            sm.setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)

    def _grid_select_item(
        self, item, event=None, *, force_single: bool = False, mods=None
    ) -> None:
        """LMB selection for grid cards — setItemWidget breaks default Qt hit-testing."""
        if not self._clips_library_accepts_selection():
            return
        grid = self.grid_clips
        if mods is None:
            mods = self._event_modifiers(event)
        if force_single:
            mods = Qt.NoModifier

        is_multi = bool(mods & self._MULTI_SELECT_MODIFIERS) and not force_single
        update_preview = not is_multi
        idx = self._list_widget_item_index(grid, item)

        self._grid_select_in_progress = True
        try:
            grid.blockSignals(True)
            if mods & self._TOGGLE_SELECT_MODIFIERS:
                item.setSelected(not item.isSelected())
            elif mods & Qt.ShiftModifier:
                anchor_idx = getattr(self, '_grid_anchor_index', -1)
                if anchor_idx < 0:
                    anchor_idx = idx
                lo, hi = sorted((anchor_idx, idx))
                grid.clearSelection()
                for i in range(lo, hi + 1):
                    row_item = grid.item(i)
                    if row_item and not row_item.isHidden():
                        row_item.setSelected(True)
            else:
                # Already the open clip — ignore the click (no reload) unless the
                # first-frame / switching gate is stuck (Linux rapid-switch hang).
                # Queue encode must not count as «open»: it used to stamp
                # ``_preview_clip_path`` while the idle poster stayed up, so this
                # guard swallowed every re-click until a queue card was activated.
                clip_path = item.data(Qt.UserRole + 1)
                if (
                    update_preview
                    and clip_path
                    and hasattr(self, "_norm_clip_path_key")
                    and self._norm_clip_path_key(clip_path)
                    == self._norm_clip_path_key(
                        getattr(self, "_preview_clip_path", None)
                    )
                ):
                    really_open = False
                    if hasattr(self, "_is_clip_actively_previewing"):
                        try:
                            really_open = bool(
                                self._is_clip_actively_previewing(clip_path)
                            )
                        except Exception:
                            really_open = False
                    elif hasattr(self, "_player_has_open_clip"):
                        try:
                            really_open = bool(self._player_has_open_clip())
                        except Exception:
                            really_open = False
                    stuck = bool(
                        getattr(self, "_is_switching", False)
                        or getattr(self, "_awaiting_first_frame", False)
                    )
                    if stuck:
                        logging.info(
                            "Same-clip re-click while switch stuck — "
                            "clearing gates and reopening: %s",
                            clip_path,
                        )
                        if hasattr(self, "_clear_preview_switch_gates"):
                            self._clear_preview_switch_gates()
                        else:
                            self._is_switching = False
                            self._awaiting_first_frame = False
                        # Fall through to reload so timeline/thumbs recover.
                    elif (
                        really_open
                        and hasattr(self, "_queue_is_active")
                        and self._queue_is_active()
                        and hasattr(self, "render_queue")
                        and self.render_queue.find_by_clip_path(clip_path)
                    ):
                        # Queued clip (including duplicates): let the normal
                        # selection path activate its remembered queue job.
                        logging.info(
                            "Same-clip library click while queued — "
                            "activating queue job: %s",
                            clip_path,
                        )
                    elif really_open:
                        logging.debug(
                            "Same-clip click ignored (already previewing): %s",
                            clip_path,
                        )
                        item.setSelected(True)
                        grid.blockSignals(False)
                        self._grid_select_in_progress = False
                        if hasattr(self, "_sync_grid_card_visuals"):
                            self._sync_grid_card_visuals()
                        return
                    else:
                        logging.info(
                            "Same-clip path stamped but player idle — opening: %s",
                            clip_path,
                        )
                        # Fall through to open for real.
                grid.clearSelection()
                item.setSelected(True)

            if not (mods & self._MULTI_SELECT_MODIFIERS):
                self._grid_anchor_index = idx
                self._grid_anchor_item = item

            grid.blockSignals(False)
        finally:
            self._grid_select_in_progress = False

        self._publish_grid_selection(update_preview=update_preview)

    def _handle_grid_card_context_menu(self, item, event) -> None:
        # RMB only opens the menu (multi-select is Ctrl/Alt/Shift+LMB).
        # Prefer the known card item — itemAt(mapFromGlobal) misses the first
        # filtered / top-row card when the hit lands on chrome, gap, or badge.
        if not self._clips_library_accepts_selection():
            return
        if hasattr(self, "stop_clip_card_hover_preview"):
            self.stop_clip_card_hover_preview()
        clip_paths = self._context_menu_clip_paths_from_grid_item(item)
        if not clip_paths:
            viewport_pos = self.grid_clips.viewport().mapFromGlobal(
                event.globalPosition().toPoint()
            )
            clip_paths = self._context_menu_clip_paths_grid(viewport_pos)
        if not clip_paths:
            return

        menu = QMenu(self.grid_clips)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())
        self._populate_library_context_menu(menu, clip_paths)
        self._run_library_context_menu(
            menu,
            event.globalPosition().toPoint(),
            clip_paths,
        )

    def _handle_grid_viewport_press(self, event) -> bool:
        if not self._clips_library_accepts_selection():
            return True
        if event.button() != Qt.LeftButton:
            return False

        pos = event.position().toPoint()
        item = self.grid_clips.itemAt(pos)
        if item is None:
            # Clicking empty space inside the grid keeps the current selection
            # (the purple outline stays); only clicking another card changes it.
            return True

        card = self.grid_clips.itemWidget(item)
        if card is None:
            card = self._materialize_clip_grid_item(item)
        if card is not None:
            card.begin_external_press(event.globalPosition().toPoint(), event.modifiers())
        return True

    def show_grid_context_menu(self, pos):
        """ Pop-up menu for the grid """
        if not self._clips_library_accepts_selection():
            return
        clip_paths = self._context_menu_clip_paths_grid(pos)
        if not clip_paths:
            return

        # Keep QMenu's own native popup flags (Qt.Popup). Overriding them with a
        # translucent frameless window made the menu a layered top-level that
        # wouldn't close on focus loss and slid behind the main window.
        menu = QMenu(self.grid_clips)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())

        self._populate_library_context_menu(menu, clip_paths)
        self._run_library_context_menu(
            menu,
            self.grid_clips.viewport().mapToGlobal(pos),
            clip_paths,
        )

    def show_clip_context_menu(self, pos):
        """ Pop-up menu for a standard list (List/Table) """
        if not self._clips_library_accepts_selection():
            return
        clip_paths = self._context_menu_clip_paths_table(pos)
        if not clip_paths:
            return

        # See show_grid_context_menu: keep the native Qt.Popup flags so the menu
        # closes correctly instead of lingering behind the window.
        menu = QMenu(self.ui.table_clips)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())

        self._populate_library_context_menu(menu, clip_paths)
        self._run_library_context_menu(
            menu,
            self.ui.table_clips.viewport().mapToGlobal(pos),
            clip_paths,
        )

    def open_clip_folder(self, clip_path):
        """Open the clip folder in the file manager with the clip folder selected."""
        from steempeg.infra.paths import reveal_in_file_manager

        try:
            reveal_in_file_manager(clip_path)
        except Exception as e:
            logging.error(f"Failed to open folder: {e}")

    def open_clip_folders(self, clip_paths) -> None:
        """Reveal several clips at once — one Explorer window per parent, all selected."""
        from steempeg.infra.paths import reveal_many_in_file_manager

        try:
            reveal_many_in_file_manager(list(clip_paths))
        except Exception as e:
            logging.error(f"Failed to open folders: {e}")

    def _rmtree_clip_folder(self, clip_path: str, *, attempts: int = 6) -> None:
        """``shutil.rmtree`` with release + short retries for WinError 32 locks."""
        import time

        if not clip_path or not os.path.exists(clip_path):
            return

        last_exc: Exception | None = None
        for attempt in range(max(1, attempts)):
            try:
                shutil.rmtree(clip_path)
                return
            except FileNotFoundError:
                return
            except OSError as exc:
                last_exc = exc
                winerr = getattr(exc, "winerror", None)
                # 32 = sharing violation; 5 = access denied (sometimes same lock family)
                if winerr not in (32, 5) and not isinstance(exc, PermissionError):
                    raise
                logging.warning(
                    "Delete clip retry %s/%s after lock: %s",
                    attempt + 1,
                    attempts,
                    exc,
                )
                if hasattr(self, "release_media_before_delete"):
                    self.release_media_before_delete(clip_path)
                app = QApplication.instance()
                if app is not None:
                    app.processEvents()
                time.sleep(0.05 * (attempt + 1))
        if last_exc is not None:
            raise last_exc

    def delete_clip(self, clip_path):
        """ Prompts for confirmation and deletes the clip folder permanently. """
        self.delete_clips([clip_path])

    def delete_clips(self, clip_paths) -> None:
        """One confirmation, then delete every clip folder and fade their cards together."""
        clip_paths = [p for p in clip_paths if p]
        if not clip_paths:
            return
        count = len(clip_paths)
        confirm = True
        try:
            from steempeg.ui.settings_prefs import load_confirm_before_delete

            settings = {}
            if hasattr(self, "load_user_settings"):
                settings = self.load_user_settings() or {}
            confirm = load_confirm_before_delete(settings)
        except Exception:
            confirm = True
        if count == 1:
            title, question = "Delete Clip", "Are you sure you want to delete this clip?"
            detail = "This will permanently delete the folder and all its contents.\nThis cannot be undone!"
        else:
            title, question = "Delete Clips", f"Are you sure you want to delete {count} clips?"
            detail = "This will permanently delete their folders and all contents.\nThis cannot be undone!"
        if confirm and not steempeg_confirm_delete(self.ui, title, question, detail=detail):
            return

        deleted: list[str] = []
        failures: list[tuple[str, Exception]] = []
        for clip_path in clip_paths:
            try:
                self._delete_clip_folder_now(clip_path)
                deleted.append(clip_path)
            except Exception as e:
                logging.error(f"Failed to delete clip {clip_path}: {e}")
                failures.append((clip_path, e))

        if deleted:
            # Surgical UI drop — full scan_clips() re-applied filters mid-rebuild and
            # looked like “only ~20 clips” until Refresh wiped the filter.
            if hasattr(self, "_remove_library_clip_paths_from_ui"):
                def _drop_from_ui() -> None:
                    try:
                        self._remove_library_clip_paths_from_ui(deleted)
                        live = getattr(self, "_clip_live_paths", None)
                        if isinstance(live, set):
                            for path in deleted:
                                live.discard(os.path.normcase(os.path.normpath(path)))
                        if hasattr(self, "reapply_saved_library_filters"):
                            self.reapply_saved_library_filters()
                        if hasattr(self, "_persist_clips_library_snapshot"):
                            try:
                                self._persist_clips_library_snapshot()
                            except Exception:
                                logging.debug("Clip snapshot persist after delete failed", exc_info=True)
                    except Exception:
                        logging.exception("Library UI drop after delete failed")

                self._fade_out_clip_cards(deleted, _drop_from_ui)
            else:
                self.scan_clips()

            if hasattr(self.ui, 'label_short_summary'):
                if hasattr(self, "_sync_queue_player_and_dash_chrome"):
                    self._sync_queue_player_and_dash_chrome()
                elif hasattr(self, 'reset_bottom_summary'):
                    self.reset_bottom_summary()
            if hasattr(self.ui, 'label_detailed_summary'):
                self.ui.label_detailed_summary.setText("Waiting for clip selection...")

        if failures:
            if len(failures) == 1:
                message = (
                    "Failed to delete the clip.\nIt might be in use by another program.\n\n"
                    f"{failures[0][1]}"
                )
            else:
                names = "\n".join(os.path.basename(os.path.normpath(p)) for p, _ in failures[:8])
                more = f"\n…and {len(failures) - 8} more" if len(failures) > 8 else ""
                message = (
                    f"Failed to delete {len(failures)} of {count} clips.\n"
                    f"They might be in use by another program.\n\n{names}{more}"
                )
            steempeg_critical(self.ui, "Error", message)

    def _delete_clip_folder_now(self, clip_path: str) -> None:
        """Release media, purge cache, remove the folder and forget per-clip state."""
        # Unload + kill sniper/thumbs first — Windows won't delete held .m4s.
        if hasattr(self, "release_media_before_delete"):
            self.release_media_before_delete(clip_path)

        try:
            from steempeg.infra.media_cache import purge_clip_media_cache

            purge_clip_media_cache(getattr(self, "cache_dir", None), clip_path)
        except Exception:
            logging.exception("Clip media-cache purge failed")

        self._rmtree_clip_folder(clip_path)
        logging.info(f"Deleted clip folder: {clip_path}")
        if hasattr(self, "_on_queue_source_removed"):
            self._on_queue_source_removed(clip_path)
        norm = os.path.normpath(clip_path)
        if hasattr(self, "_clear_salvage_verified"):
            self._clear_salvage_verified(clip_path)
        if hasattr(self.ui, "table_clips"):
            for row in range(self.ui.table_clips.rowCount()):
                item = self.ui.table_clips.item(row, 0)
                if item and item.data(Qt.UserRole) and os.path.normpath(item.data(Qt.UserRole)) == norm:
                    item.setData(_CLIP_CURED_ROLE, False)
                    break
        salvaged = getattr(self, "_salvaged_clips", {})
        if norm in salvaged:
            del salvaged[norm]

    def _visible_grid_card(self, grid, item):
        if item is None or item.isHidden():
            return None
        card = grid.itemWidget(item)
        if card is None or not card.isVisible() or card.visibleRegion().isEmpty():
            return None
        return card

    def run_filter_with_card_fade(self, apply_grid) -> None:
        """Fade out grid cards the table just hid, run *apply_grid*, then fade in newcomers."""
        grid = getattr(self, "grid_clips", None)
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if grid is None or table is None or not grid.isVisible():
            apply_grid()
            return
        hidden_now = set()
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            path = item.data(Qt.UserRole) if item is not None else None
            if path and table.isRowHidden(row):
                hidden_now.add(os.path.normcase(os.path.normpath(str(path))))
        before_visible = set()
        leaving = []
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None or item.isHidden():
                continue
            path = str(item.data(Qt.UserRole + 1) or "")
            if not path:
                continue
            key = os.path.normcase(os.path.normpath(path))
            before_visible.add(key)
            if key in hidden_now:
                leaving.append(path)

        def _then() -> None:
            apply_grid()
            QTimer.singleShot(0, lambda: self._fade_in_clip_cards(before_visible))

        if leaving:
            self._fade_out_clip_cards(leaving, _then, restore=True)
        else:
            _then()

    def _fade_in_clip_cards(self, skip_keys) -> None:
        grid = getattr(self, "grid_clips", None)
        if grid is None or not grid.isVisible():
            return
        for i in range(grid.count()):
            item = grid.item(i)
            card = self._visible_grid_card(grid, item)
            if card is None or card.graphicsEffect() is not None:
                continue
            path = str(item.data(Qt.UserRole + 1) or "")
            if not path or os.path.normcase(os.path.normpath(path)) in skip_keys:
                continue
            effect = QGraphicsOpacityEffect(card)
            effect.setOpacity(0.0)
            card.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", card)
            anim.setDuration(_CLIP_CARD_FADE_IN_MS)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda c=card: self._clear_card_fade(c))
            card._fade_in_anim = anim
            anim.start()

    def _fade_in_new_card(self, card, item) -> None:
        """Freshly printed on-screen cards appear in a short cascade instead of popping."""
        # Scan inserts arrive throughout the fade. Keep the first painted shelf
        # opaque while Full / Quick is still appending rows behind it.
        if getattr(self, "_clips_scan_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        if grid is None or not grid.isVisible():
            return
        try:
            if not grid.viewport().rect().intersects(grid.visualItemRect(item)):
                return
        except RuntimeError:
            return
        scrolling = bool(getattr(self, "_clips_scroll_active", False))
        if getattr(self, "_clips_progressive_active", False):
            delay = 0 if scrolling else self._clip_card_cascade_delay_ms()
            card.reveal_card(delay)
            reveals = getattr(self, "_clips_revealing_thumbnails", None)
            if reveals is not None:
                reveals.add(card)
            return
        if scrolling:
            return
        delay = self._clip_card_cascade_delay_ms()

        effect = QGraphicsOpacityEffect(card)
        effect.setOpacity(0.0)
        card.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", card)
        anim.setDuration(_CLIP_CARD_FADE_IN_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda c=card: self._clear_card_fade(c))
        card._fade_in_anim = anim
        QTimer.singleShot(delay, anim, anim.start)

    def _clip_card_cascade_delay_ms(self) -> int:
        now = time.monotonic()
        last, count = getattr(self, "_card_fade_burst", (0.0, 0))
        count = count + 1 if now - last < _CLIP_CARD_CASCADE_WINDOW_S else 0
        self._card_fade_burst = (now, count)
        return min(count * _CLIP_CARD_CASCADE_STEP_MS, _CLIP_CARD_CASCADE_MAX_MS)

    @staticmethod
    def _clear_card_fade(card) -> None:
        try:
            card.setGraphicsEffect(None)
            card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        except RuntimeError:
            pass

    def _fade_out_clip_cards(self, clip_paths, on_done, *, restore: bool = False) -> None:
        """Fade the on-screen grid ClipCards for *clip_paths*, then run *on_done* once.

        Cards that aren't visible (List view, filtered, scrolled away, not
        materialized yet) are skipped; with none visible *on_done* runs right away.
        ``restore`` clears the fade after *on_done* — for cards that are only
        hidden (filter) and may come back.
        """
        grid = getattr(self, "grid_clips", None)
        cards = []
        if grid is not None and grid.isVisible():
            wanted = {os.path.normcase(os.path.normpath(p)) for p in clip_paths}
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None or item.isHidden():
                    continue
                path = str(item.data(Qt.UserRole + 1) or "")
                if path and os.path.normcase(os.path.normpath(path)) in wanted:
                    card = self._visible_grid_card(grid, item)
                    if card is not None:
                        cards.append(card)
        if not cards:
            on_done()
            return
        pending = [len(cards)]

        def _one_done() -> None:
            pending[0] -= 1
            if pending[0] == 0:
                on_done()
                if restore:
                    for card in cards:
                        self._clear_card_fade(card)

        for card in cards:
            card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            effect = QGraphicsOpacityEffect(card)
            card.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", card)
            anim.setDuration(_CLIP_CARD_FADE_OUT_MS)
            anim.setStartValue(1.0)
            anim.setEndValue(0.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(_one_done)
            card._fade_out_anim = anim
            anim.start()
