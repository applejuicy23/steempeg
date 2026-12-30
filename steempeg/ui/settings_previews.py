"""SettingsDialog live visual/theme chrome preview and cancel-restore helpers."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontInfo
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
)
from steempeg.ui import design_tokens as tok
from steempeg.ui.design_tokens import apply_ui_font_preference, ui_font_preference_supported
from steempeg.ui.icon_shape import (
    ICON_SHAPE_DEFAULT,
    get_icon_shape,
    normalize_icon_shape,
    set_icon_shape,
)
from steempeg.ui.clip_card_style import (
    CARD_STYLE_DEFAULT,
    get_clip_card_style,
    normalize_clip_card_style,
    set_clip_card_style,
)
from steempeg.ui.player_header_layout import (
    HEADER_LAYOUT_DEFAULT,
    get_header_layout,
    normalize_header_layout,
    set_header_layout,
)
from steempeg.ui.player_layout import (
    PLAYER_LAYOUT_DEFAULT,
    get_player_layout,
    normalize_player_layout,
    set_player_layout,
)
from steempeg.ui.player_outline import (
    PLAYER_OUTLINE_DEFAULT,
    get_player_outline,
    normalize_player_outline,
    set_player_outline,
)
from steempeg.ui.player_header_size import (
    PLAYER_HEADER_DEFAULT,
    get_player_header_size,
    normalize_player_header_size,
    set_player_header_size,
)
from steempeg.ui.player_boost import (
    SPEED_CEILING_DEFAULT,
    VOLUME_CEILING_DEFAULT,
    get_speed_boost_ceiling,
    get_volume_boost_ceiling,
    normalize_speed_boost_ceiling,
    normalize_volume_boost_ceiling,
    set_speed_boost_ceiling,
    set_volume_boost_ceiling,
)
from steempeg.ui.timeline_strip_size import (
    TIMELINE_STRIP_DEFAULT,
    get_timeline_strip_size,
    normalize_timeline_strip_size,
    set_timeline_strip_size,
)
from steempeg.ui.settings_prefs import (
    DEFAULT_MARKERS_ON_STRIP,
    normalize_desktop_shell_tools_in_title_bar,
    normalize_markers_on_strip,
    normalize_queue_hover,
    normalize_shell_side_layout,
    set_markers_on_strip,
    set_queue_hover,
    set_desktop_shell_tools_in_title_bar,
    set_shell_side_layout,
    get_shell_side_layout,
    DEFAULT_QUEUE_HOVER,
    DEFAULT_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR,
    DEFAULT_SHELL_SIDE_LAYOUT,
)
from steempeg.ui import settings_layouts
from steempeg.ui.widgets.combo_chrome import apply_dark_combo_popup
from steempeg.ui.ui_theme import DEFAULT_UI_THEME, get_ui_theme, normalize_ui_theme
from steempeg.ui.settings_constants import (
    _apply_scroll_surface_palette,
    _pro_action_button_stylesheet,
    _pro_kofi_support_stylesheet,
    _settings_scroll_stylesheet,
)


class SettingsPreviewsMixin:
    """Mixin slice extracted from ``steempeg.ui.settings_dialog.SettingsDialog``."""

    def _apply_settings_form_chrome(self) -> None:
        for _ in self._prepare_form_chrome():
            pass

    def _prepare_form_chrome(self):
        """Theme-aware combos, line edits, and secondary buttons across all tabs."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.window_chrome import _TrafficLight

        palette = ut.active_palette()
        ut.set_stylesheet_if_changed(
            self._pane_controls,
            f"QFrame#paneWidthControls {{background: {palette.bg_settings_panel}; "
            f"border: 1px solid {palette.border_card}; border-radius: 10px;}}",
        )
        combo_qss = ut.settings_dialog_combo_stylesheet()
        for index, combo in enumerate(self.findChildren(QComboBox), 1):
            ut.set_stylesheet_if_changed(combo, combo_qss)
            apply_dark_combo_popup(combo)
            if index % 4 == 0:
                yield
        self._combo_popups_mapped = True

        edit_qss = ut.settings_dialog_line_edit_stylesheet()
        for edit in self.findChildren(QLineEdit):
            # The spin's own editor is a QLineEdit. This field rule gives it a
            # 26px min-height and a border, which is taller than the spin, so
            # the glyphs draw outside the box. Filter time fields leave that
            # editor alone and put the face on the field itself.
            if isinstance(edit.parentWidget(), QSpinBox) or edit.objectName() == "settingsSearchInput":
                continue
            ut.set_stylesheet_if_changed(edit, edit_qss)
        self._settings_search.apply_chrome()

        from steempeg.ui.smart_deletor_panel import _field_style

        pane_qss = _field_style()
        for spin in getattr(self, "_pane_spins", {}).values():
            inner = spin.lineEdit()
            if inner is not None:
                ut.set_stylesheet_if_changed(inner, "")
            ut.set_stylesheet_if_changed(spin, pane_qss)

        sec_qss = ut.settings_dialog_secondary_button_stylesheet()
        about_sec = ut.about_secondary_button_stylesheet()
        about_accent = ut.about_accent_button_stylesheet()
        pro_action_qss = _pro_action_button_stylesheet()
        pro_kofi_qss = _pro_kofi_support_stylesheet()
        from steempeg.ui.player_hotkeys import HotkeyCaptureButton

        for index, btn in enumerate(self.findChildren(QPushButton)):
            if index % 8 == 0:
                yield
            # Title-bar traffic lights are QPushButtons — never restyle them as
            # form secondary buttons (idle becomes a gray square outline; they
            # paint the disc themselves).
            if isinstance(btn, _TrafficLight):
                btn.update()
                continue
            if isinstance(btn, HotkeyCaptureButton):
                btn.apply_theme()
                continue
            if btn.objectName() == "HotkeyClearButton":
                ut.set_stylesheet_if_changed(btn, sec_qss + "QPushButton { padding: 0px; }")
                continue
            if btn.objectName() == settings_layouts.RAIL_BUTTON_OBJECT_NAME:
                continue
            if btn.objectName() in ("ProPromoGetBtn", "ProPromoOffBtn"):
                ut.set_stylesheet_if_changed(btn, pro_action_qss)
                continue
            if btn.objectName() == "ProPromoSupportBtn":
                ut.set_stylesheet_if_changed(btn, pro_kofi_qss)
                continue
            if btn.objectName() == "KofiCopyLink":
                continue
            if btn.objectName() == "KofiHideButton":
                ut.set_stylesheet_if_changed(btn, sec_qss + "QPushButton { padding: 0px; }")
                continue
            if btn.objectName() == "settingsPrimaryBtn" or btn is getattr(
                self, "_btn_save", None
            ):
                ut.set_stylesheet_if_changed(btn, about_accent)
                continue
            if btn is getattr(self, "_btn_apply", None):
                ut.set_stylesheet_if_changed(
                    btn, about_sec + "QPushButton#settingsApplyBtn { padding: 6px 14px; }"
                )
                continue
            if btn in (self._btn_cancel, self._btn_restart):
                ut.set_stylesheet_if_changed(btn, about_sec)
                continue
            ut.set_stylesheet_if_changed(btn, sec_qss)

    def apply_ui_theme_chrome(self) -> None:
        """Re-tint dialog shell + tab scroll areas after a Visual theme change."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.library.library_styles import install_library_vertical_scrollbar

        self._settings_preview_theme = None
        self._settings_preview_styled_pages.clear()
        self._settings_preview_combo_stale = False
        self.setUpdatesEnabled(False)
        try:
            super().apply_ui_theme_chrome()
            tabs = getattr(self, "_settings_tabs", None)
            if isinstance(tabs, QTabWidget):
                ut.set_stylesheet_if_changed(tabs, ut.settings_dialog_tabs_stylesheet())
            elif tabs is not None:
                ut.set_stylesheet_if_changed(tabs, "")
            frame = getattr(self, "_settings_frame", None)
            if frame is not None:
                frame.apply_ui_theme_chrome(preview_palette=None)
            card_qss = settings_layouts.settings_card_stylesheet()
            for card in self.findChildren(QFrame, settings_layouts.CARD_OBJECT_NAME):
                ut.set_stylesheet_if_changed(card, card_qss)
            bg = self._settings_body_bg()
            scroll_qss = _settings_scroll_stylesheet(bg)
            for scroll in self.findChildren(QScrollArea):
                if scroll.objectName() == settings_layouts.RAIL_SCROLL_OBJECT_NAME:
                    continue
                inner = scroll.widget()
                if inner is None:
                    continue
                inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                _apply_scroll_surface_palette(scroll.viewport(), bg)
                ut.set_stylesheet_if_changed(scroll, scroll_qss)
                install_library_vertical_scrollbar(scroll)
            self._apply_settings_form_chrome()
        finally:
            self.setUpdatesEnabled(True)

    def _on_ui_theme_selection_changed(self, *_args) -> None:
        hint = getattr(self, "_ui_theme_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        theme = normalize_ui_theme(self._combo_ui_theme.currentData())
        self._preview_settings_window_theme(theme, skip_open_theme_combo=False)

    def _refresh_preview_theme_combo_only(self, target: str) -> None:
        """Restyles only the theme dropdown once its popup closes."""
        from steempeg.ui import ui_theme as ut

        theme_combo = getattr(self, "_combo_ui_theme", None)
        if theme_combo is None:
            self._settings_preview_combo_stale = False
            return
        with ut.temporary_palette(target):
            ut.set_stylesheet_if_changed(theme_combo, ut.settings_dialog_combo_stylesheet())
        self._settings_preview_combo_stale = False

    def _apply_preview_theme_to_scroll(
        self,
        scroll: QScrollArea,
        palette,
        *,
        skip_combo: QComboBox | None = None,
    ) -> None:
        """Re-styles only the controls living inside a single settings scroll page."""
        from steempeg.ui import ui_theme as ut

        bg = self._settings_body_bg()
        inner = scroll.widget()
        if inner is not None:
            inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        _apply_scroll_surface_palette(scroll.viewport(), bg)
        ut.set_stylesheet_if_changed(scroll, _settings_scroll_stylesheet(bg))
        card_qss = settings_layouts.settings_card_stylesheet()
        for card in scroll.findChildren(QFrame, settings_layouts.CARD_OBJECT_NAME):
            ut.set_stylesheet_if_changed(card, card_qss)
        pane_controls = getattr(self, "_pane_controls", None)
        if pane_controls is not None and scroll.isAncestorOf(pane_controls):
            ut.set_stylesheet_if_changed(
                pane_controls,
                f"QFrame#paneWidthControls {{background: {palette.bg_settings_panel}; "
                f"border: 1px solid {palette.border_card}; border-radius: 10px;}}",
            )
        combo_qss = ut.settings_dialog_combo_stylesheet()
        for combo in scroll.findChildren(QComboBox):
            if skip_combo is not None and combo is skip_combo:
                continue
            ut.set_stylesheet_if_changed(combo, combo_qss)
        edit_qss = ut.settings_dialog_line_edit_stylesheet()
        for edit in scroll.findChildren(QLineEdit):
            if (
                isinstance(edit.parentWidget(), QSpinBox)
                or edit.objectName() == "settingsSearchInput"
            ):
                continue
            ut.set_stylesheet_if_changed(edit, edit_qss)
        pane_spins = getattr(self, "_pane_spins", {})
        if pane_spins:
            from steempeg.ui.smart_deletor_panel import _field_style

            pane_qss = _field_style()
            for spin in pane_spins.values():
                if not scroll.isAncestorOf(spin):
                    continue
                inner_edit = spin.lineEdit()
                if inner_edit is not None:
                    ut.set_stylesheet_if_changed(inner_edit, "")
                ut.set_stylesheet_if_changed(spin, pane_qss)
        sec_qss = ut.settings_dialog_secondary_button_stylesheet()
        pro_action_qss = _pro_action_button_stylesheet()
        pro_kofi_qss = _pro_kofi_support_stylesheet()
        from steempeg.ui.player_hotkeys import HotkeyCaptureButton

        for btn in scroll.findChildren(QPushButton):
            if isinstance(btn, HotkeyCaptureButton):
                btn.apply_theme()
                continue
            if btn.objectName() == "HotkeyClearButton":
                ut.set_stylesheet_if_changed(btn, sec_qss + "QPushButton { padding: 0px; }")
                continue
            if btn.objectName() in ("ProPromoGetBtn", "ProPromoOffBtn"):
                ut.set_stylesheet_if_changed(btn, pro_action_qss)
                continue
            if btn.objectName() == "ProPromoSupportBtn":
                ut.set_stylesheet_if_changed(btn, pro_kofi_qss)
                continue
            if btn.objectName() == "KofiCopyLink":
                continue
            if btn.objectName() == "KofiHideButton":
                ut.set_stylesheet_if_changed(btn, sec_qss + "QPushButton { padding: 0px; }")
                continue
            ut.set_stylesheet_if_changed(btn, sec_qss)

    def _apply_preview_theme_chrome(
        self,
        target: str,
        *,
        skip_open_theme_combo: bool = True,
        pages_to_style: set[int] | None = None,
    ) -> bool:
        """Applies ``target`` palette to shell chrome and only the requested scroll page(s)."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.window_chrome import _TrafficLight

        theme_combo = getattr(self, "_combo_ui_theme", None)
        popup_open = bool(
            theme_combo is not None
            and hasattr(theme_combo, "_popup_is_open")
            and theme_combo._popup_is_open()
        )
        skip_combo = theme_combo if (skip_open_theme_combo and popup_open) else None
        live = normalize_ui_theme(get_ui_theme())
        self.setUpdatesEnabled(False)
        try:
            with ut.temporary_palette(target) as palette:
                self._bar_color = palette.chrome_title_bar
                self._bg_color = palette.chrome_app_bg
                self._border_color = palette.border_card
                self._card.set_colors(
                    palette.chrome_title_bar,
                    palette.chrome_app_bg,
                    border_color=palette.border_card,
                )
                tabs = getattr(self, "_settings_tabs", None)
                if isinstance(tabs, QTabWidget):
                    ut.set_stylesheet_if_changed(tabs, ut.settings_dialog_tabs_stylesheet())
                elif tabs is not None:
                    # Skip QStackedWidget.setStyleSheet: it repolishes every hidden page.
                    _apply_scroll_surface_palette(tabs, palette.chrome_app_bg)
                frame = getattr(self, "_settings_frame", None)
                if frame is not None:
                    frame.apply_ui_theme_chrome(
                        preview_palette=None if target == live else palette
                    )
                if tabs is not None and pages_to_style:
                    for idx in pages_to_style:
                        if 0 <= idx < tabs.count():
                            scroll = tabs.widget(idx)
                            if isinstance(scroll, QScrollArea):
                                self._apply_preview_theme_to_scroll(
                                    scroll, palette, skip_combo=skip_combo
                                )
                search_scroll = getattr(self, "_settings_search_scroll", None)
                if isinstance(search_scroll, QScrollArea) and search_scroll.isVisible():
                    self._apply_preview_theme_to_scroll(
                        search_scroll, palette, skip_combo=skip_combo
                    )
                self._settings_search.apply_chrome()
                about_sec = ut.about_secondary_button_stylesheet()
                about_accent = ut.about_accent_button_stylesheet()
                btn_save = getattr(self, "_btn_save", None)
                if btn_save is not None:
                    ut.set_stylesheet_if_changed(btn_save, about_accent)
                btn_apply = getattr(self, "_btn_apply", None)
                if btn_apply is not None:
                    ut.set_stylesheet_if_changed(
                        btn_apply,
                        about_sec + "QPushButton#settingsApplyBtn { padding: 6px 14px; }",
                    )
                for btn in (
                    getattr(self, "_btn_cancel", None),
                    getattr(self, "_btn_restart", None),
                ):
                    if btn is not None:
                        ut.set_stylesheet_if_changed(btn, about_sec)
                for btn in self._title_bar.findChildren(_TrafficLight):
                    btn.update()
        finally:
            self.setUpdatesEnabled(True)
        return skip_combo is not None

    def _preview_settings_window_theme(
        self, theme: str, *, skip_open_theme_combo: bool = True
    ) -> None:
        """Preview ``theme`` on this Settings dialog only without changing global app theme."""
        target = normalize_ui_theme(theme)
        live = normalize_ui_theme(get_ui_theme())
        displayed = self._settings_preview_theme or live
        theme_combo = getattr(self, "_combo_ui_theme", None)
        popup_open = bool(
            theme_combo is not None
            and hasattr(theme_combo, "_popup_is_open")
            and theme_combo._popup_is_open()
        )
        if target == displayed:
            if self._settings_preview_combo_stale and not skip_open_theme_combo and not popup_open:
                self._refresh_preview_theme_combo_only(target)
            return

        tabs = getattr(self, "_settings_tabs", None)
        cur_idx = tabs.currentIndex() if tabs is not None else -1
        if target == live:
            pages = set(self._settings_preview_styled_pages)
            if cur_idx >= 0:
                pages.add(cur_idx)
            combo_skipped = self._apply_preview_theme_chrome(
                live, skip_open_theme_combo=skip_open_theme_combo, pages_to_style=pages
            )
            self._settings_preview_theme = None
            self._settings_preview_styled_pages.clear()
            self._settings_preview_combo_stale = combo_skipped
            return

        pages = {cur_idx} if cur_idx >= 0 else set()
        combo_skipped = self._apply_preview_theme_chrome(
            target, skip_open_theme_combo=skip_open_theme_combo, pages_to_style=pages
        )
        self._settings_preview_theme = target
        self._settings_preview_styled_pages = pages
        self._settings_preview_combo_stale = combo_skipped

    def _refresh_ui_theme(self, theme: str, *, preview: bool = False) -> None:
        if hasattr(self._app, "apply_ui_theme"):
            try:
                self._app.apply_ui_theme(theme, persist=False, preview=preview)
            except Exception:
                import logging

                logging.exception("UI theme refresh failed for %s", theme)
                return
        if preview:
            self.apply_ui_theme_chrome()

    def _restore_ui_theme_on_cancel(self) -> None:
        """No live app-wide theme preview — restore Settings chrome and any drift."""
        import logging

        committed = normalize_ui_theme(
            getattr(self, "_committed_ui_theme", DEFAULT_UI_THEME)
        )
        live = normalize_ui_theme(get_ui_theme())
        if live == committed:
            if getattr(self, "_settings_preview_theme", None) is not None:
                self._preview_settings_window_theme(live, skip_open_theme_combo=False)
                self._settings_preview_theme = None
            elif getattr(self, "_settings_preview_combo_stale", False):
                self._refresh_preview_theme_combo_only(live)
            return
        logging.info("UI theme cancelled → restored %s", committed)
        self._refresh_ui_theme(committed)
        self.apply_ui_theme_chrome()

    def _refresh_ui_font_status(self) -> None:
        if self._ui_font_status is not None:
            active = QFontInfo(QApplication.font()).family()
            segoe = tok.available_segoe_ui_family()
            if segoe:
                status = f"Detected: {segoe}."
            else:
                status = ("Segoe UI unavailable. Auto uses bundled Selawik. "
                          "To use Segoe UI, install it in Linux and restart Steempeg.")
            self._ui_font_status.set_help_text(f"Active font: {active}. {status}")

    def _refresh_ui_font(self, pref: str) -> None:
        if not ui_font_preference_supported():
            return
        apply_ui_font_preference(pref, app=QApplication.instance())
        self._refresh_ui_font_status()
        live = normalize_ui_theme(get_ui_theme())
        self._refresh_ui_theme(live)

    def _preview_icon_shape(self, *_args) -> None:
        """Debounced live preview (not persisted until Save)."""
        hint = getattr(self, "_icon_shape_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        self._icon_shape_preview_timer.start()

    def _apply_icon_shape_preview(self) -> None:
        import logging

        shape = normalize_icon_shape(self._combo_icon_shape.currentData())
        set_icon_shape(shape)
        logging.info("Icon shape preview → %s", shape)
        hint = getattr(self, "_icon_shape_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        if hasattr(self._app, "refresh_game_icon_shapes"):
            try:
                self._app.refresh_game_icon_shapes(shape)
            except Exception:
                logging.exception("Icon shape preview refresh failed")

    def _refresh_icon_shapes(self, shape: str) -> None:
        if hasattr(self._app, "refresh_game_icon_shapes"):
            try:
                self._app.refresh_game_icon_shapes(shape)
            except Exception:
                import logging

                logging.exception("Icon shape refresh failed for %s", shape)

    def _preview_clip_card_style(self, *_args) -> None:
        self._clip_card_style_preview_timer.start()

    def _apply_clip_card_style_preview(self) -> None:
        import logging

        style = normalize_clip_card_style(self._combo_clip_card_style.currentData())
        set_clip_card_style(style)
        logging.info("ClipCard style preview → %s", style)
        self._refresh_clip_card_styles(style)
        from steempeg.ui.widgets.clip_card_style_guide import clip_card_style_help

        hint = getattr(self, "_clip_card_style_hint", None)
        if hint is not None:
            hint.set_help_text(clip_card_style_help(style))

    def _refresh_clip_card_styles(self, style: str) -> None:
        if hasattr(self._app, "refresh_clip_card_styles"):
            try:
                self._app.refresh_clip_card_styles(style)
            except Exception:
                import logging

                logging.exception("ClipCard style refresh failed for %s", style)

    def _preview_shell_sides(self, *_args) -> None:
        hint = getattr(self, "_queue_hover_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        self._shell_sides_preview_timer.start()

    def _apply_shell_sides_preview(self) -> None:
        import logging

        layout = normalize_shell_side_layout(self._combo_shell_sides.currentData())
        set_shell_side_layout(layout)
        logging.info("Shell side layout preview → %s", layout)
        self._refresh_shell_sides(layout)

    def _refresh_shell_sides(self, layout: str) -> None:
        if hasattr(self._app, "refresh_shell_side_layout"):
            try:
                self._app.refresh_shell_side_layout(layout)
            except Exception:
                import logging

                logging.exception("Shell side layout refresh failed for %s", layout)

    def _preview_queue_hover(self, *_args) -> None:
        import logging

        enabled = normalize_queue_hover(self._chk_queue_hover.isChecked())
        set_queue_hover(enabled)
        logging.info("Queue hover preview → %s", enabled)
        hint = getattr(self, "_queue_hover_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        self._refresh_queue_hover(enabled)
        self._refit_pane_percent_spins()

    def _refresh_queue_hover(self, enabled: bool) -> None:
        if hasattr(self._app, "refresh_queue_hover"):
            try:
                self._app.refresh_queue_hover(enabled)
            except Exception:
                import logging

                logging.exception("Queue hover refresh failed for %s", enabled)

    def _preview_shell_tools_title(self, *_args) -> None:
        import logging

        if getattr(self._app, "_portable_shell", False):
            return
        enabled = normalize_desktop_shell_tools_in_title_bar(
            self._chk_shell_tools_title.isChecked()
        )
        set_desktop_shell_tools_in_title_bar(enabled)
        logging.info("Desktop shell tools title-bar preview → %s", enabled)
        hint = getattr(self, "_shell_tools_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        self._refresh_shell_tools_title(enabled)

    def _refresh_shell_tools_title(self, enabled: bool) -> None:
        if hasattr(self._app, "refresh_desktop_shell_tools_placement"):
            try:
                self._app.refresh_desktop_shell_tools_placement(enabled)
            except Exception:
                import logging

                logging.exception(
                    "Desktop shell tools title-bar refresh failed for %s", enabled
                )

    def _preview_header_layout(self, *_args) -> None:
        self._header_layout_preview_timer.start()
        hint = getattr(self, "_header_layout_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        size_hint = getattr(self, "_header_size_hint", None)
        if size_hint is not None:
            size_hint.refresh_diagram()

    def _apply_header_layout_preview(self) -> None:
        import logging

        layout = normalize_header_layout(self._combo_header_layout.currentData())
        set_header_layout(layout)
        logging.info("Player header layout preview → %s", layout)
        self._refresh_header_layout(layout)
        from steempeg.ui.widgets.header_layout_guide import header_layout_help

        hint = getattr(self, "_header_layout_hint", None)
        if hint is not None:
            hint.set_help_text(header_layout_help(layout))
        size_hint = getattr(self, "_header_size_hint", None)
        if size_hint is not None:
            size_hint.refresh_diagram()
        size_combo = getattr(self, "_combo_header_size", None)
        if size_combo is not None and size_combo._popup_is_open():
            size_combo._show_under_cursor()

    def _refresh_header_layout(self, layout: str) -> None:
        if hasattr(self._app, "refresh_player_header_layout"):
            try:
                self._app.refresh_player_header_layout(layout)
            except Exception:
                import logging

                logging.exception("Player header layout refresh failed for %s", layout)

    def _preview_header_size(self, *_args) -> None:
        self._header_size_preview_timer.start()
        hint = getattr(self, "_header_size_hint", None)
        if hint is not None:
            hint.refresh_diagram()

    def _apply_header_size_preview(self) -> None:
        import logging

        size = normalize_player_header_size(self._combo_header_size.currentData())
        set_player_header_size(size)
        logging.info("Player header size preview → %s", size)
        self._refresh_header_size(size)
        size_hint = getattr(self, "_header_size_hint", None)
        if size_hint is not None:
            size_hint.refresh_diagram()

    def _refresh_header_size(self, size: str) -> None:
        if hasattr(self._app, "refresh_player_header_size"):
            try:
                self._app.refresh_player_header_size(size)
            except Exception:
                import logging

                logging.exception("Player header size refresh failed for %s", size)

    def _preview_player_layout(self, *_args) -> None:
        self._player_layout_preview_timer.start()
        hint = getattr(self, "_player_layout_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        outline_hint = getattr(self, "_player_outline_hint", None)
        if outline_hint is not None:
            outline_hint.refresh_diagram()

    def _apply_player_layout_preview(self) -> None:
        import logging

        layout = normalize_player_layout(self._combo_player_layout.currentData())
        set_player_layout(layout)
        logging.info("Player layout preview → %s", layout)
        self._refresh_player_layout(layout)
        from steempeg.ui.widgets.player_layout_guide import player_layout_help

        hint = getattr(self, "_player_layout_hint", None)
        if hint is not None:
            hint.set_help_text(player_layout_help(layout))
        outline_hint = getattr(self, "_player_outline_hint", None)
        if outline_hint is not None:
            outline_hint.refresh_diagram()
        outline_combo = getattr(self, "_combo_player_outline", None)
        if outline_combo is not None and outline_combo._popup_is_open():
            outline_combo._show_under_cursor()

    def _refresh_player_layout(self, layout: str) -> None:
        if hasattr(self._app, "refresh_player_layout_mode"):
            try:
                self._app.refresh_player_layout_mode(layout)
            except Exception:
                import logging

                logging.exception("Player layout refresh failed for %s", layout)

    def _preview_player_outline(self, *_args) -> None:
        self._player_outline_preview_timer.start()
        hint = getattr(self, "_player_outline_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        layout_hint = getattr(self, "_player_layout_hint", None)
        if layout_hint is not None:
            layout_hint.refresh_diagram()

    def _apply_player_outline_preview(self) -> None:
        import logging

        mode = normalize_player_outline(self._combo_player_outline.currentData())
        set_player_outline(mode)
        logging.info("Player outline preview → %s", mode)
        self._refresh_player_outline(mode)
        from steempeg.ui.widgets.player_layout_guide import player_outline_help

        hint = getattr(self, "_player_outline_hint", None)
        if hint is not None:
            hint.set_help_text(player_outline_help(mode))
        layout_hint = getattr(self, "_player_layout_hint", None)
        if layout_hint is not None:
            layout_hint.refresh_diagram()
        layout_combo = getattr(self, "_combo_player_layout", None)
        if layout_combo is not None and layout_combo._popup_is_open():
            layout_combo._show_under_cursor()

    def _refresh_player_outline(self, mode: str) -> None:
        if hasattr(self._app, "refresh_player_outline_mode"):
            try:
                self._app.refresh_player_outline_mode(mode)
            except Exception:
                import logging

                logging.exception("Player outline refresh failed for %s", mode)

    def _preview_timeline_strip(self, *_args) -> None:
        hint = getattr(self, "_timeline_strip_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        self._timeline_strip_preview_timer.start()

    def _apply_timeline_strip_preview(self) -> None:
        import logging

        size = normalize_timeline_strip_size(self._combo_timeline_strip.currentData())
        set_timeline_strip_size(size)
        logging.info("Timeline strip size preview → %s", size)
        self._refresh_timeline_strip(size)

    def _refresh_timeline_strip(self, size: str) -> None:
        if hasattr(self._app, "refresh_timeline_strip_size"):
            try:
                self._app.refresh_timeline_strip_size(size)
            except Exception:
                import logging

                logging.exception("Timeline strip size refresh failed for %s", size)

    def _preview_markers_on_strip(self, *_args) -> None:
        hint = getattr(self, "_markers_on_strip_hint", None)
        if hint is not None:
            hint.refresh_diagram()
        enabled = bool(self._chk_markers_on_strip.isChecked())
        set_markers_on_strip(enabled)
        self._refresh_markers_on_strip(enabled)

    def _refresh_markers_on_strip(self, enabled: bool) -> None:
        if hasattr(self._app, "refresh_markers_on_strip"):
            try:
                self._app.refresh_markers_on_strip(enabled)
            except Exception:
                import logging

                logging.exception("Markers-on-strip refresh failed for %s", enabled)

    def _restore_markers_on_strip_on_cancel(self) -> None:
        """Undo live markers-on-strip preview that was never Saved."""
        committed = normalize_markers_on_strip(
            getattr(self, "_committed_markers_on_strip", DEFAULT_MARKERS_ON_STRIP)
        )
        live = normalize_markers_on_strip(self._chk_markers_on_strip.isChecked())
        if live == committed:
            return
        self._chk_markers_on_strip.blockSignals(True)
        self._chk_markers_on_strip.setChecked(committed)
        self._chk_markers_on_strip.blockSignals(False)
        set_markers_on_strip(committed)
        self._refresh_markers_on_strip(committed)

    def _preview_player_boost(self, *_args) -> None:
        for name in ("_volume_ceiling_hint", "_speed_ceiling_hint"):
            hint = getattr(self, name, None)
            if hint is not None:
                hint.refresh_diagram()
        self._player_boost_preview_timer.start()

    def _apply_player_boost_preview(self) -> None:
        import logging

        vol = normalize_volume_boost_ceiling(self._combo_volume_ceiling.currentData())
        spd = normalize_speed_boost_ceiling(self._combo_speed_ceiling.currentData())
        set_volume_boost_ceiling(vol)
        set_speed_boost_ceiling(spd)
        logging.info("Player boost preview → volume %s%% / speed %s", vol, spd)
        self._refresh_player_boost(vol, spd)

    def _refresh_player_boost(self, volume: int, speed: int) -> None:
        if hasattr(self._app, "refresh_player_boost_ceilings"):
            try:
                self._app.refresh_player_boost_ceilings(volume, speed)
            except Exception:
                import logging

                logging.exception(
                    "Player boost refresh failed for volume=%s speed=%s", volume, speed
                )

    def _restore_icon_shape_on_cancel(self) -> None:
        """Undo live preview mutations that were never Saved."""
        import logging

        if getattr(self, "_icon_shape_preview_timer", None) is not None:
            self._icon_shape_preview_timer.stop()
        committed = normalize_icon_shape(
            getattr(self, "_committed_icon_shape", ICON_SHAPE_DEFAULT)
        )
        live = get_icon_shape()
        if live == committed:
            return
        set_icon_shape(committed)
        logging.info("Icon shape cancelled → restored %s", committed)
        self._refresh_icon_shapes(committed)

    def _restore_clip_card_style_on_cancel(self) -> None:
        """Undo live ClipCard style preview that was never Saved."""
        import logging

        if getattr(self, "_clip_card_style_preview_timer", None) is not None:
            self._clip_card_style_preview_timer.stop()
        committed = normalize_clip_card_style(
            getattr(self, "_committed_clip_card_style", CARD_STYLE_DEFAULT)
        )
        live = get_clip_card_style()
        if live == committed:
            return
        set_clip_card_style(committed)
        logging.info("ClipCard style cancelled → restored %s", committed)
        self._refresh_clip_card_styles(committed)

    def _restore_shell_sides_on_cancel(self) -> None:
        """Undo live Library ↔ Queue side preview that was never Saved."""
        import logging

        if getattr(self, "_shell_sides_preview_timer", None) is not None:
            self._shell_sides_preview_timer.stop()
        committed = normalize_shell_side_layout(
            getattr(self, "_committed_shell_sides", DEFAULT_SHELL_SIDE_LAYOUT)
        )
        live = get_shell_side_layout()
        if live == committed:
            return
        set_shell_side_layout(committed)
        logging.info("Shell side layout cancelled → restored %s", committed)
        self._refresh_shell_sides(committed)

    def _restore_queue_hover_on_cancel(self) -> None:
        """Undo live queue-hover preview that was never Saved."""
        import logging

        chk = getattr(self, "_chk_queue_hover", None)
        if chk is None:
            return
        committed = normalize_queue_hover(
            getattr(self, "_committed_queue_hover", DEFAULT_QUEUE_HOVER)
        )
        live = normalize_queue_hover(chk.isChecked())
        if live == committed:
            return
        chk.blockSignals(True)
        chk.setChecked(committed)
        chk.blockSignals(False)
        set_queue_hover(committed)
        logging.info("Queue hover cancelled → restored %s", committed)
        self._refresh_queue_hover(committed)

    def _restore_shell_tools_title_on_cancel(self) -> None:
        """Undo live title-bar shell-tools preview that was never Saved."""
        import logging

        chk = getattr(self, "_chk_shell_tools_title", None)
        if chk is None:
            return
        committed = normalize_desktop_shell_tools_in_title_bar(
            getattr(
                self,
                "_committed_shell_tools_title",
                DEFAULT_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR,
            )
        )
        live = normalize_desktop_shell_tools_in_title_bar(chk.isChecked())
        if live == committed:
            return
        chk.blockSignals(True)
        chk.setChecked(committed)
        chk.blockSignals(False)
        set_desktop_shell_tools_in_title_bar(committed)
        logging.info("Desktop shell tools title-bar cancelled → restored %s", committed)
        self._refresh_shell_tools_title(committed)

    def _restore_header_layout_on_cancel(self) -> None:
        """Undo live header-layout preview that was never Saved."""
        import logging

        if getattr(self, "_header_layout_preview_timer", None) is not None:
            self._header_layout_preview_timer.stop()
        committed = normalize_header_layout(
            getattr(self, "_committed_header_layout", HEADER_LAYOUT_DEFAULT)
        )
        live = get_header_layout()
        if live == committed:
            return
        set_header_layout(committed)
        logging.info("Player header layout cancelled → restored %s", committed)
        self._refresh_header_layout(committed)

    def _restore_header_size_on_cancel(self) -> None:
        """Undo live player header size preview that was never Saved."""
        import logging

        if getattr(self, "_header_size_preview_timer", None) is not None:
            self._header_size_preview_timer.stop()
        committed = normalize_player_header_size(
            getattr(self, "_committed_header_size", PLAYER_HEADER_DEFAULT)
        )
        live = get_player_header_size()
        if live == committed:
            return
        set_player_header_size(committed)
        logging.info("Player header size cancelled → restored %s", committed)
        self._refresh_header_size(committed)

    def _restore_player_layout_on_cancel(self) -> None:
        """Undo live player layout preview that was never Saved."""
        import logging

        if getattr(self, "_player_layout_preview_timer", None) is not None:
            self._player_layout_preview_timer.stop()
        committed = normalize_player_layout(
            getattr(self, "_committed_player_layout", PLAYER_LAYOUT_DEFAULT)
        )
        live = get_player_layout()
        if live == committed:
            return
        set_player_layout(committed)
        logging.info("Player layout cancelled → restored %s", committed)
        self._refresh_player_layout(committed)

    def _restore_player_outline_on_cancel(self) -> None:
        """Undo live player outline preview that was never Saved."""
        import logging

        if getattr(self, "_player_outline_preview_timer", None) is not None:
            self._player_outline_preview_timer.stop()
        committed = normalize_player_outline(
            getattr(self, "_committed_player_outline", PLAYER_OUTLINE_DEFAULT)
        )
        live = get_player_outline()
        if live == committed:
            return
        set_player_outline(committed)
        logging.info("Player outline cancelled → restored %s", committed)
        self._refresh_player_outline(committed)

    def _restore_timeline_strip_on_cancel(self) -> None:
        """Undo live timeline strip size preview that was never Saved."""
        import logging

        if getattr(self, "_timeline_strip_preview_timer", None) is not None:
            self._timeline_strip_preview_timer.stop()
        committed = normalize_timeline_strip_size(
            getattr(self, "_committed_timeline_strip", TIMELINE_STRIP_DEFAULT)
        )
        live = get_timeline_strip_size()
        if live == committed:
            return
        set_timeline_strip_size(committed)
        logging.info("Timeline strip size cancelled → restored %s", committed)
        self._refresh_timeline_strip(committed)

    def _restore_player_boost_on_cancel(self) -> None:
        """Undo live volume/speed ceiling preview that was never Saved."""
        import logging

        if getattr(self, "_player_boost_preview_timer", None) is not None:
            self._player_boost_preview_timer.stop()
        committed_vol = normalize_volume_boost_ceiling(
            getattr(self, "_committed_volume_ceiling", VOLUME_CEILING_DEFAULT)
        )
        committed_spd = normalize_speed_boost_ceiling(
            getattr(self, "_committed_speed_ceiling", SPEED_CEILING_DEFAULT)
        )
        live_vol = get_volume_boost_ceiling()
        live_spd = get_speed_boost_ceiling()
        if live_vol == committed_vol and live_spd == committed_spd:
            return
        set_volume_boost_ceiling(committed_vol)
        set_speed_boost_ceiling(committed_spd)
        logging.info(
            "Player boost cancelled → restored volume %s%% / speed %s",
            committed_vol,
            committed_spd,
        )
        self._refresh_player_boost(committed_vol, committed_spd)
