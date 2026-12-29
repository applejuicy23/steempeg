"""Custom export preset manager CRUD, favourite pinning, and panel application."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import json
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit


class RenderExportPresetsMixin:
    """Mixin slice extracted from ``steempeg.ui.render_controller.RenderMixin``."""

    def _export_preset_expanded_names(self) -> set[str]:
        names = getattr(self, "_export_preset_expanded", None)
        if names is None:
            names = set()
            self._export_preset_expanded = names
        return names

    def _export_preset_search_text(self) -> str:
        edit = getattr(self.ui, "preset_search_edit", None)
        if edit is None:
            return ""
        return (edit.text() or "").strip()

    def _list_selected_export_preset_name(self) -> str:
        """Name from the selected list row only (Delete / Update target)."""
        lst = getattr(self.ui, "preset_list", None)
        if lst is None or lst.currentItem() is None:
            return ""
        item = lst.currentItem()
        raw = item.data(Qt.ItemDataRole.UserRole)
        if raw:
            text = str(raw).strip()
            # Section / Standard rows are not Custom recipes.
            if text.startswith("__"):
                return ""
            return text
        # Fallback for plain text rows (strip favourite star prefix).
        text = (item.text() or "").strip()
        if text.startswith("★ "):
            text = text[2:].strip()
        return text

    def refresh_export_presets_list(self) -> None:

        from PySide6.QtWidgets import QListWidgetItem

        from steempeg.render.export_presets import (
            format_preset_summary,
            get_preset_settings,
            list_preset_names,
            load_favourite_names,
            load_presets_map,
        )
        from steempeg.render.quality_presets import (
            TARGET_FILE_SIZE_LABEL,
            build_quality_presets,
            original_quality_label,
        )
        from steempeg.ui.render_panel import (
            PresetListRow,
            PresetSectionHeader,
            StandardPresetRow,
        )

        lst = getattr(self.ui, "preset_list", None)
        if lst is None:
            return
        from steempeg.ui.widgets.preset_apply_button import preset_apply_state

        apply_state = preset_apply_state(self)
        apply_state.watch_settings()
        selected = self._list_selected_export_preset_name()
        search_raw = self._export_preset_search_text()
        search = search_raw.lower()
        # Fingerprint before widget rebuild — open paths call this every show.
        presets_map = load_presets_map(self.load_user_settings)
        fav_set = set(load_favourite_names(self.load_user_settings))
        expanded = self._export_preset_expanded_names()
        known = set(presets_map.keys())
        expanded.intersection_update(known)
        names = list_preset_names(self.load_user_settings, search=search_raw)
        max_h = int(getattr(self, "current_orig_height", 0) or 0)
        standard_labels = [original_quality_label(max_h if max_h > 0 else None)]
        ladder_h = max_h if max_h > 0 else 1080
        standard_labels.extend(
            label for label, _h in build_quality_presets(ladder_h)
        )
        # Target lives under Custom (built-in hybrid) — not in the Standard ladder.
        show_target = True
        if search:
            standard_labels = [s for s in standard_labels if search in s.lower()]
            show_target = search in TARGET_FILE_SIZE_LABEL.lower()
        try:
            presets_blob = json.dumps(presets_map, sort_keys=True, default=str)
        except (TypeError, ValueError):
            presets_blob = repr(presets_map)
        fp = (
            search,
            selected,
            tuple(standard_labels),
            show_target,
            tuple(names),
            frozenset(fav_set),
            frozenset(expanded),
            presets_blob,
            max_h,
        )
        expected_rows = (
            2 + len(standard_labels) + (1 if show_target else 0) + len(names)
        )
        if (
            getattr(self, "_export_presets_list_fp", None) == fp
            and lst.count() == expected_rows
        ):
            return
        self._export_presets_list_fp = fp

        lst.blockSignals(True)
        lst.clear()

        def _add_section(title: str) -> None:
            item = QListWidgetItem()
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setData(Qt.ItemDataRole.UserRole, f"__section__:{title}")
            header = PresetSectionHeader(title)
            lst.addItem(item)
            lst.setItemWidget(item, header)
            item.setSizeHint(header.preferred_size_hint())

        def _add_standard(label: str) -> None:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, f"__standard__:{label}")
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            )
            row = StandardPresetRow(
                label,
                on_apply=self.apply_standard_quality_to_panel,
            )
            apply_state.register(row._apply, ("standard", label))
            lst.addItem(item)
            lst.setItemWidget(item, row)
            item.setSizeHint(row.preferred_size_hint())

        _add_section("Standard")
        for label in standard_labels:
            _add_standard(label)

        _add_section("Custom")
        if show_target:
            _add_standard(TARGET_FILE_SIZE_LABEL)
        for name in names:
            summary = format_preset_summary(
                get_preset_settings(name, self.load_user_settings)
            )
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setToolTip(summary)
            row = PresetListRow(
                name,
                summary=summary,
                is_favourite=name in fav_set,
                expanded=name in expanded,
                on_select=self._select_export_preset_by_name,
                on_toggle_fav=self.toggle_export_preset_favourite_from_ui,
                on_toggle_expand=self._toggle_export_preset_row_expanded,
                on_apply=self.apply_export_preset_to_panel,
                on_edit=self.edit_export_preset_in_editor,
                on_update=self.update_export_preset_from_ui,
                on_rename=self.rename_export_preset_from_ui,
                on_duplicate=self.duplicate_export_preset_from_ui,
                on_delete=self.delete_export_preset_from_ui,
            )
            apply_state.register(row._apply, ("custom", name))
            lst.addItem(item)
            lst.setItemWidget(item, row)
            item.setSizeHint(row.preferred_size_hint())
        lst.blockSignals(False)

        if selected and not str(selected).startswith("__"):
            for i in range(lst.count()):
                it = lst.item(i)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == selected:
                    lst.setCurrentItem(it)
                    break

        self._sync_export_preset_selection_chrome()
        # Keep Video Settings Custom section in sync (not on expand-only rebuilds).
        quality_fp = (tuple(names), frozenset(fav_set), max_h)
        if getattr(self, "_quality_combo_custom_fp", None) != quality_fp:
            self._quality_combo_custom_fp = quality_fp
            preserve = ""
            if hasattr(self.ui, "combo_quality"):
                preserve = self.ui.combo_quality.currentText()
            self._rebuild_quality_preset_combo(
                max_height=max_h,
                preserve_text=preserve,
            )

    def _toggle_export_preset_row_expanded(self, name: str) -> None:
        key = (name or "").strip()
        if not key:
            return
        self._select_export_preset_by_name(key)
        expanded = self._export_preset_expanded_names()
        if key in expanded:
            expanded.discard(key)
        else:
            expanded.add(key)
        lst = getattr(self.ui, "preset_list", None)
        if lst is None:
            return
        for i in range(lst.count()):
            it = lst.item(i)
            if it is None or it.data(Qt.ItemDataRole.UserRole) != key:
                continue
            row = lst.itemWidget(it)
            if row is not None and hasattr(row, "set_expanded"):
                row.set_expanded(key in expanded)
                it.setSizeHint(row.preferred_size_hint())
            break

    def _select_export_preset_by_name(self, name: str) -> None:
        lst = getattr(self.ui, "preset_list", None)
        if lst is None:
            return
        for i in range(lst.count()):
            it = lst.item(i)
            if it is not None and it.data(Qt.ItemDataRole.UserRole) == name:
                lst.setCurrentItem(it)
                return
        # Not in filtered list — clear search and retry.
        search = getattr(self.ui, "preset_search_edit", None)
        if search is not None and (search.text() or "").strip():
            search.blockSignals(True)
            search.clear()
            search.blockSignals(False)
            self.refresh_export_presets_list()
            for i in range(lst.count()):
                it = lst.item(i)
                if it is not None and it.data(Qt.ItemDataRole.UserRole) == name:
                    lst.setCurrentItem(it)
                    break

    def _sync_export_preset_selection_chrome(self) -> None:
        # Row widgets carry their own actions; selection only drives the name field.
        return

    def _on_export_preset_selection_changed(self) -> None:
        edit = getattr(self.ui, "preset_name_edit", None)
        name = self._list_selected_export_preset_name()
        if edit is not None and name:
            edit.setText(name)

    def _selected_export_preset_name(self) -> str:
        """Name field first (Save as new), else selected list row."""
        edit = getattr(self.ui, "preset_name_edit", None)
        if edit is not None:
            typed = (edit.text() or "").strip()
            if typed:
                return typed
        return self._list_selected_export_preset_name()

    def _set_preset_status(self, text: str) -> None:
        label = getattr(self.ui, "preset_status_label", None)
        if label is not None:
            label.setText(text or "")

    def _persist_render_settings_quiet(self) -> None:
        if self._desktop_queue_settings_job() is not None:
            return
        try:
            from steempeg.ui.portable.sheets import persist_render_settings

            persist_render_settings(self)
        except Exception:
            pass

    def _prompt_export_preset_rename(self, current: str) -> str | None:
        """Steempeg-chrome rename prompt. Returns new name or None if cancelled."""
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton

        from steempeg.ui.message_dialog import _BTN_PRIMARY, _BTN_SECONDARY, dialog_theme
        from steempeg.ui.widgets.dialog_chrome import SteempegDialog

        theme = dialog_theme(self.ui)
        dlg = SteempegDialog("Rename preset", self.ui, **theme)
        from steempeg.ui.ui_density import scaled_dialog_size

        mw, mh = scaled_dialog_size(380, 160, parent=self.ui)
        dlg.setMinimumSize(mw, mh)
        dlg.resize(*scaled_dialog_size(400, 170, parent=self.ui))

        root = dlg.content_layout
        tip = QLabel(f"Rename “{current}”")
        tip.setStyleSheet(
            "color: #cfcfcf; background: transparent; font-size: 12px;"
            f" font-family: {tok.FONT_APP};"
        )
        tip.setWordWrap(True)
        root.addWidget(tip)

        edit = QLineEdit(current)
        edit.setStyleSheet(
            "QLineEdit { background-color: #2a2a2a; color: #e8e8e8; border: 1px solid #444;"
            " border-radius: 8px; padding: 8px 10px; font-weight: bold; }"
            " QLineEdit:focus { border: 1px solid #8e7cc3; }"
        )
        edit.selectAll()
        root.addWidget(edit)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.setStyleSheet(_BTN_SECONDARY)
        btn_cancel.clicked.connect(dlg.reject)
        actions.addWidget(btn_cancel)
        actions.addStretch(1)
        btn_ok = QPushButton("Rename")
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.setStyleSheet(_BTN_PRIMARY)
        btn_ok.clicked.connect(dlg.accept)
        actions.addWidget(btn_ok)
        root.addLayout(actions)

        edit.returnPressed.connect(dlg.accept)
        if dlg.exec() != dlg.DialogCode.Accepted:
            return None
        return (edit.text() or "").strip() or None

    def create_export_preset_in_editor(self) -> None:
        """Open the mini-editor to author a new Custom preset."""
        from steempeg.ui.preset_mini_editor import open_preset_mini_editor

        key = open_preset_mini_editor(self)
        if not key:
            return
        self.refresh_export_presets_list()
        self._select_export_preset_by_name(key)
        edit = getattr(self.ui, "preset_name_edit", None)
        if edit is not None:
            edit.setText(key)
        self._set_preset_status(f"Created “{key}” in the mini-editor.")

    def edit_export_preset_in_editor(self, name: str | None = None) -> None:
        """Open the mini-editor for an existing Custom preset."""
        from steempeg.ui.message_dialog import steempeg_warning
        from steempeg.ui.preset_mini_editor import open_preset_mini_editor

        selected = (name or "").strip() or self._list_selected_export_preset_name()
        if not selected:
            steempeg_warning(
                self.ui,
                "Edit preset",
                "Select a saved Custom preset in the list first.",
            )
            return
        key = open_preset_mini_editor(self, edit_name=selected)
        if not key:
            return
        expanded = self._export_preset_expanded_names()
        if selected in expanded and key != selected:
            expanded.discard(selected)
            expanded.add(key)
        self.refresh_export_presets_list()
        self._select_export_preset_by_name(key)
        edit = getattr(self.ui, "preset_name_edit", None)
        if edit is not None:
            edit.setText(key)
        self._set_preset_status(f"Updated “{key}” in the mini-editor.")

    def save_export_preset_from_ui(self) -> None:
        from steempeg.render.export_presets import load_presets_map, save_preset
        from steempeg.ui.message_dialog import steempeg_information, steempeg_question, steempeg_warning
        from steempeg.ui.render_job_builder import snapshot_settings_from_ui

        name = self._selected_export_preset_name()
        if not name:
            steempeg_warning(
                self.ui,
                "Save preset",
                "Enter a name for the preset first.",
            )
            return
        existing = load_presets_map(self.load_user_settings)
        if name in existing:
            if not steempeg_question(
                self.ui,
                "Overwrite preset?",
                f"“{name}” already exists. Overwrite it with the current panel settings?",
            ):
                return
        try:
            key = save_preset(
                name,
                snapshot_settings_from_ui(self),
                load_settings=self.load_user_settings,
                save_settings=self.save_user_settings,
            )
        except ValueError as exc:
            steempeg_warning(self.ui, "Save preset", str(exc))
            return
        self.refresh_export_presets_list()
        self._select_export_preset_by_name(key)
        self._set_preset_status(f"Saved preset “{key}”.")
        steempeg_information(self.ui, "Preset saved", f"Saved “{key}”.")
        self._persist_render_settings_quiet()

    def update_export_preset_from_ui(self, name: str | None = None) -> None:
        """Overwrite a saved preset from the live panel."""
        from steempeg.render.export_presets import save_preset
        from steempeg.ui.message_dialog import steempeg_warning
        from steempeg.ui.render_job_builder import snapshot_settings_from_ui

        selected = (name or "").strip() or self._list_selected_export_preset_name()
        if not selected:
            steempeg_warning(
                self.ui,
                "Update preset",
                "Select a saved preset in the list first.",
            )
            return
        self._select_export_preset_by_name(selected)
        try:
            key = save_preset(
                selected,
                snapshot_settings_from_ui(self),
                load_settings=self.load_user_settings,
                save_settings=self.save_user_settings,
            )
        except (KeyError, ValueError) as exc:
            steempeg_warning(self.ui, "Update preset", str(exc))
            return
        self.refresh_export_presets_list()
        self._select_export_preset_by_name(key)
        self._set_preset_status(f"Updated “{key}” from the current panel.")
        self._persist_render_settings_quiet()

    def rename_export_preset_from_ui(self, name: str | None = None) -> None:
        from steempeg.render.export_presets import rename_preset
        from steempeg.ui.message_dialog import steempeg_warning

        selected = (name or "").strip() or self._list_selected_export_preset_name()
        if not selected:
            steempeg_warning(
                self.ui,
                "Rename preset",
                "Select a saved preset in the list first.",
            )
            return
        self._select_export_preset_by_name(selected)
        new_name = self._prompt_export_preset_rename(selected)
        if new_name is None:
            return
        if new_name == selected:
            self._set_preset_status(f"“{selected}” already has that name.")
            return
        try:
            key = rename_preset(
                selected,
                new_name,
                load_settings=self.load_user_settings,
                save_settings=self.save_user_settings,
            )
        except FileExistsError:
            steempeg_warning(
                self.ui,
                "Rename preset",
                f"A preset named “{new_name}” already exists.",
            )
            return
        except (KeyError, ValueError) as exc:
            steempeg_warning(self.ui, "Rename preset", str(exc))
            return
        expanded = self._export_preset_expanded_names()
        if selected in expanded:
            expanded.discard(selected)
            expanded.add(key)
        self.refresh_export_presets_list()
        self._select_export_preset_by_name(key)
        edit = getattr(self.ui, "preset_name_edit", None)
        if edit is not None:
            edit.setText(key)
        self._set_preset_status(f"Renamed to “{key}”.")

    def duplicate_export_preset_from_ui(self, name: str | None = None) -> None:
        from steempeg.render.export_presets import duplicate_preset
        from steempeg.ui.message_dialog import steempeg_warning

        selected = (name or "").strip() or self._list_selected_export_preset_name()
        if not selected:
            steempeg_warning(
                self.ui,
                "Duplicate preset",
                "Select a saved preset in the list first.",
            )
            return
        try:
            key = duplicate_preset(
                selected,
                load_settings=self.load_user_settings,
                save_settings=self.save_user_settings,
            )
        except (KeyError, ValueError, FileExistsError) as exc:
            steempeg_warning(self.ui, "Duplicate preset", str(exc))
            return
        self.refresh_export_presets_list()
        self._select_export_preset_by_name(key)
        edit = getattr(self.ui, "preset_name_edit", None)
        if edit is not None:
            edit.setText(key)
        self._set_preset_status(f"Duplicated as “{key}”.")

    def toggle_export_preset_favourite_from_ui(self, name: str | None = None) -> None:
        from steempeg.render.export_presets import toggle_favourite
        from steempeg.ui.message_dialog import steempeg_warning

        selected = (name or "").strip() or self._list_selected_export_preset_name()
        if not selected:
            steempeg_warning(
                self.ui,
                "Favourite preset",
                "Select a saved preset in the list first.",
            )
            return
        try:
            pinned = toggle_favourite(
                selected,
                load_settings=self.load_user_settings,
                save_settings=self.save_user_settings,
            )
        except (KeyError, ValueError) as exc:
            steempeg_warning(self.ui, "Favourite preset", str(exc))
            return
        self.refresh_export_presets_list()
        self._select_export_preset_by_name(selected)
        if pinned:
            self._set_preset_status(f"Pinned “{selected}” to favourites.")
        else:
            self._set_preset_status(f"Removed “{selected}” from favourites.")

    def apply_export_preset_to_panel(self, name: str | None = None) -> None:
        from dataclasses import replace

        from steempeg.render.export_presets import get_preset_settings
        from steempeg.render.quality_presets import (
            resolve_fps_for_source,
            resolve_quality_for_source,
        )
        from steempeg.ui.message_dialog import steempeg_warning
        from steempeg.ui.render_job_builder import apply_job_settings_to_ui

        preset_name = (
            (name or "").strip()
            or self._list_selected_export_preset_name()
            or self._selected_export_preset_name()
        )
        if not preset_name:
            steempeg_warning(self.ui, "Apply preset", "Select a preset in the list.")
            return
        settings = get_preset_settings(preset_name, self.load_user_settings)
        if settings is None:
            steempeg_warning(
                self.ui,
                "Apply preset",
                f"No saved preset named “{preset_name}”.",
            )
            return
        self._select_export_preset_by_name(preset_name)

        from steempeg.ui.preset_compat import preset_settings_for_plan

        settings = preset_settings_for_plan(self, settings, preset_name)

        src_h = int(getattr(self, "current_orig_height", 0) or 0)
        src_fps = int(getattr(self, "current_orig_fps", 0) or 0)
        orig_q = settings.quality_text or ""
        resolved_q = resolve_quality_for_source(
            settings.quality_text,
            src_h,
            fallback=getattr(settings, "quality_fallback", None) or "Original",
        )
        resolved_fps = resolve_fps_for_source(settings.fps_text, src_fps)
        if resolved_q != settings.quality_text or resolved_fps != settings.fps_text:
            settings = replace(
                settings,
                quality_text=resolved_q,
                fps_text=resolved_fps,
            )

        # One summary rebuild at the end — not once per combo signal.
        self._applying_export_preset = True
        try:
            apply_job_settings_to_ui(self, settings, from_preset=True)
            # Explicit apply only — never auto-check from matching UI by accident.
            self._set_active_custom_preset(preset_name)
            from steempeg.ui.widgets.preset_apply_button import preset_apply_state

            if not getattr(self, "_quality_combo_applying_custom", False):
                preset_apply_state(self).mark(("custom", preset_name))
        finally:
            self._applying_export_preset = False
        if resolved_q != orig_q:
            self._set_preset_status(
                f"Applied “{preset_name}” (quality → {resolved_q} for this clip)."
            )
        else:
            self._set_preset_status(f"Applied “{preset_name}” to the export panel.")
        self._persist_render_settings_quiet()

    def _custom_preset_canon_fp(self, settings) -> tuple:
        """Fingerprint of recipe fields — ignore clip path / basename drift."""
        from steempeg.render.export_presets import settings_to_preset_dict

        data = settings_to_preset_dict(settings)
        for key in ("save_dir", "output_basename"):
            data.pop(key, None)
        return tuple(sorted((str(k), repr(v)) for k, v in data.items()))

    def _set_active_custom_preset(self, name: str | None) -> None:
        """Mark a Custom recipe as the live canon (shows ✓ in the dual popup)."""
        key = " ".join((name or "").strip().split())
        self._active_custom_preset_name = key or None
        self._active_custom_preset_fp = None
        combo = getattr(self.ui, "combo_quality", None)
        if combo is not None:
            combo._steempeg_active_custom_preset = key or None
        if not key:
            state = getattr(self, "_preset_row_apply_state", None)
            if state is not None and state.token and state.token[0] == "custom":
                state.clear()
            return
        try:
            from steempeg.ui.render_job_builder import snapshot_settings_from_ui

            self._active_custom_preset_fp = self._custom_preset_canon_fp(
                snapshot_settings_from_ui(self)
            )
        except Exception:
            self._active_custom_preset_fp = None

    def _clear_active_custom_preset(self) -> None:
        if not getattr(self, "_active_custom_preset_name", None):
            return
        self._set_active_custom_preset(None)

    def _revalidate_active_custom_preset(self) -> None:
        """Drop ✓ when the panel drifts from the explicitly applied Custom recipe."""
        if getattr(self, "_applying_export_preset", False):
            return
        if getattr(self, "_bulk_settings_apply", False):
            return
        if getattr(self, "_quality_combo_applying_custom", False):
            return
        name = getattr(self, "_active_custom_preset_name", None)
        if not name:
            return
        want = getattr(self, "_active_custom_preset_fp", None)
        if want is None:
            self._clear_active_custom_preset()
            return
        try:
            from steempeg.ui.render_job_builder import snapshot_settings_from_ui

            live = self._custom_preset_canon_fp(snapshot_settings_from_ui(self))
        except Exception:
            return
        if live != want:
            self._clear_active_custom_preset()

    def delete_export_preset_from_ui(self, name: str | None = None) -> None:
        from steempeg.render.export_presets import delete_preset
        from steempeg.ui.message_dialog import steempeg_question, steempeg_warning

        preset_name = (name or "").strip() or self._list_selected_export_preset_name()
        if not preset_name:
            steempeg_warning(
                self.ui,
                "Delete preset",
                "Select a preset in the list to delete.",
            )
            return
        if not steempeg_question(
            self.ui,
            "Delete preset?",
            f"Delete saved preset “{preset_name}”?\n\nThis cannot be undone.",
        ):
            return
        if not delete_preset(
            preset_name,
            load_settings=self.load_user_settings,
            save_settings=self.save_user_settings,
        ):
            steempeg_warning(
                self.ui,
                "Delete preset",
                f"No saved preset named “{preset_name}”.",
            )
            return
        self._export_preset_expanded_names().discard(preset_name)
        edit = getattr(self.ui, "preset_name_edit", None)
        if edit is not None:
            edit.clear()
        self.refresh_export_presets_list()
        self._set_preset_status(f"Deleted “{preset_name}”.")

    def apply_export_preset_to_queue_job(self, job_id: str, preset_name: str) -> None:
        from steempeg.render.export_presets import apply_preset_to_job, get_preset_settings
        from steempeg.ui.message_dialog import steempeg_warning

        job = self.render_queue.get(job_id) if hasattr(self, "render_queue") else None
        if job is None:
            return
        settings = get_preset_settings(preset_name, self.load_user_settings)
        if settings is None:
            steempeg_warning(
                self.ui,
                "Apply preset",
                f"No saved preset named “{preset_name}”.",
            )
            return
        from steempeg.ui.preset_compat import preset_settings_for_plan

        settings = preset_settings_for_plan(self, settings, preset_name)
        self._close_desktop_queue_settings()
        apply_preset_to_job(job, settings, preset_name=preset_name)
        if job_id == getattr(self, "_selected_queue_job_id", None):
            from steempeg.ui.render_job_builder import apply_job_settings_to_ui

            apply_job_settings_to_ui(self, job.settings)
            if hasattr(self, "update_final_setup"):
                self.update_final_setup()
        self._persist_render_queue()
        self.refresh_render_queue_panel()
        if hasattr(self, "set_status"):
            self.set_status(f"Applied preset “{preset_name}” to queue job.")

    def apply_panel_settings_to_queue_job(self, job_id: str) -> None:
        """Per-job edit: push the live export panel onto one queued job."""
        from steempeg.render.export_presets import apply_preset_to_job
        from steempeg.ui.render_job_builder import snapshot_settings_from_ui

        job = self.render_queue.get(job_id) if hasattr(self, "render_queue") else None
        if job is None:
            return
        apply_preset_to_job(job, snapshot_settings_from_ui(self), preset_name="")
        # Don't force "User: …" label when pushing live panel.
        if (job.settings.output_preset or "").startswith("User:"):
            job.settings.output_preset = "Custom"
            job.refresh_output_path()
        self._persist_render_queue()
        self.refresh_render_queue_panel()
        if hasattr(self, "set_status"):
            self.set_status("Applied panel settings to queue job.")
