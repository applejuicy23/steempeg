"""SettingsDialog discard/reject/persist/apply/commit logic."""
from __future__ import annotations

import logging
import os
import time
from PySide6.QtCore import QSignalBlocker, QTimer
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QSpinBox
from steempeg.core.library_image_quality import (
    KEY_LIBRARY_IMAGE_QUALITY,
    normalize_library_image_quality,
)
from steempeg.ui.design_tokens import (
    KEY_UI_FONT,
    UI_FONT_DEFAULT,
    normalize_ui_font,
    ui_font_preference_supported,
)
from steempeg.ui.icon_shape import KEY_GAME_ICON_SHAPE, normalize_icon_shape, set_icon_shape
from steempeg.ui.clip_card_style import (
    CLIP_CARD_STYLE_REV_CURRENT,
    KEY_CLIP_CARD_STYLE,
    KEY_CLIP_CARD_STYLE_REV,
    normalize_clip_card_style,
    set_clip_card_style,
)
from steempeg.ui.player_header_layout import (
    KEY_PLAYER_HEADER_LAYOUT,
    normalize_header_layout,
    set_header_layout,
)
from steempeg.ui.player_layout import KEY_PLAYER_LAYOUT, normalize_player_layout, set_player_layout
from steempeg.ui.player_outline import (
    KEY_PLAYER_OUTLINE,
    normalize_player_outline,
    set_player_outline,
)
from steempeg.ui.player_header_size import (
    KEY_PLAYER_HEADER_SIZE,
    KEY_PLAYER_HEADER_SIZE_REV,
    PLAYER_HEADER_SIZE_REV_CURRENT,
    normalize_player_header_size,
    set_player_header_size,
)
from steempeg.ui.player_boost import (
    KEY_SPEED_BOOST_CEILING,
    KEY_VOLUME_BOOST_CEILING,
    normalize_speed_boost_ceiling,
    normalize_volume_boost_ceiling,
    set_speed_boost_ceiling,
    set_volume_boost_ceiling,
)
from steempeg.ui.timeline_strip_size import (
    KEY_TIMELINE_STRIP_SIZE,
    KEY_TIMELINE_STRIP_SIZE_REV,
    TIMELINE_STRIP_SIZE_REV_CURRENT,
    normalize_timeline_strip_size,
    set_timeline_strip_size,
)
from steempeg.infra.autostart import (
    autostart_is_supported,
    read_autostart_enabled,
    set_autostart_enabled,
)
from steempeg.ui.shell_chooser import (
    UI_SHELL_ASK_KEY,
    UI_SHELL_DESKTOP,
    UI_SHELL_KEY,
    UI_SHELL_PORTABLE,
    is_steamdeck_build,
)
from steempeg.ui.settings_prefs import (
    KEY_HIDE_RELEASE_NOTICE_BELL,
    load_hide_release_notice_bell,
    KEY_APP_LOG_LEVEL,
    KEY_CLOCK_FORMAT,
    KEY_CLIP_CARD_HOVER_PREVIEW,
    KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC,
    KEY_CONFIRM_BEFORE_DELETE,
    KEY_DATE_FORMAT,
    KEY_DEFAULT_RENDER_TAB,
    KEY_DECK_CONTROLS,
    KEY_DECK_CONTROLS_STYLE,
    KEY_DESKTOP_RENDER_LAYOUT,
    KEY_DEV_MODE,
    KEY_STEEMPEG_PRO,
    KEY_DISPLAY_TIMEZONE,
    KEY_FFMPEG_LOG_LEVEL,
    KEY_EXPERIMENTAL_NATIVE_SCALE,
    KEY_HWDEC_PREVIEW,
    KEY_INTERFACE_SCALE,
    KEY_LIVE_INTERFACE_SCALE,
    KEY_MARKER_JUMP_OFFSET_MS,
    KEY_MARKER_TRIM_OFFSET_MS,
    KEY_MARKERS_ON_STRIP,
    KEY_MEDIA_CACHE_LIMIT_GB,
    KEY_MPV_LOG_LEVEL,
    KEY_PERMANENT_EXPORT_FOLDER,
    KEY_PORTABLE_LIKE_MIDDLE_SPLITTER,
    KEY_REMEMBER_LIBRARY_TAB,
    KEY_LIBRARY_ALLOW_LIST_VIEW,
    KEY_SCREENSHOTS_FOLDER,
    KEY_QUEUE_HOVER,
    KEY_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR,
    KEY_SHELL_SIDE_LAYOUT,
    KEY_STARTUP_LIBRARY_SCAN,
    KEY_TRIM_BUTTON_OFFSET_MS,
    KEY_HIDE_UPDATE_AVAILABLE_BADGE,
    KEY_HIDE_SETTINGS_HINTS,
    KEY_HIDE_SPLITTER_HANDLES,
    KEY_KEEP_RUNNING_IN_TRAY,
    KEY_SHELL_PANE_PERCENTS,
    KEY_UPDATE_CHECK_INTERVAL,
    apply_default_render_tab,
    apply_export_folder,
    configure_runtime_prefs,
    default_export_dir,
    default_screenshots_dir,
    ensure_usable_export_folder,
    export_folder_to_store,
    load_hide_splitter_handles,
    load_shell_pane_percents,
    read_shell_pane_percents,
    load_queue_hover,
    normalize_clock_format,
    normalize_clip_card_hover_preview_delay_sec,
    normalize_interface_scale,
    normalize_date_format,
    normalize_deck_controls,
    normalize_deck_controls_style,
    normalize_dev_mode,
    normalize_steempeg_pro,
    normalize_desktop_render_layout,
    normalize_desktop_shell_tools_in_title_bar,
    normalize_display_timezone,
    normalize_export_folder,
    normalize_hide_update_available_badge,
    normalize_hwdec_preview,
    normalize_log_level,
    normalize_marker_jump_offset_ms,
    normalize_marker_trim_offset_ms,
    normalize_markers_on_strip,
    normalize_media_cache_limit_gb,
    normalize_render_tab,
    normalize_screenshots_folder,
    normalize_queue_hover,
    normalize_shell_side_layout,
    normalize_startup_library_scan,
    normalize_trim_button_offset_ms,
    normalize_update_check_interval,
    notify_export_folder_fallback,
    set_markers_on_strip,
    get_clip_card_hover_preview_delay_sec,
    set_clip_card_hover_preview_delay_sec,
    set_queue_hover,
    set_desktop_shell_tools_in_title_bar,
    set_shell_side_layout,
    DEFAULT_APP_LOG_LEVEL,
    DEFAULT_FFMPEG_LOG_LEVEL,
    DEFAULT_MPV_LOG_LEVEL,
)
from steempeg.ui.ui_theme import DEFAULT_UI_THEME, KEY_UI_THEME, get_ui_theme, normalize_ui_theme
from steempeg.ui.settings_constants import (
    KEY_NOTIFY_ON_NEW_CLIP,
    KEY_NOTIFY_ON_RENDER_COMPLETE,
    KEY_PAUSE_PREVIEW_DURING_RENDER,
    KEY_RENDER_PROCESS_PRIORITY,
    PRIORITY_NORMAL,
)


class SettingsPersistMixin:
    """Mixin slice extracted from ``steempeg.ui.settings_dialog.SettingsDialog``."""

    def _settings_telemetry_enabled(app) -> bool:
        """True when Dev Mode's Settings timing telemetry is enabled (cached on app)."""
        cached = getattr(app, "_dev_settings_telemetry", None)
        if cached is not None:
            return bool(cached)
        enabled = False
        if hasattr(app, "load_user_settings"):
            try:
                data = app.load_user_settings() or {}
                if isinstance(data, dict):
                    enabled = bool(data.get("dev_settings_telemetry", False))
            except Exception:
                enabled = False
        try:
            app._dev_settings_telemetry = enabled
        except Exception:
            pass
        return enabled

    def reject(self) -> None:
        closing_at = time.perf_counter()
        tel = type(self)._settings_telemetry_enabled(self._app)
        self._stop_visual_preview_timers()
        if self._pane_layout_preview_snapshot is not None:
            from steempeg.ui.pane_layout_editor import restore_geometry

            restore_geometry(self._app, self._pane_layout_preview_snapshot)
            self._pane_layout_preview_snapshot = None
        timers_ms = (time.perf_counter() - closing_at) * 1000

        restore_at = time.perf_counter()
        restore_steps = (
            ("ui_theme", self._restore_ui_theme_on_cancel),
            ("icon_shape", self._restore_icon_shape_on_cancel),
            ("clip_card_style", self._restore_clip_card_style_on_cancel),
            ("shell_sides", self._restore_shell_sides_on_cancel),
            ("queue_hover", self._restore_queue_hover_on_cancel),
            ("shell_tools_title", self._restore_shell_tools_title_on_cancel),
            ("header_layout", self._restore_header_layout_on_cancel),
            ("header_size", self._restore_header_size_on_cancel),
            ("player_layout", self._restore_player_layout_on_cancel),
            ("player_outline", self._restore_player_outline_on_cancel),
            ("timeline_strip", self._restore_timeline_strip_on_cancel),
            ("markers_strip", self._restore_markers_on_strip_on_cancel),
            ("player_boost", self._restore_player_boost_on_cancel),
        )
        slow_parts: list[str] = []
        thresh_ms = 0.5 if tel else 5.0
        for label, step_fn in restore_steps:
            t0 = time.perf_counter()
            step_fn()
            dt = (time.perf_counter() - t0) * 1000
            if dt >= thresh_ms:
                slow_parts.append(f"{label}={dt:.1f}ms")
        restore_ms = (time.perf_counter() - restore_at) * 1000

        super_at = time.perf_counter()
        super().reject()
        super_reject_ms = (time.perf_counter() - super_at) * 1000

        discard_at = time.perf_counter()
        if self._form_has_unsaved_changes():
            self._discard_form_edits()
        discard_ms = (time.perf_counter() - discard_at) * 1000

        total_ms = (time.perf_counter() - closing_at) * 1000
        logging.info("Settings cancel: %.1f ms", total_ms)
        if tel or total_ms >= 100.0:
            logging.info(
                "[settings-tel] cancel total=%.1fms timers=%.1fms restore=%.1fms "
                "super_reject=%.1fms discard=%.1fms slow=[%s]",
                total_ms,
                timers_ms,
                restore_ms,
                super_reject_ms,
                discard_ms,
                ", ".join(slow_parts),
            )

    def _discard_form_edits(self) -> None:
        """Restore the saved field values on the hidden form so it can be reused."""
        from steempeg.ui.player_hotkeys import HotkeyCaptureButton

        current = self._settings_form_values()
        for name, saved in self._applied_form_values.items():
            if current[name] == saved:
                continue
            widget = self._apply_controls[name]
            if isinstance(widget, QComboBox):
                data, text = saved
                index = widget.findText(text)
                if index == -1 or widget.itemData(index) != data:
                    index = widget.findData(data)
                if widget is getattr(self, "_combo_ui_theme", None):
                    with QSignalBlocker(widget):
                        widget.setCurrentIndex(index)
                        if index == -1 and widget.isEditable():
                            widget.setEditText(text)
                    hint = getattr(self, "_ui_theme_hint", None)
                    if hint is not None:
                        hint.refresh_diagram()
                else:
                    widget.setCurrentIndex(index)
                    if index == -1 and widget.isEditable():
                        widget.setEditText(text)
            elif widget is self._chk_autostart:
                # The saved tray field is independent of autostart on Cancel.
                with QSignalBlocker(widget):
                    widget.setChecked(saved)
            elif isinstance(widget, QCheckBox):
                widget.setChecked(saved)
            elif isinstance(widget, QSpinBox):
                with QSignalBlocker(widget):
                    widget.setValue(saved)
            elif isinstance(widget, HotkeyCaptureButton):
                widget.set_binding(saved, emit=False)
            else:
                widget.setText(saved)
        # Combo signals keep local descriptions current but also arm live previews.
        self._stop_visual_preview_timers()
        self._refresh_export_folder_hint()
        if hasattr(self, "_hotkey_status_label"):
            self._hotkey_status_label.setVisible(False)
        if hasattr(self, "_sync_hotkey_reset_button"):
            self._sync_hotkey_reset_button()
        self._update_apply_state()

    def _stop_visual_preview_timers(self) -> None:
        for attr in (
            "_icon_shape_preview_timer",
            "_clip_card_style_preview_timer",
            "_shell_sides_preview_timer",
            "_header_layout_preview_timer",
            "_header_size_preview_timer",
            "_player_layout_preview_timer",
            "_player_outline_preview_timer",
            "_timeline_strip_preview_timer",
            "_player_boost_preview_timer",
        ):
            timer = getattr(self, attr, None)
            if timer is not None:
                timer.stop()

    def _persist_settings(self) -> list | None:
        """Write settings.json once; return deferred UI apply callbacks."""
        import logging
        import time

        deferred: list = []
        pending: dict = {}
        t0 = time.perf_counter()

        prev: dict = {}
        if hasattr(self._app, "load_user_settings"):
            try:
                prev = self._app.load_user_settings() or {}
            except Exception:
                prev = {}

        interval = normalize_update_check_interval(
            self._combo_update_interval.currentData()
        )
        pending[KEY_UPDATE_CHECK_INTERVAL] = interval
        hide_badge = normalize_hide_update_available_badge(
            self._chk_hide_update_available.isChecked()
        )
        pending[KEY_HIDE_UPDATE_AVAILABLE_BADGE] = hide_badge
        if hasattr(self._app, "apply_hide_update_available_badge"):
            deferred.append(
                lambda h=hide_badge: self._app.apply_hide_update_available_badge(h)
            )

        keep_in_tray = bool(self._chk_keep_running_in_tray.isChecked())
        pending[KEY_KEEP_RUNNING_IN_TRAY] = keep_in_tray
        if hasattr(self._app, "apply_keep_running_in_tray"):
            deferred.append(lambda k=keep_in_tray: self._app.apply_keep_running_in_tray(k))
        if autostart_is_supported():
            want_autostart = bool(self._chk_autostart.isChecked())
            if want_autostart != read_autostart_enabled():
                set_autostart_enabled(want_autostart)

        requested = normalize_export_folder(self._edit_export_folder.text()) or default_export_dir()
        folder, fell_back = ensure_usable_export_folder(requested)
        if fell_back:
            notify_export_folder_fallback(
                self, requested, folder, use_dialog=True
            )
        stored = export_folder_to_store(folder)
        pending[KEY_PERMANENT_EXPORT_FOLDER] = stored
        blob = prev.get("render_export_settings")
        if isinstance(blob, dict):
            export_blob = dict(blob)
            export_blob["save_dir"] = stored
            pending["render_export_settings"] = export_blob
        apply_export_folder(self._app, folder, persist=False)
        self._committed_export_folder = folder
        self._edit_export_folder.setText(folder)
        self._refresh_export_folder_hint()

        render_tab = normalize_render_tab(self._combo_render_tab.currentData())
        pending[KEY_DEFAULT_RENDER_TAB] = render_tab
        self._committed_render_tab = render_tab
        apply_default_render_tab(self._app, render_tab)

        desktop_layout = normalize_desktop_render_layout(
            self._combo_desktop_render.currentData()
        )
        pending[KEY_DESKTOP_RENDER_LAYOUT] = desktop_layout
        # Air-gap only — middle splitter opt-in removed (Emily 4 Sep 2026).
        pending[KEY_PORTABLE_LIKE_MIDDLE_SPLITTER] = False
        layout_apply = desktop_layout != getattr(
            self, "_committed_desktop_render", desktop_layout
        )
        if layout_apply and hasattr(self._app, "apply_desktop_render_layout"):
            deferred.append(self._app.apply_desktop_render_layout)
        self._committed_desktop_render = desktop_layout

        pending[KEY_NOTIFY_ON_RENDER_COMPLETE] = self._chk_notify.isChecked()
        pending[KEY_NOTIFY_ON_NEW_CLIP] = self._chk_notify_new_clip.isChecked()
        from steempeg.ui.settings_prefs import KEY_NEW_CLIP_POPUP_CORNER, normalize_new_clip_popup_corner

        corner = normalize_new_clip_popup_corner(self._combo_new_clip_corner.currentData())
        pending[KEY_NEW_CLIP_POPUP_CORNER] = corner
        popups = getattr(self._app, "_new_clip_popups", None)
        if popups is not None:
            deferred.append(lambda: popups.set_corner(corner))
        hide_notice_bell = not self._chk_show_notice_bell.isChecked()
        pending[KEY_HIDE_RELEASE_NOTICE_BELL] = hide_notice_bell
        if hide_notice_bell != load_hide_release_notice_bell(prev):
            sync_bell = getattr(self._app, "_sync_release_notice_bell_visibility", None)
            if sync_bell is not None:
                deferred.append(lambda: sync_bell(hide_notice_bell))
        pending[KEY_PAUSE_PREVIEW_DURING_RENDER] = self._chk_pause_preview.isChecked()
        from steempeg.ui.settings_prefs import (
            KEY_FRIENDLY_REPEAT_RENDER_TITLES,
            load_friendly_repeat_render_titles,
        )

        friendly_repeats = bool(self._chk_friendly_repeat_titles.isChecked())
        pending[KEY_FRIENDLY_REPEAT_RENDER_TITLES] = friendly_repeats
        if friendly_repeats != load_friendly_repeat_render_titles(prev):
            if hasattr(self._app, "apply_friendly_repeat_render_titles"):
                deferred.append(self._app.apply_friendly_repeat_render_titles)
        prio = self._combo_priority.currentData()
        pending[KEY_RENDER_PROCESS_PRIORITY] = prio if prio else PRIORITY_NORMAL

        self._stop_visual_preview_timers()

        ui_theme = normalize_ui_theme(self._combo_ui_theme.currentData())
        pending[KEY_UI_THEME] = ui_theme
        target_scale = normalize_interface_scale(
            self._combo_interface_scale.currentData()
        )
        pending[KEY_INTERFACE_SCALE] = target_scale
        scale_controller = getattr(QApplication.instance(), "native_interface_scale", None)
        if scale_controller is not None:
            want_percent = int(target_scale or 100)
            if want_percent != int(scale_controller.scale.percent):
                deferred.append(lambda s=target_scale: self._apply_live_interface_scale(s))
        pending[KEY_LIBRARY_IMAGE_QUALITY] = normalize_library_image_quality(
            self._combo_library_image_quality.currentData()
        )
        live_scale = self._chk_live_interface_scale.isChecked()
        pending[KEY_LIVE_INTERFACE_SCALE] = live_scale
        pending[KEY_EXPERIMENTAL_NATIVE_SCALE] = live_scale
        opened_theme = normalize_ui_theme(
            getattr(self, "_committed_ui_theme", DEFAULT_UI_THEME)
        )
        live_theme = normalize_ui_theme(get_ui_theme())
        if ui_theme != live_theme:
            logging.info(
                "UI theme applied → %s (runtime was %s; settings.json)",
                ui_theme,
                live_theme,
            )
            deferred.append(lambda t=ui_theme: self._refresh_ui_theme(t))
        elif ui_theme != opened_theme:
            logging.info("UI theme persisted → %s (already live)", ui_theme)
        self._committed_ui_theme = ui_theme

        ui_font = normalize_ui_font(
            self._combo_ui_font.currentData()
            if self._combo_ui_font is not None
            else getattr(self, "_committed_ui_font", UI_FONT_DEFAULT)
        )
        if ui_font_preference_supported() and self._combo_ui_font is not None:
            pending[KEY_UI_FONT] = ui_font
            opened_font = normalize_ui_font(
                getattr(self, "_committed_ui_font", UI_FONT_DEFAULT)
            )
            if ui_font != opened_font:
                logging.info("UI font applied → %s", ui_font)
                deferred.append(lambda f=ui_font: self._refresh_ui_font(f))
            self._committed_ui_font = ui_font

        shape = normalize_icon_shape(self._combo_icon_shape.currentData())
        pending[KEY_GAME_ICON_SHAPE] = shape
        set_icon_shape(shape)
        if shape != self._committed_icon_shape:
            deferred.append(lambda s=shape: self._refresh_icon_shapes(s))
        self._committed_icon_shape = shape

        card_style = normalize_clip_card_style(self._combo_clip_card_style.currentData())
        pending[KEY_CLIP_CARD_STYLE] = card_style
        pending[KEY_CLIP_CARD_STYLE_REV] = CLIP_CARD_STYLE_REV_CURRENT
        set_clip_card_style(card_style)
        if card_style != self._committed_clip_card_style:
            deferred.append(lambda s=card_style: self._refresh_clip_card_styles(s))
        self._committed_clip_card_style = card_style

        combo_hover_preview = getattr(self, "_combo_clip_card_hover_preview", None)
        delay_sec = normalize_clip_card_hover_preview_delay_sec(
            combo_hover_preview.currentData()
            if combo_hover_preview is not None
            else get_clip_card_hover_preview_delay_sec()
        )
        pending[KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC] = delay_sec
        pending[KEY_CLIP_CARD_HOVER_PREVIEW] = delay_sec > 0
        set_clip_card_hover_preview_delay_sec(delay_sec)
        if delay_sec == 0 and hasattr(self._app, "stop_clip_card_hover_preview"):
            deferred.append(self._app.stop_clip_card_hover_preview)
        self._committed_clip_card_hover_preview_delay_sec = delay_sec

        sides = normalize_shell_side_layout(self._combo_shell_sides.currentData())
        pending[KEY_SHELL_SIDE_LAYOUT] = sides
        set_shell_side_layout(sides)
        if sides != getattr(self, "_committed_shell_sides", sides):
            deferred.append(lambda s=sides: self._refresh_shell_sides(s))
        self._committed_shell_sides = sides

        chk_hide = getattr(self, "_chk_hide_splitter_handles", None)
        hide_handles = bool(chk_hide.isChecked()) if chk_hide is not None else False
        hover = (
            True
            if hide_handles
            else normalize_queue_hover(self._chk_queue_hover.isChecked())
        )
        pending[KEY_QUEUE_HOVER] = hover
        set_queue_hover(hover)
        if hover != getattr(self, "_committed_queue_hover", hover):
            deferred.append(lambda h=hover: self._refresh_queue_hover(h))
        self._committed_queue_hover = hover

        hide_hints = bool(self._chk_hide_helper_text.isChecked())
        pending[KEY_HIDE_SETTINGS_HINTS] = hide_hints
        self._committed_hide_helper_text = hide_hints

        shell_tools = normalize_desktop_shell_tools_in_title_bar(
            self._chk_shell_tools_title.isChecked()
        )
        pending[KEY_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR] = shell_tools
        set_desktop_shell_tools_in_title_bar(shell_tools)
        if shell_tools != getattr(self, "_committed_shell_tools_title", shell_tools):
            deferred.append(lambda e=shell_tools: self._refresh_shell_tools_title(e))
        self._committed_shell_tools_title = shell_tools

        header_layout = normalize_header_layout(self._combo_header_layout.currentData())
        pending[KEY_PLAYER_HEADER_LAYOUT] = header_layout
        set_header_layout(header_layout)
        if header_layout != self._committed_header_layout:
            deferred.append(lambda l=header_layout: self._refresh_header_layout(l))
        self._committed_header_layout = header_layout

        header_size = normalize_player_header_size(self._combo_header_size.currentData())
        pending[KEY_PLAYER_HEADER_SIZE] = header_size
        pending[KEY_PLAYER_HEADER_SIZE_REV] = PLAYER_HEADER_SIZE_REV_CURRENT
        set_player_header_size(header_size)
        if header_size != self._committed_header_size:
            deferred.append(lambda s=header_size: self._refresh_header_size(s))
        self._committed_header_size = header_size

        player_layout = normalize_player_layout(self._combo_player_layout.currentData())
        pending[KEY_PLAYER_LAYOUT] = player_layout
        set_player_layout(player_layout)
        if player_layout != self._committed_player_layout:
            deferred.append(lambda l=player_layout: self._refresh_player_layout(l))
        self._committed_player_layout = player_layout

        player_outline = normalize_player_outline(
            self._combo_player_outline.currentData()
        )
        pending[KEY_PLAYER_OUTLINE] = player_outline
        set_player_outline(player_outline)
        if player_outline != self._committed_player_outline:
            deferred.append(lambda m=player_outline: self._refresh_player_outline(m))
        self._committed_player_outline = player_outline

        strip_size = normalize_timeline_strip_size(self._combo_timeline_strip.currentData())
        pending[KEY_TIMELINE_STRIP_SIZE] = strip_size
        pending[KEY_TIMELINE_STRIP_SIZE_REV] = TIMELINE_STRIP_SIZE_REV_CURRENT
        set_timeline_strip_size(strip_size)
        if strip_size != self._committed_timeline_strip:
            deferred.append(lambda s=strip_size: self._refresh_timeline_strip(s))
        self._committed_timeline_strip = strip_size

        vol_ceiling = normalize_volume_boost_ceiling(
            self._combo_volume_ceiling.currentData()
        )
        spd_ceiling = normalize_speed_boost_ceiling(
            self._combo_speed_ceiling.currentData()
        )
        pending[KEY_VOLUME_BOOST_CEILING] = vol_ceiling
        pending[KEY_SPEED_BOOST_CEILING] = spd_ceiling
        set_volume_boost_ceiling(vol_ceiling)
        set_speed_boost_ceiling(spd_ceiling)
        if (
            vol_ceiling != self._committed_volume_ceiling
            or spd_ceiling != self._committed_speed_ceiling
        ):
            deferred.append(
                lambda v=vol_ceiling, s=spd_ceiling: self._refresh_player_boost(v, s)
            )
        self._committed_volume_ceiling = vol_ceiling
        self._committed_speed_ceiling = spd_ceiling

        date_fmt = normalize_date_format(self._combo_date_format.currentData())
        clock_fmt = normalize_clock_format(self._combo_clock_format.currentData())
        tz = normalize_display_timezone(self._combo_timezone.currentData())
        date_changed = (
            normalize_date_format(prev.get(KEY_DATE_FORMAT)) != date_fmt
            or normalize_clock_format(prev.get(KEY_CLOCK_FORMAT)) != clock_fmt
            or normalize_display_timezone(prev.get(KEY_DISPLAY_TIMEZONE)) != tz
        )
        pending[KEY_DATE_FORMAT] = date_fmt
        pending[KEY_CLOCK_FORMAT] = clock_fmt
        pending[KEY_DISPLAY_TIMEZONE] = tz

        pending[KEY_MARKER_JUMP_OFFSET_MS] = normalize_marker_jump_offset_ms(
            self._combo_marker_jump.currentData()
        )
        pending[KEY_MARKER_TRIM_OFFSET_MS] = normalize_marker_trim_offset_ms(
            self._combo_marker_trim.currentData()
        )
        pending[KEY_TRIM_BUTTON_OFFSET_MS] = normalize_trim_button_offset_ms(
            self._combo_trim_button.currentData()
        )
        on_strip = normalize_markers_on_strip(self._chk_markers_on_strip.isChecked())
        pending[KEY_MARKERS_ON_STRIP] = on_strip
        set_markers_on_strip(on_strip)
        if on_strip != self._committed_markers_on_strip:
            deferred.append(lambda e=on_strip: self._refresh_markers_on_strip(e))
        self._committed_markers_on_strip = on_strip
        pending[KEY_STARTUP_LIBRARY_SCAN] = normalize_startup_library_scan(
            self._combo_startup_scan.currentData()
        )
        from steempeg.ui.workspace_session import RESTORE_WORKSPACE

        if self._workspace_session_override is not None:
            pending[RESTORE_WORKSPACE] = self._workspace_session_override

        cache_gb = normalize_media_cache_limit_gb(self._combo_cache_limit.currentData())
        pending[KEY_MEDIA_CACHE_LIMIT_GB] = cache_gb
        cache_dir = getattr(self._app, "cache_dir", None)

        def _prune_cache() -> None:
            try:
                from steempeg.infra.media_cache import prune_media_cache

                prune_media_cache(cache_dir, cache_gb)
            except Exception:
                logging.exception("media cache prune on Save failed")

        deferred.append(_prune_cache)

        pending[KEY_APP_LOG_LEVEL] = normalize_log_level(
            self._combo_app_log.currentData(), default=DEFAULT_APP_LOG_LEVEL
        )
        pending[KEY_FFMPEG_LOG_LEVEL] = normalize_log_level(
            self._combo_ffmpeg_log.currentData(), default=DEFAULT_FFMPEG_LOG_LEVEL
        )
        pending[KEY_MPV_LOG_LEVEL] = normalize_log_level(
            self._combo_mpv_log.currentData(), default=DEFAULT_MPV_LOG_LEVEL
        )
        pending[KEY_CONFIRM_BEFORE_DELETE] = self._chk_confirm_delete.isChecked()
        pending[KEY_REMEMBER_LIBRARY_TAB] = self._chk_remember_tab.isChecked()
        pending[KEY_LIBRARY_ALLOW_LIST_VIEW] = self._chk_allow_list.isChecked()

        shots = normalize_screenshots_folder(self._edit_screenshots.text())
        if not shots:
            shots = default_screenshots_dir()
        else:
            try:
                os.makedirs(shots, exist_ok=True)
            except OSError:
                shots = default_screenshots_dir()
        pending[KEY_SCREENSHOTS_FOLDER] = shots
        self._edit_screenshots.setText(shots)
        if hasattr(self._app, "screenshots_dir"):
            self._app.screenshots_dir = shots

        pending[KEY_HWDEC_PREVIEW] = normalize_hwdec_preview(self._combo_hwdec.currentData())

        hk_buttons = getattr(self, "_hotkey_buttons", None)
        if hk_buttons:
            from steempeg.ui.player_hotkeys import (
                KEY_PLAYER_HOTKEYS,
                normalize_player_hotkeys,
                set_player_hotkeys,
            )

            normalized_hk = normalize_player_hotkeys(
                {aid: btn.binding() for aid, btn in hk_buttons.items()}
            )
            pending[KEY_PLAYER_HOTKEYS] = normalized_hk
            set_player_hotkeys(normalized_hk)

        dev_mode = normalize_dev_mode(self._chk_dev_mode.isChecked())
        steempeg_pro = normalize_steempeg_pro(getattr(self, "_steempeg_pro", False))
        deck_controls = normalize_deck_controls(self._chk_deck_controls.isChecked())
        deck_style = normalize_deck_controls_style(self._combo_deck_style.currentData())
        pending[KEY_DEV_MODE] = dev_mode
        pending[KEY_STEEMPEG_PRO] = steempeg_pro
        pending[KEY_DECK_CONTROLS] = deck_controls
        pending[KEY_DECK_CONTROLS_STYLE] = deck_style
        if hasattr(self._app, "_refresh_dev_button_visibility"):
            deferred.append(self._app._refresh_dev_button_visibility)
        if hasattr(self._app, "_refresh_steempeg_pro_chrome"):
            deferred.append(self._app._refresh_steempeg_pro_chrome)
        if hasattr(self._app, "_sync_library_view_toggle_for_mode"):
            deferred.append(self._app._sync_library_view_toggle_for_mode)

        shell = self._combo_shell.currentData()
        if shell in (UI_SHELL_DESKTOP, UI_SHELL_PORTABLE):
            pending[UI_SHELL_KEY] = shell
        if getattr(self, "_chk_ask_shell", None) is not None and self._chk_ask_shell.isEnabled():
            pending[UI_SHELL_ASK_KEY] = self._chk_ask_shell.isChecked()
        elif is_steamdeck_build():
            pending[UI_SHELL_ASK_KEY] = False

        hide_handles = bool(self._chk_hide_splitter_handles.isChecked())
        prev_hide = load_hide_splitter_handles(prev)
        hide_changed = hide_handles != prev_hide
        pending[KEY_HIDE_SPLITTER_HANDLES] = hide_handles
        # The spins belong to the hidden-handles layout. An ordinary Save
        # (audio spread, theme, …) must not write them or paint them onto
        # the drag. With the handles showing, the drag is the width.
        baseline = getattr(self, "_pane_percent_baseline", None)
        if baseline is None:
            baseline = load_shell_pane_percents(prev)
        pane_percents = self._shell_pane_percent_values()
        percents_changed = pane_percents != baseline
        queue_changed = pane_percents[2] != baseline[2]
        if percents_changed and self._pane_queue_is_hover():
            # The floating queue's width is independent. An edit to one side
            # must not save the other side's temporary minimum-width clamp.
            previous = read_shell_pane_percents(prev)
            if previous is not None and load_queue_hover(prev):
                pair = previous[:2] if pane_percents[:2] == baseline[:2] else pane_percents[:2]
                queue = previous[2] if pane_percents[2] == baseline[2] else pane_percents[2]
                pane_percents = (*pair, queue)
        if hide_handles and percents_changed:
            pending[KEY_SHELL_PANE_PERCENTS] = list(pane_percents)
            win_w, shell_w = self._shell_pane_measure()
            if win_w > 0 and shell_w > 0 and queue_changed:
                from steempeg.ui.layout_defaults import (
                    fit_shell_pane_pixels,
                    shell_percents_to_pixels,
                )

                hover = self._pane_queue_is_hover()
                from steempeg.ui.portable_splitter_reveal import live_shell_pane_limits

                limits = live_shell_pane_limits(self._app, win_w, shell_w, hover=hover)
                clips_w, player_w, queue_w = shell_percents_to_pixels(
                    pane_percents[0],
                    pane_percents[1],
                    pane_percents[2],
                    shell=shell_w,
                    window=win_w,
                    hover=hover,
                )
                _clips_w, _player_w, queue_w = fit_shell_pane_pixels(
                    clips_w,
                    player_w,
                    queue_w,
                    limits,
                    shell_w,
                    hover=hover,
                    changed="queue",
                )
                pending["queue_panel_width"] = int(queue_w)
        if hide_changed or (hide_handles and percents_changed):
            if hasattr(self._app, "apply_hidden_shell_splitter_handles"):
                def _apply_pane_layout():
                    self._app.apply_hidden_shell_splitter_handles()
                    if hide_handles and percents_changed:
                        from steempeg.ui.portable_splitter_reveal import _apply_percents_keeping_drag

                        _apply_percents_keeping_drag(self._app, pane_percents)
                        # An explicit width choice must survive showing handles,
                        # just like a deliberate handle drag in this session.
                        self._app._shell_pane_user_drag = True

                deferred.append(_apply_pane_layout)

        if hasattr(self._app, "save_user_settings_batch"):
            saved = self._app.save_user_settings_batch(pending)
        else:
            saved = True
            for key, value in pending.items():
                if hasattr(self._app, "save_user_settings"):
                    if not self._app.save_user_settings(key, value):
                        saved = False
                else:
                    self._save_setting(key, value)
        if not saved:
            from steempeg.ui.message_dialog import steempeg_warning

            steempeg_warning(
                self,
                "Settings not saved",
                "Could not write settings.json.",
                detail="Check that the Steempeg cache folder is writable, then try again.",
            )
            return None

        merged = dict(prev)
        merged.update(pending)
        gamepad = getattr(self._app, "_linux_gamepad", None)
        if gamepad is not None:
            gamepad.set_enabled(deck_controls)
        workspace = getattr(self._app, "_workspace_session", None)
        if workspace is not None:
            workspace.refresh_settings()
        qt_app = QApplication.instance()
        scale_controller = getattr(qt_app, "native_interface_scale", None)
        shortcuts_enabled = pending[KEY_LIVE_INTERFACE_SCALE]
        if scale_controller is not None:
            scale_controller.set_shortcuts_enabled(shortcuts_enabled)
        if self._settings_snapshot is not None:
            self._settings_snapshot.record_save(prev, pending)
        try:
            configure_runtime_prefs(merged)
        except Exception:
            logging.exception("configure_runtime_prefs after settings write failed")

        if date_changed and hasattr(self._app, "refresh_library_datetime_displays"):
            deferred.append(self._app.refresh_library_datetime_displays)

        logging.info(
            "Settings persisted in %.0f ms (%d deferred task(s))",
            (time.perf_counter() - t0) * 1000,
            len(deferred),
        )
        return deferred

    def _save(self) -> None:
        """Save the form and close Settings."""
        self._commit_settings(close=True)

    def _apply(self) -> None:
        """Save a new Cancel baseline while keeping Settings open."""
        if getattr(self, "_apply_in_progress", False) or not self._form_has_unsaved_changes():
            return
        self._apply_in_progress = True
        self._update_apply_state()
        self._btn_apply.set_busy(True)
        try:
            self._commit_settings(close=False)
        finally:
            self._apply_in_progress = False
            self._btn_apply.set_busy(False)
            self._update_apply_state()

    def _commit_settings(self, *, close: bool) -> None:
        import logging
        import time

        commit_at = time.perf_counter()
        self._stop_visual_preview_timers()
        baseline = {key: value for key, value in vars(self).items() if key.startswith("_committed_")}
        try:
            deferred = self._persist_settings()
        except Exception:
            self._restore_commit_baseline(baseline)
            self._update_apply_state()
            raise
        if deferred is None:
            self._restore_commit_baseline(baseline)
            self._update_apply_state()
            return
        if close:
            self.accept()
        total_ms = (time.perf_counter() - commit_at) * 1000
        if type(self)._settings_telemetry_enabled(self._app) or total_ms >= 100.0:
            logging.info(
                "[settings-tel] %s total=%.1fms deferred=%d",
                "save" if close else "apply",
                total_ms,
                len(deferred),
            )
        if not deferred:
            self._reset_apply_baseline()
            return

        def _run_deferred() -> None:
            t0 = time.perf_counter()
            for fn in deferred:
                try:
                    fn()
                except Exception:
                    logging.exception("Settings %s callback failed", "Save" if close else "Apply")
            logging.info(
                "Settings %s callbacks finished in %.0f ms",
                "Save" if close else "Apply",
                (time.perf_counter() - t0) * 1000,
            )

        if close:
            QTimer.singleShot(0, _run_deferred)
        else:
            # Finish this Apply before later edits can start another preview.
            _run_deferred()
        self._reset_apply_baseline()

    def _restore_commit_baseline(self, baseline: dict) -> None:
        """A failed write must not replace the values Cancel restores."""
        for key in list(vars(self)):
            if key.startswith("_committed_") and key not in baseline:
                delattr(self, key)
        for key, value in baseline.items():
            setattr(self, key, value)
