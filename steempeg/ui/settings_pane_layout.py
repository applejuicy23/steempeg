"""Settings banners, backup/folder helpers, apply tracking, pane percent spins, and restart."""
from __future__ import annotations

import sys
from PySide6.QtCore import QSignalBlocker, Qt, QSize
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
)
from steempeg.ui.icon_assets import eye_off_icon, load_pixmap
from steempeg.ui.pro_appearance import KEY_PRO_ACCENT_COLOR
from steempeg.ui import design_tokens as tok
from steempeg.ui.message_dialog import steempeg_information, steempeg_question, steempeg_warning
from steempeg.ui.settings_prefs import (
    KEY_HIDE_KOFI,
    DECK_STYLE_SIMPLE,
    KEY_STEEMPEG_PRO,
    KEY_INTERFACE_SCALE,
    default_export_dir,
    default_screenshots_dir,
    is_outside_default_rendered,
    resolve_steempeg_pro,
    load_live_interface_scale,
    read_shell_pane_percents,
    normalize_interface_scale,
    normalize_steempeg_pro,
    normalize_export_folder,
    normalize_screenshots_folder,
    get_queue_hover,
)
from steempeg.ui.settings_constants import (
    HINT_DISMISS_KEYS,
    _ProActionButton,
    _make_pro_exit_icon,
    _make_pro_upgrade_icon,
    _pro_action_button_stylesheet,
    _pro_kofi_support_stylesheet,
)


class SettingsPaneLayoutMixin:
    """Mixin slice extracted from ``steempeg.ui.settings_dialog.SettingsDialog``."""

    def _sync_deck_style_rows(self, *_args) -> None:
        """Show Simple or Actions help, and only while Console mode is on."""
        host = getattr(self, "_deck_style_host", None)
        combo = getattr(self, "_combo_deck_style", None)
        chk = getattr(self, "_chk_deck_controls", None)
        if host is None or combo is None or chk is None:
            return
        on = chk.isChecked()
        host.setVisible(on)
        hide_hints = getattr(self, "_chk_hide_helper_text", None)
        hints_on = True if hide_hints is None else not hide_hints.isChecked()
        simple = combo.currentData() == DECK_STYLE_SIMPLE
        simple_hint = getattr(self, "_deck_simple_hint", None)
        actions_hint = getattr(self, "_deck_actions_hint", None)
        if simple_hint is not None:
            simple_hint.setVisible(on and hints_on and simple)
        if actions_hint is not None:
            actions_hint.setVisible(on and hints_on and not simple)

    def _build_kofi_banner(self) -> QFrame:
        from steempeg.ui.kofi_dialog import KofiLinkRow, KofiSupportButton

        frame = QFrame()
        frame.setObjectName("KofiPromoBanner")
        frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        frame.setStyleSheet(
            f"QFrame#KofiPromoBanner {{ background: #28201a; border: 1px solid #73543e; border-radius: 12px; }}"
            f"QLabel#KofiPromoTitle {{ color: #ffe1c9; font: bold 18px {tok.FONT_APP}; background: transparent; }}"
            f"QLabel#KofiPromoPitch {{ color: #dfcab7; font: 12px {tok.FONT_APP}; background: transparent; }}"
        )
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(0)
        head = QHBoxLayout()
        head.setSpacing(12)
        logo = QLabel()
        logo.setPixmap(load_pixmap("kofi.png", 48))
        logo.setFixedSize(48, 48)
        head.addWidget(logo, 0, Qt.AlignmentFlag.AlignVCenter)
        heading = QVBoxLayout()
        heading.setSpacing(4)
        title = QLabel("Ko-fi")
        title.setObjectName("KofiPromoTitle")
        heading.addWidget(title)
        pitch = QLabel("Buy me a coffee.")
        pitch.setObjectName("KofiPromoPitch")
        pitch.setWordWrap(True)
        heading.addWidget(pitch)
        head.addLayout(heading, 1)

        hide = QPushButton()
        hide.setObjectName("KofiHideButton")
        hide.setIcon(eye_off_icon())
        hide.setIconSize(QSize(18, 18))
        hide.setFixedSize(34, 34)
        hide.setCursor(Qt.CursorShape.PointingHandCursor)
        hide.setAccessibleName("Hide Ko-fi")
        hide.setToolTip("Hide Ko-fi. To restore it, turn on Show Ko-fi in Support.")
        hide.clicked.connect(lambda: self._set_hide_kofi(True))
        head.addWidget(hide, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(head)
        layout.addSpacing(13)

        support = KofiSupportButton("Support on Ko-fi", 16)
        support.setObjectName("ProPromoSupportBtn")
        support.setStyleSheet(_pro_kofi_support_stylesheet())
        support.setCursor(Qt.CursorShape.PointingHandCursor)
        support.clicked.connect(self._open_kofi_link)
        layout.addWidget(support, 0, Qt.AlignmentFlag.AlignLeft)
        self._kofi_link = KofiLinkRow("#dfcab7", frame)
        self._kofi_link.layout().setContentsMargins(0, 7, 0, 0)
        layout.addWidget(self._kofi_link)
        return frame

    def _sync_kofi_visibility(self) -> None:
        titles = [title for title, _, _ in self._settings_pages]
        index, fallback = titles.index("Ko-fi"), titles.index("Support")
        visible = not self._hide_kofi
        with QSignalBlocker(self._chk_show_kofi):
            self._chk_show_kofi.setChecked(visible)
        if isinstance(self._settings_tabs, QTabWidget):
            if not visible and self._settings_tabs.currentIndex() == index:
                self._settings_tabs.setCurrentIndex(fallback)
            self._settings_tabs.setTabVisible(index, visible)
        else:
            self._settings_frame.set_page_visible(index, visible, fallback=fallback)
        self._sync_pro_promo_banner()
        self._refresh_kofi_links()
        self._settings_search.refresh()

    def _set_hide_kofi(self, hidden: bool) -> None:
        self._hide_kofi = bool(hidden)
        self._save_setting(KEY_HIDE_KOFI, self._hide_kofi)
        self._sync_kofi_visibility()
        sync = getattr(self._app, "_sync_title_bar_kofi", None)
        if sync is not None:
            sync(self._hide_kofi)

    def _refresh_kofi_links(self) -> None:
        if not self._hide_kofi:
            self._kofi_link.refresh_url()
            self._pro_banner._pro_host.refresh_url()

    def _open_kofi_link(self) -> None:
        if self._hide_kofi:
            return
        import webbrowser

        self._refresh_kofi_links()
        webbrowser.open(self._kofi_link.url)

    def _build_pro_promo_banner(self) -> QFrame:
        """Red promo card — Get free / already unlocked."""
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_utils import apply_square_icon, app_logo_pixmap
        from steempeg.ui.widgets.pro_badge import ProBadge

        frame = QFrame()
        frame.setObjectName("ProPromoBanner")
        frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        frame.setStyleSheet(
            f"""
            QFrame#ProPromoBanner {{
                background-color: #2a1818;
                border: 1px solid #8b3a3a;
                border-radius: 12px;
            }}
            QLabel#ProPromoTitle {{
                color: #ffb3b3;
                font-size: 18px;
                font-weight: bold;
                background: transparent;
                font-family: {tok.FONT_APP};
            }}
            QLabel#ProPromoPitch {{
                color: #e0c0c0;
                font-size: 12px;
                background: transparent;
                font-family: {tok.FONT_APP};
            }}
            """
        )
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(18, 18, 18, 16)
        # Gaps are explicit: +3px only under the title block. The link keeps
        # the old 10px, and nothing extra is added under ko-fi.com.
        lay.setSpacing(0)

        head = QHBoxLayout()
        head.setSpacing(12)
        logo = QLabel()
        logo.setObjectName("SteempegBrandLogo")
        logo.setFixedSize(48, 48)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setStyleSheet("background: transparent; border: none;")
        from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap
        from steempeg.ui.pro_appearance import is_festive_season

        pix = app_logo_pixmap(48, dpr=1.0)
        if pix is None or pix.isNull():
            from PySide6.QtGui import QPixmap

            pix = QPixmap(get_resource_path("logo.png"))
        # logo.png is a disc on an opaque square — mask corners for the red banner,
        # but keep festive artwork uncropped so the Santa hat stays visible.
        if pix is not None and not pix.isNull() and not is_festive_season():
            pix = shaped_game_icon_pixmap(pix, 48, ICON_SHAPE_CIRCLE)
        apply_square_icon(logo, pix, 48)
        head.addWidget(logo, 0, Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setSpacing(4)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        title = QLabel("Steempeg")
        title.setObjectName("ProPromoTitle")
        name_row.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addWidget(ProBadge(size="splash", parent=frame), 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        title_col.addLayout(name_row)
        pitch = QLabel()
        pitch.setObjectName("ProPromoPitch")
        pitch.setWordWrap(True)
        title_col.addWidget(pitch)
        head.addLayout(title_col, 1)
        lay.addLayout(head)
        lay.addSpacing(13)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_get = _ProActionButton("Get it now for free")
        btn_get.setObjectName("ProPromoGetBtn")
        btn_get.setIcon(_make_pro_upgrade_icon(16))
        btn_get.setIconSize(QSize(16, 16))
        btn_get.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_get.setStyleSheet(_pro_action_button_stylesheet())
        btn_get.clicked.connect(self._on_get_steempeg_pro)
        btn_off = _ProActionButton("Turn off PRO")
        btn_off.setObjectName("ProPromoOffBtn")
        btn_off.setIcon(_make_pro_exit_icon(16))
        btn_off.setIconSize(QSize(16, 16))
        btn_off.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_off.setStyleSheet(_pro_action_button_stylesheet())
        btn_off.setToolTip("Turn off Steempeg PRO and its appearance options.")
        btn_off.clicked.connect(lambda: self._apply_steempeg_pro(False))
        from steempeg.ui.kofi_dialog import KofiLinkRow, KofiSupportButton

        btn_support = KofiSupportButton("Support on Ko-fi", 16)
        btn_support.setObjectName("ProPromoSupportBtn")
        btn_support.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_support.setStyleSheet(_pro_kofi_support_stylesheet())
        btn_support.setToolTip("Open Ko-fi")
        btn_support.clicked.connect(self._open_kofi_link)
        btn_row.addWidget(btn_get)
        btn_row.addWidget(btn_off)
        btn_row.addWidget(btn_support)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)
        host = KofiLinkRow("#e0c0c0", frame)
        host.layout().setContentsMargins(0, 7, 0, 0)
        lay.addWidget(host)

        frame._pro_pitch = pitch  # type: ignore[attr-defined]
        frame._pro_btn_get = btn_get  # type: ignore[attr-defined]
        frame._pro_btn_off = btn_off  # type: ignore[attr-defined]
        frame._pro_btn_support = btn_support  # type: ignore[attr-defined]
        frame._pro_host = host  # type: ignore[attr-defined]
        self._sync_pro_promo_banner(frame)
        return frame

    def _sync_pro_promo_banner(self, frame: QFrame | None = None) -> None:
        banner = frame if frame is not None else getattr(self, "_pro_banner", None)
        if banner is None:
            return
        pitch = getattr(banner, "_pro_pitch", None)
        btn_get = getattr(banner, "_pro_btn_get", None)
        btn_off = getattr(banner, "_pro_btn_off", None)
        btn_support = getattr(banner, "_pro_btn_support", None)
        host = getattr(banner, "_pro_host", None)
        enabled = bool(getattr(self, "_steempeg_pro", False))
        if isinstance(pitch, QLabel):
            if enabled:
                pitch.setText(
                    "You're on Steempeg PRO."
                )
            else:
                pitch.setText("Get it now for free.")
        if isinstance(btn_get, QPushButton):
            btn_get.setVisible(not enabled)
        if isinstance(btn_off, QPushButton):
            btn_off.setVisible(enabled)
        if isinstance(btn_support, QPushButton):
            btn_support.setVisible(not self._hide_kofi)
        if host is not None:
            host.setVisible(not self._hide_kofi)

    def _on_get_steempeg_pro(self) -> None:
        self._apply_steempeg_pro(True)

    def _apply_steempeg_pro(self, enabled: bool) -> None:
        value = normalize_steempeg_pro(enabled)
        self._steempeg_pro = resolve_steempeg_pro({KEY_STEEMPEG_PRO: value})
        if hasattr(self._app, "save_user_settings"):
            self._app.save_user_settings(KEY_STEEMPEG_PRO, value)
        if hasattr(self._app, "_refresh_steempeg_pro_chrome"):
            try:
                self._app._refresh_steempeg_pro_chrome()
            except Exception:
                pass
        self._sync_pro_promo_banner()
        self._pro_appearance_options.setVisible(self._steempeg_pro)
        self._settings_search.refresh()

    def _set_pro_appearance(self, key: str, value: bool | str) -> None:
        self._save_setting(key, value)
        refresh = getattr(self._app, "_refresh_steempeg_pro_chrome", None)
        if refresh is not None:
            refresh()

    def _pick_pro_accent(self) -> None:
        options = QColorDialog.ColorDialogOption(0)
        if sys.platform.startswith("linux"):
            # The GTK color picker can abort inside GLib while drawing swatches.
            options |= QColorDialog.ColorDialogOption.DontUseNativeDialog
        color = QColorDialog.getColor(
            QColor(self._pro_accent_button.text()), self, "Choose PRO accent color", options
        )
        if color.isValid():
            self._set_pro_accent(color.name())

    def _set_pro_accent(self, color: str) -> None:
        self._show_pro_accent(color)
        self._set_pro_appearance(KEY_PRO_ACCENT_COLOR, color)

    def _show_pro_accent(self, color: str) -> None:
        swatch = QPixmap(16, 16)
        swatch.fill(QColor(color))
        self._pro_accent_button.setIcon(QIcon(swatch))
        self._pro_accent_button.setText(color)

    def _save_setting(self, key: str, value) -> None:
        if hasattr(self._app, "save_user_settings"):
            self._app.save_user_settings(key, value)

    def _browse_export_folder(self) -> None:
        start = normalize_export_folder(self._edit_export_folder.text()) or default_export_dir()
        folder = QFileDialog.getExistingDirectory(
            self, "Select export folder", start
        )
        if not folder:
            return
        folder = normalize_export_folder(folder)
        self._edit_export_folder.setText(folder)
        self._refresh_export_folder_hint()
        if is_outside_default_rendered(folder):
            steempeg_information(
                self,
                "Custom export folder",
                "This folder is outside the default rendered_videos library.\n\n"
                "Exports still work. The Rendered tab keeps scanning this path "
                "while it is set, but «Open in Steempeg» after render is limited "
                "to files inside rendered_videos.",
            )

    def _reset_export_folder(self) -> None:
        self._edit_export_folder.setText(default_export_dir())
        self._refresh_export_folder_hint()

    def _browse_screenshots_folder(self) -> None:
        start = normalize_screenshots_folder(
            self._edit_screenshots.text()
        ) or default_screenshots_dir()
        folder = QFileDialog.getExistingDirectory(
            self, "Select screenshots folder", start
        )
        if not folder:
            return
        self._edit_screenshots.setText(normalize_screenshots_folder(folder))

    def _reset_screenshots_folder(self) -> None:
        self._edit_screenshots.setText(default_screenshots_dir())

    def _refresh_export_folder_hint(self) -> None:
        """Warn only when the export folder leaves the Rendered library."""
        folder = normalize_export_folder(self._edit_export_folder.text()) or default_export_dir()
        if is_outside_default_rendered(folder):
            self._set_hint_text(
                self._export_folder_hint,
                "Outside rendered_videos: exports still work, and the Rendered "
                "library still scans this path. Open in Steempeg may be limited.",
            )
        self._apply_helper_visibility()

    def _reset_hints(self) -> None:
        for key in HINT_DISMISS_KEYS:
            self._save_setting(key, False)
        # Refresh live empty-queue panels if present.
        panel = getattr(self._app, "render_queue_panel", None)
        if panel is not None and hasattr(panel, "set_empty_hint_dismissed"):
            panel.set_empty_hint_dismissed(False)
        self._hints_status.setText("Dismissed hints restored.")

    def _open_logs(self) -> None:
        if hasattr(self._app, "open_logs_folder"):
            self._app.open_logs_folder()

    def _clear_cache(self) -> None:
        if hasattr(self._app, "confirm_clear_cache"):
            self._app.confirm_clear_cache()

    def _import_from_backup(self) -> None:
        """Merge user data from an ``old_version_v*`` folder into the live install."""
        from steempeg.infra.paths import get_install_root
        from steempeg.services.backup_import import import_user_data_from_backup
        from steempeg.services.release_catalog import find_local_backups

        root = get_install_root()
        backups = find_local_backups(root)
        if not backups:
            steempeg_warning(
                self,
                "No backups found",
                "No old_version_v… folders next to Steempeg.\n"
                "Keep a backup when updating to create one.",
            )
            self._import_status.setText("No local backups found.")
            return

        labels = [f"v{b.version_str}  ({b.folder_name})" for b in backups]
        chosen, ok = QInputDialog.getItem(
            self,
            "Import from backup",
            "Choose a local backup to copy from:",
            labels,
            0,
            False,
        )
        if not ok or not chosen:
            return
        backup = backups[labels.index(chosen)]

        if not steempeg_question(
            self,
            "Import from backup?",
            f"Copy missing files from {backup.folder_name} into the current install?\n\n"
            "Folders: rendered_videos, Screenshots, cache.\n"
            "Existing files are left alone.",
        ):
            return

        result = import_user_data_from_backup(backup.path, root)
        if result.errors and result.copied_files == 0 and not result.folders_touched:
            steempeg_warning(
                self,
                "Import failed",
                "\n".join(result.errors[:6]),
            )
            self._import_status.setText("Import failed.")
            return

        folders = ", ".join(result.folders_touched) or "nothing to copy"
        msg = (
            f"Copied {result.copied_files} file(s), "
            f"skipped {result.skipped_existing} existing. "
            f"Touched: {folders}."
        )
        if result.errors:
            msg += f" ({len(result.errors)} error(s))"
        self._import_status.setText(msg)
        steempeg_information(self, "Import finished", msg)

        # Refresh rendered library if it is already built.
        if hasattr(self._app, "scan_rendered_outputs"):
            try:
                self._app.scan_rendered_outputs()
            except Exception:
                pass

    def _init_apply_tracking(self) -> None:
        """Watch form fields, not the number of edits or temporary player previews."""
        self._apply_controls = {
            name: widget for name, widget in vars(self).items()
            if isinstance(widget, (QComboBox, QCheckBox, QLineEdit, QSpinBox))
            and widget is not self._chk_show_kofi
        }
        self._apply_controls.update({
            f"pane_{name}": spin for name, spin in getattr(self, "_pane_spins", {}).items()
        })
        from steempeg.ui.player_hotkeys import HotkeyCaptureButton

        self._apply_controls.update({
            f"hotkey_{aid}": btn for aid, btn in getattr(self, "_hotkey_buttons", {}).items()
        })
        for widget in self._apply_controls.values():
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._update_apply_state)
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(self._update_apply_state)
            elif isinstance(widget, QSpinBox):
                widget.valueChanged.connect(self._update_apply_state)
            elif isinstance(widget, HotkeyCaptureButton):
                widget.binding_changed.connect(self._update_apply_state)
            else:
                widget.textChanged.connect(self._update_apply_state)
        self._reset_apply_baseline()

    def _sync_interface_scale_controls(self, settings: dict) -> None:
        combo = getattr(self, "_combo_interface_scale", None)
        if combo is not None:
            saved = normalize_interface_scale(settings.get(KEY_INTERFACE_SCALE))
            target = saved
            ctrl = getattr(QApplication.instance(), "native_interface_scale", None)
            if ctrl is not None:
                live = int(getattr(ctrl.scale, "percent", 0) or 0)
                if live and not (saved == 0 and live == 100) and combo.findData(live) >= 0:
                    target = live
            idx = combo.findData(target)
            if idx >= 0:
                with QSignalBlocker(combo):
                    combo.setCurrentIndex(idx)
        chk = getattr(self, "_chk_live_interface_scale", None)
        if chk is not None:
            with QSignalBlocker(chk):
                chk.setChecked(load_live_interface_scale(settings))

    def _on_live_interface_scale_changed(self, scale) -> None:
        if getattr(self, "_applying_interface_scale_from_settings", False):
            return
        combo = getattr(self, "_combo_interface_scale", None)
        if combo is None:
            return
        percent = int(getattr(scale, "percent", 0) or 0)
        idx = combo.findData(percent)
        if idx < 0:
            return
        with QSignalBlocker(combo):
            combo.setCurrentIndex(idx)
        baseline = getattr(self, "_applied_form_values", None)
        if isinstance(baseline, dict) and "_combo_interface_scale" in baseline:
            baseline["_combo_interface_scale"] = (combo.currentData(), combo.currentText())
        self._update_apply_state()

    def _apply_live_interface_scale(self, saved_scale: int) -> None:
        ctrl = getattr(QApplication.instance(), "native_interface_scale", None)
        if ctrl is None or not hasattr(ctrl, "set_percent_now"):
            return
        target_percent = int(saved_scale or 100)
        app = self._app
        prev_app_suppress = bool(getattr(app, "_suppress_live_scale_save", False)) if app is not None else False
        self._applying_interface_scale_from_settings = True
        if app is not None:
            app._suppress_live_scale_save = True
        try:
            ctrl.set_percent_now(target_percent)
        finally:
            self._applying_interface_scale_from_settings = False
            if app is not None:
                app._suppress_live_scale_save = prev_app_suppress

    def _settings_form_values(self) -> dict:
        """Read all editable settings, including fields without live previews."""
        from steempeg.ui.player_hotkeys import HotkeyCaptureButton

        values = {}
        for name, widget in self._apply_controls.items():
            if isinstance(widget, QComboBox):
                values[name] = (widget.currentData(), widget.currentText())
            elif isinstance(widget, QCheckBox):
                values[name] = widget.isChecked()
            elif isinstance(widget, QSpinBox):
                values[name] = widget.value()
            elif isinstance(widget, HotkeyCaptureButton):
                values[name] = widget.binding()
            else:
                values[name] = widget.text()
        values["workspace_session_override"] = getattr(self, "_workspace_session_override", None)
        return values

    def _reset_apply_baseline(self) -> None:
        """Opening Settings or a successful write starts a clean form."""
        self._pane_layout_preview_snapshot = None
        if hasattr(self, "_applied_form_values"):
            # Pane persistence has its own change check. Advance it with the
            # general form baseline so returning to the opening percentages
            # after an Apply still writes and reapplies the requested widths.
            self._pane_percent_baseline = self._shell_pane_percent_values()
        self._applied_form_values = self._settings_form_values()
        self._update_apply_state()

    def _update_apply_state(self, *_args) -> None:
        self._btn_apply.setEnabled(
            not getattr(self, "_apply_in_progress", False) and self._form_has_unsaved_changes()
        )

    def _form_has_unsaved_changes(self) -> bool:
        """True only while at least one field differs from the last saved form."""
        baseline = getattr(self, "_applied_form_values", None)
        return baseline is not None and self._settings_form_values() != baseline

    def _open_game_assets_manager(self) -> None:
        from steempeg.ui.game_assets_dialog import GameAssetsManagerDialog

        dlg = GameAssetsManagerDialog(self._app, parent=self)
        dlg.exec()

    def _on_hide_splitter_handles_toggled(self, checked: bool) -> None:
        """Show the width row only while the handles are hidden.

        The spins are the saved hidden-handles layout. Copying the live drag
        into them would make the next Save replace that layout with the drag.
        """
        host = getattr(self, "_pane_row_host", None)
        if host is not None:
            host.setVisible(bool(checked))
        self._sync_queue_hover_lock_for_splitters()

    def _sync_queue_hover_lock_for_splitters(self) -> None:
        """Keep Hover Render Queue forced on while splitter handles are hidden."""
        if getattr(self._app, "_portable_shell", False):
            return
        chk_hide = getattr(self, "_chk_hide_splitter_handles", None)
        chk_hover = getattr(self, "_chk_queue_hover", None)
        if chk_hide is None or chk_hover is None:
            return
        handles_hidden = bool(chk_hide.isChecked())
        if handles_hidden:
            if not chk_hover.isChecked():
                chk_hover.blockSignals(True)
                try:
                    chk_hover.setChecked(True)
                finally:
                    chk_hover.blockSignals(False)
                self._refit_pane_percent_spins()
            chk_hover.setEnabled(False)
            chk_hover.setToolTip(
                "Required while Hide splitter handles is enabled so Render Queue remains accessible."
            )
        else:
            chk_hover.setEnabled(True)
            chk_hover.setToolTip("")
        hint = getattr(self, "_queue_hover_hint", None)
        if hint is not None:
            hint.refresh_diagram()

    def _edit_pane_layout(self) -> None:
        from steempeg.ui.pane_layout_editor import edit_pane_layout

        edit_pane_layout(self)

    def _pane_queue_is_hover(self) -> bool:
        """True when the queue spin edits the slide-out, not the docked pane."""
        chk = getattr(self, "_chk_queue_hover", None)
        if chk is not None:
            return bool(chk.isChecked())
        return bool(get_queue_hover())

    def _shell_pane_measure(self) -> tuple[int, int]:
        """Return (window width, shell splitter width) for the pane percents."""
        ui = getattr(self._app, "ui", None)
        win_w = 0
        if ui is not None:
            try:
                win_w = int(ui.width() or 0)
            except RuntimeError:
                win_w = 0
        main = getattr(ui, "main_splitter", None) if ui is not None else None
        shell = 0
        if main is not None:
            try:
                # The fields edit the layout after the handles disappear.
                shell = int(main.width() or 0)
            except RuntimeError:
                shell = 0
        if shell <= 0:
            shell = win_w
        return win_w, shell

    def _hover_overlay_width(self) -> int:
        """Pixel width of the hover queue, or 0 when that controller is absent."""
        ctrl = getattr(self._app, "_queue_hover", None)
        if ctrl is None or not hasattr(ctrl, "overlay_width"):
            return 0
        try:
            return max(0, int(ctrl.overlay_width()))
        except (RuntimeError, TypeError, ValueError):
            return 0

    def _load_pane_spins(self, settings: dict) -> None:
        """Show saved shares, using live widths only before any share was saved."""
        values = read_shell_pane_percents(settings)
        if values is None:
            self._seed_pane_spins_from_live()
            return

        # A maximized window can fit a saved share that was temporarily below
        # the previous window's minimum. Reset the old ranges before restoring it.
        self._pane_percent_lock = True
        try:
            for spin, value in zip(self._pane_spins.values(), values):
                spin.setRange(0, 100)
                spin.setValue(value)
        finally:
            self._pane_percent_lock = False

    def _seed_pane_spins_from_live(self) -> None:
        """Initialize a layout that has no saved shares yet."""
        spins = getattr(self, "_pane_spins", None)
        if not spins:
            return
        from steempeg.ui.layout_defaults import shell_pixels_to_percents
        from steempeg.ui.portable_splitter_reveal import shell_pane_widths

        widths = shell_pane_widths(self._app)
        if widths is None or sum(int(v) for v in widths) <= 0:
            return
        win_w, shell = self._shell_pane_measure()
        if shell <= 0:
            return
        hover = self._pane_queue_is_hover()
        clips, player, queue = shell_pixels_to_percents(
            widths[0],
            widths[1],
            widths[2],
            shell=shell,
            window=win_w or shell,
            hover=hover,
        )
        if hover:
            overlay = self._hover_overlay_width()
            if overlay > 0 and win_w > 0:
                queue = int(round(100 * overlay / max(1, win_w)))
        self._pane_percent_lock = True
        try:
            spins["clips"].setValue(max(0, min(100, int(clips))))
            spins["player"].setValue(max(0, min(100, int(player))))
            spins["queue"].setValue(max(0, min(100, int(queue))))
        finally:
            self._pane_percent_lock = False

    def _on_pane_percent_edited(self, changed: str) -> None:
        """Keep the other two panes inside their floors after one spin moves."""
        if getattr(self, "_pane_percent_lock", False):
            return
        self._refit_pane_percent_spins(changed)

    def _refit_pane_percent_spins(
        self,
        changed: str | None = None,
        *,
        seed_hover_queue: bool = False,
        remember_baseline: bool = False,
    ) -> None:
        """Clamp the three spins to the live Clips / player / queue floors.

        Raising Clips or a docked queue lowers the player. Hover queue is a
        separate percent of the window: it does not take width from the shell.
        """
        spins = getattr(self, "_pane_spins", None)
        if not spins or "clips" not in spins:
            return
        win_w, shell = self._shell_pane_measure()
        if win_w <= 0 or shell <= 0:
            return
        from steempeg.ui.layout_defaults import (
            fit_shell_pane_pixels,
            percent_at_least,
            percent_at_most,
            percent_of_pixel_floor,
            shell_percents_to_pixels,
            shell_pixels_to_percents,
        )

        hover = self._pane_queue_is_hover()
        from steempeg.ui.portable_splitter_reveal import live_shell_pane_limits

        limits = live_shell_pane_limits(self._app, win_w, shell, hover=hover)
        clips, player, queue = self._shell_pane_percent_values()
        if hover and seed_hover_queue and queue <= 0:
            overlay = self._hover_overlay_width()
            if overlay > 0:
                queue = int(round(100 * overlay / win_w))
        # The edited spin is the one that wins. The player is the slack, except
        # when the player itself moved: then Clips (hover) or the queue (docked)
        # gives up the room.
        if hover and changed == "clips":
            player = max(0, 100 - int(clips))
        elif hover and changed == "player":
            clips = max(0, 100 - int(player))
        elif changed == "player" and not hover:
            rest = max(0, 100 - int(player))
            pair = max(int(clips) + int(queue), 1)
            clips = rest * int(clips) // pair
            queue = rest - clips
        clips_w, player_w, queue_w = shell_percents_to_pixels(
            clips, player, queue, shell=shell, window=win_w, hover=hover
        )
        clips_w, player_w, queue_w = fit_shell_pane_pixels(
            clips_w,
            player_w,
            queue_w,
            limits,
            shell,
            hover=hover,
            changed=changed or "clips",
        )
        clips, player, queue = shell_pixels_to_percents(
            clips_w, player_w, queue_w, shell=shell, window=win_w, hover=hover
        )
        (clips_min, _), (player_min, player_max), (queue_min, queue_max) = limits
        if hover:
            clips_hi = max(clips_min, shell - player_min)
            player_hi = max(player_min, shell - clips_min)
            queue_base = win_w
            queue_lo, queue_hi_px = queue_min, queue_max
        else:
            clips_hi = max(clips_min, shell - player_min - queue_w)
            player_hi = max(player_min, min(player_max, shell - clips_min - queue_min))
            queue_base = shell
            queue_lo = queue_min
            queue_hi_px = max(queue_min, shell - player_min - clips_w)
        clips_floor_pct = percent_of_pixel_floor(clips_min, shell)
        if clips_w <= clips_min:
            # The spin was showing the rounded-up floor (25% for a 23% stop).
            clips = clips_floor_pct
        ranges = {
            "clips": (clips_floor_pct, percent_at_most(clips_hi, shell)),
            "player": (percent_at_least(player_min, shell), percent_at_most(player_hi, shell)),
            "queue": (percent_at_least(queue_lo, queue_base), percent_at_most(queue_hi_px, queue_base)),
        }
        if hover:
            # The Clips minimum represents the exact pixel floor after fitting.
            # Rounding the complementary player maximum down would push Clips
            # back up by one percent (e.g. 24 -> 25) before Apply even runs.
            ranges["player"] = (ranges["player"][0], 100 - clips_floor_pct)
        values = {"clips": clips, "player": player, "queue": queue}
        tips = {
            "clips": "Clips stays on the left. It cannot go under its minimum, and raising it shrinks the player.",
            "player": "The player gives up width when Clips or the queue grows, and it cannot go under its own minimum.",
            "queue": (
                "Hover queue, as a percent of the window. It slides over the player and stops at the drag handle's minimum and maximum."
                if hover
                else "Docked queue. It keeps its splitter minimum and maximum, and the difference comes out of the player."
            ),
        }
        self._pane_percent_lock = True
        try:
            clamped: dict[str, tuple[int, int]] = {}
            for key, spin in spins.items():
                low, high = ranges[key]
                low = max(0, min(100, int(low)))
                high = max(low, min(100, int(high)))
                clamped[key] = (low, high)
                spin.setRange(low, high)
                spin.setValue(max(low, min(high, int(values[key]))))
                spin.setToolTip(tips[key])
            if hover:
                low, high = clamped["player"]
                player_now = max(low, min(high, 100 - spins["clips"].value()))
                spins["player"].setValue(player_now)
                low, high = clamped["clips"]
                spins["clips"].setValue(max(low, min(high, 100 - player_now)))
            else:
                low, high = clamped["player"]
                player_now = 100 - spins["clips"].value() - spins["queue"].value()
                # Rounded pane floors can leave one extra percentage point
                # for the player. Preserve the complement, as in hover mode;
                # the shared pixel fitter still enforces the actual limits.
                if player_now > high and player_now <= high + 2:
                    high = player_now
                    spins["player"].setRange(low, high)
                spins["player"].setValue(max(low, min(high, player_now)))
        finally:
            self._pane_percent_lock = False
        if remember_baseline:
            self._pane_percent_baseline = self._shell_pane_percent_values()

    def _shell_pane_percent_values(self) -> tuple[int, int, int]:
        """Read the three width fields as Clips, player, queue percentages."""
        spins = getattr(self, "_pane_spins", {})
        return (
            int(spins["clips"].value()),
            int(spins["player"].value()),
            int(spins["queue"].value()),
        )

    def _on_autostart_toggled(self, checked: bool) -> None:
        """Ticking autostart also ticks the tray box: a Windows-start launch lives in the tray."""
        if checked:
            self._chk_keep_running_in_tray.setChecked(True)

    def _restart_app(self) -> None:
        from steempeg.ui.message_dialog import (
            steempeg_question,
            steempeg_save_discard_cancel,
        )

        if self._form_has_unsaved_changes():
            choice = steempeg_save_discard_cancel(
                self,
                "Unsaved changes",
                "You have unsaved settings. Save before restarting?",
                detail="Save keeps these choices. Don't save restarts with the last saved settings.",
            )
            if choice == "cancel":
                return
            if choice == "save":
                deferred = self._persist_settings()
                if deferred is None:
                    return
                for fn in deferred:
                    try:
                        fn()
                    except Exception:
                        import logging

                        logging.exception(
                            "Settings Save deferred apply failed before restart"
                        )
            # discard → leave disk as-is; process restart drops live previews
        else:
            if not steempeg_question(
                self,
                "Restart Steempeg?",
                "Steempeg will quit and open again.",
            ):
                return

        app = self._app
        from steempeg.ui.shell_chooser import load_ui_shell, set_shell_skip_ask_once

        running_shell = getattr(app, "_ui_shell", None)
        saved_shell = load_ui_shell()
        if running_shell and saved_shell and saved_shell != running_shell:
            set_shell_skip_ask_once(True, app=app)
        # Flush queue + panel before relaunch so the other shell sees the same state.
        if hasattr(app, "_persist_render_queue"):
            try:
                app._persist_render_queue()
            except Exception:
                pass
        try:
            from steempeg.ui.portable.sheets import persist_render_settings

            persist_render_settings(app)
        except Exception:
            pass
        self.accept()
        from steempeg.ui.app_restart import restart_application

        restart_application(app)
