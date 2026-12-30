"""App-wide Settings dialog — prefs that are not one click away elsewhere."""
from __future__ import annotations

import logging
import os
import sys
import time
from copy import deepcopy
from PySide6.QtCore import QEvent, QObject, QPointF, QSignalBlocker, Qt, QSize, QTimer
from PySide6.QtGui import QColor, QFontInfo, QIcon, QPainter, QPen, QPixmap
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
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from steempeg.ui.icon_assets import eye_off_icon, load_icon, load_pixmap, title_bar_info_pixmap
from steempeg.ui.icon_utils import app_window_icon
from steempeg.core.library_image_quality import (
    KEY_LIBRARY_IMAGE_QUALITY, LIBRARY_IMAGE_QUALITY_LABELS, normalize_library_image_quality,
)
from steempeg.ui.pro_appearance import (
    DEFAULT_PRO_ACCENT,
    KEY_PRO_ACCENT_COLOR,
    KEY_PRO_RED_ACCENTS,
    KEY_PRO_RED_LOGO,
    KEY_PRO_RENDER_BAR_ACCENT,
    normalize_pro_accent,
)
from steempeg.ui import design_tokens as tok
from steempeg.ui.design_tokens import (
    KEY_UI_FONT,
    UI_FONT_DEFAULT,
    UI_FONT_LABELS,
    apply_ui_font_preference,
    normalize_ui_font,
    ui_font_preference_supported,
)
from steempeg.ui.icon_shape import (
    ICON_SHAPE_DEFAULT,
    ICON_SHAPE_LABELS,
    KEY_GAME_ICON_SHAPE,
    get_icon_shape,
    normalize_icon_shape,
    set_icon_shape,
)
from steempeg.ui.clip_card_style import (
    CARD_STYLE_DEFAULT,
    CARD_STYLE_LABELS,
    CLIP_CARD_STYLE_REV_CURRENT,
    KEY_CLIP_CARD_STYLE,
    KEY_CLIP_CARD_STYLE_REV,
    get_clip_card_style,
    migrate_clip_card_style_in_settings,
    normalize_clip_card_style,
    set_clip_card_style,
)
from steempeg.ui.player_header_layout import (
    HEADER_LAYOUT_DEFAULT,
    HEADER_LAYOUT_LABELS,
    KEY_PLAYER_HEADER_LAYOUT,
    get_header_layout,
    normalize_header_layout,
    set_header_layout,
)
from steempeg.ui.player_layout import (
    KEY_PLAYER_LAYOUT,
    PLAYER_LAYOUT_DEFAULT,
    PLAYER_LAYOUT_LABELS,
    get_player_layout,
    normalize_player_layout,
    set_player_layout,
)
from steempeg.ui.player_outline import (
    KEY_PLAYER_OUTLINE,
    PLAYER_OUTLINE_DEFAULT,
    PLAYER_OUTLINE_LABELS,
    get_player_outline,
    normalize_player_outline,
    set_player_outline,
)
from steempeg.ui.player_header_size import (
    KEY_PLAYER_HEADER_SIZE,
    KEY_PLAYER_HEADER_SIZE_REV,
    PLAYER_HEADER_DEFAULT,
    PLAYER_HEADER_SIZE_LABELS,
    PLAYER_HEADER_SIZE_REV_CURRENT,
    get_player_header_size,
    migrate_player_header_size_in_settings,
    normalize_player_header_size,
    set_player_header_size,
)
from steempeg.ui.player_boost import (
    KEY_SPEED_BOOST_CEILING,
    KEY_VOLUME_BOOST_CEILING,
    SPEED_CEILING_DEFAULT,
    SPEED_CEILING_LABELS,
    VOLUME_CEILING_DEFAULT,
    VOLUME_CEILING_LABELS,
    get_speed_boost_ceiling,
    get_volume_boost_ceiling,
    normalize_speed_boost_ceiling,
    normalize_volume_boost_ceiling,
    set_speed_boost_ceiling,
    set_volume_boost_ceiling,
)
from steempeg.ui.timeline_strip_size import (
    KEY_TIMELINE_STRIP_SIZE,
    KEY_TIMELINE_STRIP_SIZE_REV,
    TIMELINE_STRIP_DEFAULT,
    TIMELINE_STRIP_LABELS,
    TIMELINE_STRIP_SIZE_REV_CURRENT,
    get_timeline_strip_size,
    migrate_timeline_strip_size_in_settings,
    normalize_timeline_strip_size,
    set_timeline_strip_size,
)
from steempeg.ui.message_dialog import (
    dialog_theme,
    steempeg_information,
    steempeg_question,
    steempeg_warning,
)
from steempeg.infra.autostart import (
    autostart_is_supported,
    read_autostart_enabled,
    set_autostart_enabled,
)
from steempeg.ui.tray import tray_is_supported
from steempeg.ui.shell_chooser import (
    UI_SHELL_ASK_KEY,
    UI_SHELL_DESKTOP,
    UI_SHELL_KEY,
    UI_SHELL_PORTABLE,
    is_steamdeck_build,
    load_ask_ui_shell,
    load_ui_shell,
)
from steempeg.ui.settings_prefs import (
    KEY_HIDE_KOFI,
    load_hide_kofi,
    KEY_HIDE_RELEASE_NOTICE_BELL,
    load_hide_release_notice_bell,
    CLOCK_FORMAT_LABELS,
    DATE_FORMAT_LABELS,
    DEFAULT_MARKERS_ON_STRIP,
    DISPLAY_TIMEZONE_LABELS,
    HWDEC_LABELS,
    INTERFACE_SCALE_LABELS,
    KEY_APP_LOG_LEVEL,
    KEY_CLOCK_FORMAT,
    KEY_CLIP_CARD_HOVER_PREVIEW,
    KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC,
    CLIP_CARD_HOVER_PREVIEW_DELAY_LABELS,
    KEY_CONFIRM_BEFORE_DELETE,
    KEY_DATE_FORMAT,
    KEY_DEFAULT_RENDER_TAB,
    KEY_DECK_CONTROLS,
    KEY_DECK_CONTROLS_STYLE,
    DECK_STYLE_SIMPLE,
    DECK_STYLE_ACTIONS,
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
    LOG_LEVEL_LABELS,
    MARKER_JUMP_LABELS,
    MARKER_TRIM_LABELS,
    MEDIA_CACHE_LIMIT_LABELS,
    DESKTOP_RENDER_LAYOUT_LABELS,
    RENDER_TAB_LABELS,
    SHELL_SIDE_LAYOUT_LABELS,
    STARTUP_SCAN_LABELS,
    TRIM_BUTTON_LABELS,
    TZ_SYSTEM,
    UPDATE_INTERVAL_LABELS,
    apply_default_render_tab,
    apply_export_folder,
    configure_runtime_prefs,
    default_export_dir,
    default_screenshots_dir,
    ensure_usable_export_folder,
    export_folder_to_store,
    is_outside_default_rendered,
    load_app_log_level,
    load_clock_format,
    load_confirm_before_delete,
    load_date_format,
    load_default_render_tab,
    load_deck_controls,
    load_deck_controls_style,
    load_dev_mode,
    resolve_steempeg_pro,
    load_desktop_render_layout,
    load_live_interface_scale,
    load_display_timezone,
    load_ffmpeg_log_level,
    load_hwdec_preview,
    load_hide_settings_hints,
    load_hide_splitter_handles,
    load_hide_update_available_badge,
    load_keep_running_in_tray,
    DEFAULT_SHELL_PANE_PERCENTS,
    load_shell_pane_percents,
    read_shell_pane_percents,
    load_marker_jump_offset_ms,
    load_marker_trim_offset_ms,
    load_markers_on_strip,
    load_media_cache_limit_gb,
    load_mpv_log_level,
    load_remember_library_tab,
    load_library_allow_list_view,
    load_queue_hover,
    load_desktop_shell_tools_in_title_bar,
    load_shell_side_layout,
    load_startup_library_scan,
    load_trim_button_offset_ms,
    normalize_clock_format,
    normalize_clip_card_hover_preview,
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
    resolve_permanent_export_folder,
    resolve_screenshots_folder,
    resolve_update_check_interval,
    set_markers_on_strip,
    get_clip_card_hover_preview_delay_sec,
    set_clip_card_hover_preview_delay_sec,
    get_queue_hover,
    set_queue_hover,
    set_desktop_shell_tools_in_title_bar,
    set_shell_side_layout,
    get_shell_side_layout,
    DEFAULT_QUEUE_HOVER,
    DEFAULT_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR,
    DEFAULT_APP_LOG_LEVEL,
    DEFAULT_FFMPEG_LOG_LEVEL,
    DEFAULT_MPV_LOG_LEVEL,
    DEFAULT_SHELL_SIDE_LAYOUT,
)
from steempeg.ui import settings_layouts
from steempeg.ui.widgets.combo_chrome import apply_dark_combo_popup
from steempeg.ui.widgets.dialog_chrome import SteempegDialog
from steempeg.ui.widgets.steempeg_check import SteempegCheckBox
from steempeg.ui.ui_theme import (
    DEFAULT_UI_THEME,
    KEY_UI_THEME,
    UI_THEME_LABELS,
    get_ui_theme,
    normalize_ui_theme,
)
from steempeg.ui.settings_warmup import _SettingsSnapshot, _SettingsWarmup, _load_settings, schedule_settings_warmup


from steempeg.ui.settings_constants import (
    HINT_DISMISS_KEYS,
    KEY_NOTIFY_ON_NEW_CLIP,
    KEY_NOTIFY_ON_RENDER_COMPLETE,
    KEY_PAUSE_PREVIEW_DURING_RENDER,
    KEY_RENDER_PROCESS_PRIORITY,
    KEY_SMALL_SCREEN_WARNING_DISMISSED,
    PRIORITY_ABOVE,
    PRIORITY_HIGH,
    PRIORITY_NORMAL,
    _HINT,
    _PRIORITY_LABELS,
    _SECTION,
    _apply_scroll_surface_palette,
    _make_pro_exit_icon,
    _make_pro_upgrade_icon,
    _pro_action_button_stylesheet,
    _pro_kofi_support_stylesheet,
    _render_pro_icon,
    _settings_scroll_stylesheet,
)


_SETTINGS_DESIGN_W = 540


_SETTINGS_RAIL_DESIGN_W = 780


_SETTINGS_RAIL_MIN_W = 640


_SETTINGS_DESIGN_H = 560


_SETTINGS_HEIGHT_FRAC = 0.85


_SETTINGS_MIN_H = 320


def _tab_page(parent) -> tuple[QWidget, QVBoxLayout]:
    page = QWidget(parent)
    layout = QVBoxLayout(page)
    layout.setContentsMargins(12, 12, 12, 12)
    layout.setSpacing(10)
    return page, layout


def _settings_max_height(parent) -> int:
    """Cap Settings height to ~85% of the Steempeg window (or screen work area)."""
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication, QWidget

    host = parent
    if isinstance(parent, QWidget):
        win = parent.window()
        if win is not None:
            host = win

    host_h = 0
    if host is not None and hasattr(host, "height"):
        try:
            host_h = int(host.height())
        except Exception:
            host_h = 0
    if host_h <= 0:
        aw = QApplication.activeWindow()
        if aw is not None:
            host_h = int(aw.height())
            host = aw

    max_h = int(host_h * _SETTINGS_HEIGHT_FRAC) if host_h > 0 else 0

    screen = None
    try:
        if host is not None and hasattr(host, "screen"):
            screen = host.screen()
    except Exception:
        screen = None
    if screen is None:
        screen = QGuiApplication.primaryScreen()
    if screen is not None:
        avail_h = int(screen.availableGeometry().height() * _SETTINGS_HEIGHT_FRAC)
        max_h = min(max_h, avail_h) if max_h > 0 else avail_h

    return max(_SETTINGS_MIN_H, max_h) if max_h > 0 else _SETTINGS_DESIGN_H


class _SettingsTabScroll(QScrollArea):
    """Per-tab scroll body — compact size hints so the dialog does not grow to content."""

    def sizeHint(self) -> QSize:
        return QSize(400, 280)

    def minimumSizeHint(self) -> QSize:
        return QSize(200, 120)





def _scroll_settings_tab(inner: QWidget, bg: str | None = None, *, parent=None) -> QScrollArea:
    """Wrap a settings tab page; lavender pill scrollbar matches the library."""
    from steempeg.ui.library.library_styles import install_library_vertical_scrollbar

    bg = bg or tok.BG_SHELL
    inner.setObjectName("settingsPageInner")
    inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

    scroll = _SettingsTabScroll(parent)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    scroll.setMinimumHeight(0)
    _apply_scroll_surface_palette(scroll.viewport(), bg)
    scroll.setStyleSheet(_settings_scroll_stylesheet(bg))
    install_library_vertical_scrollbar(scroll)
    scroll.setWidget(inner)
    return scroll





def show_settings_dialog(app, *, settings_layout: str | None = None) -> None:
    """Opens Settings modally; Dev passes ``settings_layout`` to preview the other frames."""
    if hasattr(app, "_flush_live_interface_scale_save"):
        app._flush_live_interface_scale_save()
    opened_at = time.perf_counter()
    warmup = None
    if settings_layout is None and isinstance(getattr(app, "ui", None), QWidget):
        warmup = getattr(app, "_settings_warmup", None)
        if warmup is None:
            warmup = app._settings_warmup = _SettingsWarmup(app)
    dlg = warmup.take() if warmup is not None else None
    prepared = dlg is not None
    if dlg is None:
        if warmup is not None:
            dlg = warmup.build_for_opening()
        else:
            dlg = SettingsDialog(app, parent=getattr(app, "ui", None), settings_layout=settings_layout)
        dlg._last_finish_prep_ms = 0.0
        dlg._last_refresh_ms = 0.0
    built_ms = (time.perf_counter() - opened_at) * 1000

    def _log_open_timing() -> None:
        first_turn_ms = (time.perf_counter() - opened_at) * 1000
        map_ms = getattr(dlg, "_map_ms", 0.0)
        finish_prep_ms = getattr(dlg, "_last_finish_prep_ms", 0.0)
        refresh_ms = getattr(dlg, "_last_refresh_ms", 0.0)
        logging.info(
            "Settings opening: prepared=%s build_ms=%.1f map_ms=%.1f first_ui_turn_ms=%.1f",
            prepared,
            built_ms,
            map_ms,
            first_turn_ms,
        )
        if SettingsDialog._settings_telemetry_enabled(app) or first_turn_ms >= 100.0:
            try:
                dpr = float(dlg.devicePixelRatioF() or 1.0)
            except Exception:
                dpr = 1.0
            logging.info(
                "[settings-tel] open prepared=%s build=%.1fms finish_prep=%.1fms "
                "refresh=%.1fms map=%.1fms first_ui_turn=%.1fms dpr=%.2f layout=%s",
                prepared,
                built_ms,
                finish_prep_ms,
                refresh_ms,
                map_ms,
                first_turn_ms,
                dpr,
                getattr(dlg, "_settings_layout", "?"),
            )

    QTimer.singleShot(0, _log_open_timing)
    app._app_settings_dlg = dlg
    app._app_settings_open = True
    app._deck_app_settings_focus_idx = 0
    try:
        from steempeg.input.deck_navigation import (
            console_focus_ring_allowed,
            hide_deck_focus_ring,
        )

        if console_focus_ring_allowed(app):
            from steempeg.input.deck_navigation import reset_app_settings_deck_focus

            QTimer.singleShot(0, lambda: reset_app_settings_deck_focus(app))
        else:
            # Console off (Dev mode may still be on): no lavender DeckFocusRing.
            hide_deck_focus_ring(app)

            def _clear_settings_pad_focus(d=dlg) -> None:
                try:
                    fw = QApplication.focusWidget()
                    if fw is d or (fw is not None and d.isAncestorOf(fw)):
                        fw.clearFocus()
                except RuntimeError:
                    pass

            QTimer.singleShot(0, _clear_settings_pad_focus)
    except Exception:
        pass
    try:
        dlg.exec()
    finally:
        app._app_settings_open = False
        if getattr(app, "_app_settings_dlg", None) is dlg:
            app._app_settings_dlg = None
        try:
            from steempeg.input.deck_navigation import hide_deck_focus_ring

            hide_deck_focus_ring(app)
        except Exception:
            pass
        if warmup is None or not warmup.retain(dlg):
            dlg.deleteLater()
            if warmup is not None:
                warmup.schedule()


def maybe_show_small_screen_warning(app, ui_shell: str | None = None) -> None:
    """Startup tip when resolution / inches are below comfort (dismissable).

    Shown only in Desktop — cramped panels actually hurt there. Portable
    (PC and Deck) skips this modal; the shell chooser already warns inline.
    """
    try:
        from steempeg.ui.screen_metrics import (
            is_screen_undersized,
            screen_size_summary,
        )
        from steempeg.ui.shell_chooser import UI_SHELL_DESKTOP
    except Exception:
        return

    shell = ui_shell or getattr(app, "_ui_shell", None) or load_ui_shell()
    if shell != UI_SHELL_DESKTOP:
        return

    parent = getattr(app, "ui", None)
    if not is_screen_undersized(widget=parent):
        return

    settings = {}
    if hasattr(app, "load_user_settings"):
        try:
            settings = app.load_user_settings() or {}
        except Exception:
            settings = {}
    if settings.get(KEY_SMALL_SCREEN_WARNING_DISMISSED):
        return

    from steempeg.ui.message_dialog import steempeg_information_dont_ask

    summary = screen_size_summary(widget=parent)
    checked = steempeg_information_dont_ask(
        parent,
        "Small display",
        "Your screen is a bit small for Steempeg's comfort layout. "
        "You may see cramped panels or visual artifacts, especially in Desktop mode.",
        detail=(
            f"Detected: {summary}. Portable (theatre) usually fits small screens "
            "better. Switch shells anytime in Settings."
        ),
        checkbox_label="Don't show again",
    )
    if checked and hasattr(app, "save_user_settings"):
        app.save_user_settings(KEY_SMALL_SCREEN_WARNING_DISMISSED, True)


from steempeg.ui.settings_pane_layout import SettingsPaneLayoutMixin
from steempeg.ui.settings_previews import SettingsPreviewsMixin
from steempeg.ui.settings_persist import SettingsPersistMixin


class SettingsDialog(SettingsPaneLayoutMixin, SettingsPreviewsMixin, SettingsPersistMixin, SteempegDialog):
    """Application-wide preferences, including appearance and support.

    Stock frame is the section rail with cards; Dev can open the one-scroll or
    classic-tabs frame (``settings_layout``).
    """

    def __init__(self, app, parent=None, *, settings_layout: str | None = None,
                 prepared_settings: dict | None = None, **theme_kwargs):
        global _SECTION, _HINT
        _SECTION = (f"color: {tok.TEXT_TITLE}; font-size: 13px; font-weight: bold; "
                    f"background: transparent; font-family: {tok.FONT_APP};")
        _HINT = (f"color: {tok.TEXT_MUTED}; font-size: 11px; background: transparent; "
                 f"font-family: {tok.FONT_APP};")
        parent_w = parent or getattr(app, "ui", None)
        if not theme_kwargs.get("bar_color"):
            theme_kwargs = {**dialog_theme(parent_w), **theme_kwargs}
        super().__init__("Settings", parent_w, **theme_kwargs)
        if sys.platform.startswith("linux") and QApplication.platformName() == "xcb":
            # X11 does not publish WM_TRANSIENT_FOR for the normal window type.
            # A utility stays above its owner without GNOME attaching it like a dialog.
            self._dialog_window_flags = (
                self._dialog_window_flags & ~Qt.WindowType.WindowType_Mask
            ) | Qt.WindowType.Tool
            self.setWindowFlags(self._dialog_window_flags)
        self._owner_focus_timer = QTimer(self)
        self._owner_focus_timer.setSingleShot(True)
        self._owner_focus_timer.timeout.connect(self._restore_modal_focus)
        self._app = app
        self._combo_popups_mapped = False
        self._settings_preview_theme: str | None = None
        self._settings_preview_styled_pages: set[int] = set()
        self._settings_preview_combo_stale = False
        self._last_tab_index = 0
        self._last_finish_prep_ms = 0.0
        self._last_refresh_ms = 0.0
        self._settings_layout = settings_layouts.normalize_settings_layout(settings_layout)
        if self._settings_layout == settings_layouts.SETTINGS_LAYOUT_TABS:
            self._design_w = _SETTINGS_DESIGN_W
            self.setMinimumWidth(480)
        else:
            self._design_w = _SETTINGS_RAIL_DESIGN_W
            self.setMinimumWidth(_SETTINGS_RAIL_MIN_W)
        self.setMinimumHeight(_SETTINGS_MIN_H)
        self._live_scale_keep_centered = True
        self._apply_settings_geometry()

        settings = prepared_settings if prepared_settings is not None else _load_settings(app)
        self._settings_snapshot = settings if isinstance(settings, _SettingsSnapshot) else None
        self._form_builder = self._build_form(settings)
        if prepared_settings is None:
            self.finish_preparation()

    def prepare_next_step(self) -> bool:
        """Build one slice on the Qt thread. Return True when ready to show."""
        if self._form_builder is not None:
            try:
                next(self._form_builder)
            except StopIteration:
                self._form_builder = None
        return self._form_builder is None

    def finish_preparation(self) -> None:
        while not self.prepare_next_step():
            pass

    def _polish_combo_popups(self) -> None:
        if not self._combo_popups_mapped:
            super()._polish_combo_popups()
            self._combo_popups_mapped = True

    def _reset_modal_widget_cursors(self) -> None:
        # Qt sends Leave on hide. Reset our custom title hover without clearing
        # the explicit cursors that will be needed when the form opens again.
        self.reset_title_bar_chrome()

    def _resync_cursor_after_modal(self) -> None:
        title_bar = getattr(self.parentWidget(), "title_bar", None)
        if title_bar is not None and hasattr(title_bar, "clear_shell_tool_hover"):
            title_bar.clear_shell_tool_hover()
        else:
            super()._resync_cursor_after_modal()

    def exec(self):
        owner = self.parentWidget()
        if not sys.platform.startswith("linux") or owner is None:
            return super().exec()
        owner = owner.window()
        owner.installEventFilter(self)
        try:
            return super().exec()
        finally:
            self._owner_focus_timer.stop()
            owner.removeEventFilter(self)

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QEvent.Type.WindowActivate:
            self._owner_focus_timer.start(0)
        elif (event.type() == QEvent.Type.WindowStateChange
              and event.oldState() & Qt.WindowState.WindowMinimized
              and not watched.isMinimized()):
            self._owner_focus_timer.start(0)
        return super().eventFilter(watched, event)

    def _restore_modal_focus(self) -> None:
        owner = self.parentWidget()
        if (QApplication.activeModalWidget() is self and self.isVisible()
                and owner is not None and owner.window().isVisible()
                and not owner.window().isMinimized()):
            self.raise_()
            self.activateWindow()

    def refresh_before_opening(self, settings: dict) -> None:
        """Refresh values sourced from live state rather than saved preferences."""
        self._settings_search.clear()
        with QSignalBlocker(self._chk_autostart):
            self._chk_autostart.setChecked(read_autostart_enabled())
        hidden = load_hide_kofi(settings)
        if hidden != self._hide_kofi:
            self._hide_kofi = hidden
            self._sync_kofi_visibility()
        else:
            self._refresh_kofi_links()
        self._load_pane_spins(settings)
        self._refit_pane_percent_spins(seed_hover_queue=True, remember_baseline=True)
        self._sync_interface_scale_controls(settings)
        self._refresh_ui_font_status()
        if getattr(self, "_settings_preview_theme", None) is not None:
            self._preview_settings_window_theme(
                normalize_ui_theme(get_ui_theme()), skip_open_theme_combo=False
            )
        elif getattr(self, "_settings_preview_combo_stale", False):
            self._refresh_preview_theme_combo_only(normalize_ui_theme(get_ui_theme()))
        self._reset_apply_baseline()

    def _build_form(self, settings):
        app = self._app
        root = self.content_layout
        root.setSpacing(10)

        self._hide_kofi = load_hide_kofi(settings)
        self._settings_pages: list[tuple[str, QWidget, QVBoxLayout]] = []
        self._settings_frame = None

        # ----- General (Updates + Export + Render landing + Shell) -----
        general, g = _tab_page(self)
        g.addWidget(self._section("Updates"))
        upd_row = QHBoxLayout()
        upd_row.setSpacing(8)
        upd_lbl = QLabel("Check for updates")
        upd_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_update_interval = QComboBox()
        for value, label in UPDATE_INTERVAL_LABELS:
            self._combo_update_interval.addItem(label, value)
        cur_upd = resolve_update_check_interval(settings)
        uidx = self._combo_update_interval.findData(cur_upd)
        self._combo_update_interval.setCurrentIndex(max(0, uidx))
        upd_row.addWidget(upd_lbl)
        upd_row.addWidget(self._combo_update_interval, 1)
        g.addLayout(upd_row)
        self._chk_hide_update_available = SteempegCheckBox(
            "Never show Update Available badge"
        )
        self._chk_hide_update_available.setChecked(
            load_hide_update_available_badge(settings)
        )
        g.addWidget(self._chk_hide_update_available)

        yield
        g.addWidget(self._section("Export"))
        export_row = QHBoxLayout()
        export_row.setSpacing(8)
        self._edit_export_folder = QLineEdit()
        self._edit_export_folder.setAccessibleName("Export folder")
        self._edit_export_folder.setPlaceholderText(default_export_dir())
        self._committed_export_folder = resolve_permanent_export_folder(settings)
        self._edit_export_folder.setText(self._committed_export_folder)
        btn_browse_export = QPushButton("Browse…")
        btn_browse_export.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_browse_export.clicked.connect(self._browse_export_folder)
        btn_clear_export = QPushButton("Reset")
        btn_clear_export.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_clear_export.setToolTip("Reset to the default rendered_videos folder")
        btn_clear_export.clicked.connect(self._reset_export_folder)
        export_row.addWidget(self._edit_export_folder, 1)
        export_row.addWidget(btn_browse_export, 0)
        export_row.addWidget(btn_clear_export, 0)
        g.addLayout(export_row)
        self._export_folder_hint = self._hint("", inline=True, parent=general)
        self._export_folder_hint.setProperty("helper_when_outside", True)
        g.addWidget(self._export_folder_hint)
        self._refresh_export_folder_hint()
        yield

        portable_shell = bool(getattr(self._app, "_portable_shell", False))

        g.addWidget(self._section("Render panel"))
        tab_row = QHBoxLayout()
        tab_row.setSpacing(8)
        tab_lbl = QLabel("Default tab")
        tab_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_render_tab = QComboBox()
        for value, label in RENDER_TAB_LABELS:
            self._combo_render_tab.addItem(label, value)
        cur_tab = load_default_render_tab(settings)
        self._committed_render_tab = cur_tab
        tidx = self._combo_render_tab.findData(cur_tab)
        self._combo_render_tab.setCurrentIndex(max(0, tidx))
        tab_row.addWidget(tab_lbl)
        tab_row.addWidget(self._combo_render_tab, 1)
        g.addLayout(tab_row)

        layout_row = QHBoxLayout()
        layout_row.setSpacing(8)
        layout_lbl = QLabel("Desktop layout")
        layout_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_desktop_render = QComboBox()
        for value, label in DESKTOP_RENDER_LAYOUT_LABELS:
            self._combo_desktop_render.addItem(label, value)
        cur_layout = load_desktop_render_layout(settings)
        self._committed_desktop_render = cur_layout
        lidx = self._combo_desktop_render.findData(cur_layout)
        self._combo_desktop_render.setCurrentIndex(max(0, lidx))
        layout_row.addWidget(layout_lbl)
        layout_row.addWidget(self._combo_desktop_render, 1)
        g.addLayout(layout_row)
        if portable_shell:
            self._combo_desktop_render.setEnabled(False)
            g.addWidget(
                self._hint(
                    "Desktop only. Portable has one Render window, with the queue "
                    "and the render controls in it."
                )
            )
        else:
            g.addWidget(
                self._hint(
                    "Like a Portable is stock: purple Render Settings beside Start opens a "
                    "floating settings window (minimize / maximize; click again to close). "
                    "It's a Desktop keeps the classic docked Render panel."
                )
            )

        g.addWidget(self._section("Shell"))
        shell_row = QHBoxLayout()
        shell_row.setSpacing(8)
        shell_lbl = QLabel("UI shell")
        shell_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_shell = QComboBox()
        self._combo_shell.addItem("Desktop", UI_SHELL_DESKTOP)
        self._combo_shell.addItem("Portable (theatre)", UI_SHELL_PORTABLE)
        current_shell = load_ui_shell() or UI_SHELL_DESKTOP
        idx = self._combo_shell.findData(current_shell)
        self._combo_shell.setCurrentIndex(max(0, idx))
        shell_row.addWidget(shell_lbl)
        shell_row.addWidget(self._combo_shell, 1)
        g.addLayout(shell_row)
        self._chk_ask_shell = SteempegCheckBox("Ask which shell on startup")
        self._chk_ask_shell.setChecked(load_ask_ui_shell())
        if is_steamdeck_build():
            self._chk_ask_shell.setChecked(False)
            self._chk_ask_shell.setEnabled(False)
        g.addWidget(self._chk_ask_shell)
        if is_steamdeck_build():
            g.addWidget(
                self._hint(
                    "Steam Deck builds start in Portable. "
                    "Applies the next time Steempeg starts."
                )
            )
        else:
            g.addWidget(self._hint("Applies the next time Steempeg starts."))

        self._pane_controls = QFrame(general)
        self._pane_controls.setObjectName("paneWidthControls")
        pane_controls = QVBoxLayout(self._pane_controls)
        pane_controls.setContentsMargins(12, 10, 12, 12)
        pane_controls.setSpacing(8)
        g.addWidget(self._pane_controls)
        self._chk_hide_splitter_handles = SteempegCheckBox("Hide splitter handles")
        handles_hidden = load_hide_splitter_handles(settings)
        self._chk_hide_splitter_handles.setChecked(handles_hidden)
        pane_controls.addWidget(self._chk_hide_splitter_handles)
        if portable_shell:
            self._chk_hide_splitter_handles.setEnabled(False)
            pane_controls.addWidget(
                self._hint(
                    "Desktop only. Portable has no splitter handles to hide."
                )
            )
        else:
            pane_controls.addWidget(
                self._hint(
                    "Desktop hides splitter handles and the hover queue's drag tab by default. "
                    "Use the pencil or the percentage fields to resize the panels. "
                    "Turn this off to restore the legacy drag handles."
                )
            )
        # Filter time fields put the face on the field (bold 13px, padding
        # 4px 10px, min-height 24). Three of those beside their names do not
        # fit this card, so the name sits above the field. The whole group
        # hides while the handles stay.
        # A parentless QWidget is its own window. setVisible while the handles
        # are hidden would map that window (caption «Steempeg», then the row's
        # own 400×83) before Settings exists. Parent it first.
        self._pane_row_host = QWidget(general)
        self._pane_row_host.setStyleSheet("background: transparent;")
        pane_row = QHBoxLayout(self._pane_row_host)
        pane_row.setContentsMargins(0, 0, 0, 0)
        pane_row.setSpacing(12)
        self._pane_spins = {}
        self._pane_percent_lock = False
        self._pane_percent_baseline = None
        saved_percents = read_shell_pane_percents(settings) or DEFAULT_SHELL_PANE_PERCENTS
        label_qss = (
            "color: #888888; font-weight: bold; font-size: 13px; "
            f"font-family: {tok.FONT_APP}; background: transparent;"
        )
        for key, label, value in (
            ("clips", "Clips", saved_percents[0]),
            ("player", "Player", saved_percents[1]),
            ("queue", "Queue", saved_percents[2]),
        ):
            column = QWidget(self._pane_row_host)
            column.setStyleSheet("background: transparent;")
            col = QVBoxLayout(column)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(4)
            name = QLabel(label, column)
            name.setStyleSheet(label_qss)
            col.addWidget(name)
            spin = QSpinBox(column)
            spin.setRange(0, 100)
            spin.setSuffix(" %")
            spin.setValue(int(value))
            if sys.platform.startswith("linux"):
                # The spin box's editor paints almost against the left border on Linux.
                spin.lineEdit().setTextMargins(8, 0, 0, 0)
            # 112 is the narrowest width where "100 %" still fits this field.
            spin.setFixedWidth(120)
            spin.setCursor(Qt.CursorShape.PointingHandCursor)
            spin.valueChanged.connect(
                lambda _value, pane=key: self._on_pane_percent_edited(pane)
            )
            self._pane_spins[key] = spin
            col.addWidget(spin)
            pane_row.addWidget(column)
        from steempeg.ui.pane_layout_editor import pencil_icon

        self._pane_edit_button = QPushButton(self._pane_row_host)
        self._pane_edit_button.setIcon(pencil_icon())
        self._pane_edit_button.setFixedSize(38, 38)
        self._pane_edit_button.setAccessibleName("Edit panel widths")
        self._pane_edit_button.setToolTip("Adjust panel widths in the main window")
        self._pane_edit_button.clicked.connect(self._edit_pane_layout)
        pane_row.addWidget(self._pane_edit_button, 0, Qt.AlignmentFlag.AlignBottom)
        pane_row.addStretch(1)
        pane_controls.addWidget(self._pane_row_host)
        self._pane_row_host.setVisible(handles_hidden and not portable_shell)
        if portable_shell:
            for spin in self._pane_spins.values():
                spin.setEnabled(False)
        else:
            self._chk_hide_splitter_handles.toggled.connect(
                self._on_hide_splitter_handles_toggled
            )

        yield
        self._chk_keep_running_in_tray = SteempegCheckBox("Keep Steempeg running in the tray")
        self._chk_keep_running_in_tray.setChecked(load_keep_running_in_tray(settings))
        self._chk_autostart = SteempegCheckBox("Start Steempeg with Windows")
        self._chk_autostart.setChecked(read_autostart_enabled())
        self._chk_autostart.toggled.connect(self._on_autostart_toggled)
        if tray_is_supported():
            g.addWidget(self._chk_keep_running_in_tray)
            g.addWidget(
                self._hint(
                    "The red close button hides Steempeg to the tray, so new Steam "
                    "clips still pop up. Quit from the tray icon menu."
                )
            )
            if autostart_is_supported():
                g.addWidget(self._chk_autostart)
                g.addWidget(
                    self._hint(
                        "Starts hidden in the tray when you sign in to Windows. "
                        "Same as the installer's «Start Steempeg with Windows» box."
                    )
                )

        self._chk_deck_controls = SteempegCheckBox("Console mode (gamepad)")
        self._chk_deck_controls.setChecked(load_deck_controls(settings))
        if is_steamdeck_build():
            self._chk_deck_controls.setToolTip(
                "Gamepad for Portable. On by default for Steam Deck builds. "
                "Developer mode also enables it."
            )
        else:
            self._chk_deck_controls.setToolTip(
                "Gamepad for Portable. Off by default on Windows / Linux. "
                "Turn on to test with a pad or Dev Mode → Deck pad. "
                "Developer mode also enables it."
            )
        g.addWidget(self._chk_deck_controls)

        self._deck_style_host = QWidget(general)
        self._deck_style_host.setStyleSheet("background: transparent;")
        style_row = QHBoxLayout(self._deck_style_host)
        style_row.setContentsMargins(0, 0, 0, 0)
        style_row.setSpacing(8)
        style_lbl = QLabel("Console style")
        style_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_deck_style = QComboBox()
        self._combo_deck_style.addItem("Simple", DECK_STYLE_SIMPLE)
        self._combo_deck_style.addItem("Actions", DECK_STYLE_ACTIONS)
        style_now = load_deck_controls_style(settings)
        style_idx = self._combo_deck_style.findData(style_now)
        self._combo_deck_style.setCurrentIndex(max(0, style_idx))
        self._combo_deck_style.setToolTip(
            "Simple moves a highlight with the D-pad. "
            "Actions is the shortcut map (A play, Y trim, and the rest)."
        )
        style_row.addWidget(style_lbl)
        style_row.addWidget(self._combo_deck_style, 1)
        g.addWidget(self._deck_style_host)
        self._deck_simple_hint = self._hint(
            "D-pad moves the highlight, like Tab: up and down from top to bottom, "
            "left and right along a row. A presses that control. B goes back."
        )
        self._deck_actions_hint = self._hint(
            "Player: A play · Y trim · L1/R1 ±15s · R2 fullscreen · "
            "in trim X/A = start/end. Sheets: View / Menu / D-pad."
        )
        g.addWidget(self._deck_simple_hint)
        g.addWidget(self._deck_actions_hint)
        self._chk_deck_controls.toggled.connect(self._sync_deck_style_rows)
        self._combo_deck_style.currentIndexChanged.connect(self._sync_deck_style_rows)
        self._sync_deck_style_rows()

        from steempeg.ui.player_hotkeys import (
            HOTKEY_ACTIONS,
            HotkeyCaptureButton,
            load_player_hotkeys,
        )

        g.addWidget(self._section("Keyboard shortcuts"))
        g.addWidget(
            self._hint(
                "Click a shortcut button and press a key to rebind. "
                "Backspace or Delete clears it; Esc cancels. "
                "Shortcuts are ignored while typing in text fields. "
                "In Multi-Trim, I / O / J target the active segment."
            )
        )
        saved_hotkeys = load_player_hotkeys(settings)
        self._hotkey_buttons: dict[str, HotkeyCaptureButton] = {}
        for action_id, label, _default_key, desc in HOTKEY_ACTIONS:
            hk_row = QHBoxLayout()
            hk_row.setSpacing(8)
            hk_lbl = QLabel(label, general)
            hk_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
            hk_lbl.setToolTip(desc)
            btn_hk = HotkeyCaptureButton(action_id, saved_hotkeys.get(action_id, ""), general)
            btn_hk.setAccessibleName(f"Hotkey: {label}")
            btn_hk.setToolTip(desc)
            btn_hk.binding_changed.connect(
                lambda val, aid=action_id: self._on_hotkey_binding_changed(aid, val)
            )
            self._hotkey_buttons[action_id] = btn_hk

            btn_clear = QPushButton("×", general)
            btn_clear.setObjectName("HotkeyClearButton")
            btn_clear.setFixedSize(30, 30)
            btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_clear.setAccessibleName(f"Clear hotkey: {label}")
            btn_clear.setToolTip(f"Unbind {label}")
            btn_clear.clicked.connect(lambda _checked=False, b=btn_hk: b.set_binding("", emit=True))

            hk_row.addWidget(hk_lbl, 1)
            hk_row.addWidget(btn_hk, 0)
            hk_row.addWidget(btn_clear, 0)
            g.addLayout(hk_row)

        self._hotkey_status_label = self._hint("", optional=False, inline=True, parent=general)
        g.addWidget(self._hotkey_status_label)
        self._hotkey_status_label.setVisible(False)

        hk_reset_row = QHBoxLayout()
        hk_reset_row.setSpacing(8)
        self._btn_reset_hotkeys = QPushButton("Reset shortcuts to defaults", general)
        self._btn_reset_hotkeys.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_reset_hotkeys.clicked.connect(self._reset_player_hotkeys)
        hk_reset_row.addWidget(self._btn_reset_hotkeys, 0)
        hk_reset_row.addStretch(1)
        g.addLayout(hk_reset_row)
        self._sync_hotkey_reset_button()

        restart_row = QHBoxLayout()
        restart_row.setSpacing(8)
        restart_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        btn_restart = QPushButton("Restart app")
        btn_restart.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_restart.clicked.connect(self._restart_app)
        restart_row.addWidget(btn_restart, 0, Qt.AlignmentFlag.AlignVCenter)
        g.addLayout(restart_row)
        g.addStretch(1)
        self._settings_pages.append(("General", general, g))

        yield

        # ----- Visual -----
        from steempeg.ui.widgets.setting_help import SettingHelpButton
        from steempeg.ui.widgets.visual_settings_guides import (
            ThemePreviewCombo,
            theme_preview_help,
        )

        visual, v = _tab_page(self)
        v.addWidget(self._section("Theme"))
        theme_row = QHBoxLayout()
        theme_row.setSpacing(8)
        theme_lbl = QLabel("Theme")
        theme_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_ui_theme = ThemePreviewCombo(
            on_hover_theme=lambda t: self._preview_settings_window_theme(
                t, skip_open_theme_combo=True
            ),
            on_popup_closed=lambda t: self._preview_settings_window_theme(
                t, skip_open_theme_combo=False
            ),
        )
        for value, label in UI_THEME_LABELS:
            self._combo_ui_theme.addItem(label, value)
        cur_theme = normalize_ui_theme(settings.get(KEY_UI_THEME, DEFAULT_UI_THEME))
        self._committed_ui_theme = cur_theme
        tidx = self._combo_ui_theme.findData(cur_theme)
        self._combo_ui_theme.setCurrentIndex(max(0, tidx))
        theme_row.addWidget(theme_lbl)
        theme_row.addWidget(self._combo_ui_theme, 1)
        v.addLayout(theme_row)
        theme_hint = self._hint(theme_preview_help(cur_theme))
        v.addWidget(theme_hint)
        if isinstance(theme_hint, SettingHelpButton):
            theme_hint.set_help_diagram(
                "ui_theme",
                lambda: normalize_ui_theme(self._combo_ui_theme.currentData()),
                text_of=lambda: theme_preview_help(
                    normalize_ui_theme(self._combo_ui_theme.currentData())
                ),
            )
            self._ui_theme_hint = theme_hint
        self._combo_ui_theme.currentIndexChanged.connect(self._on_ui_theme_selection_changed)

        # Linux-only: Windows stays classic Segoe with no UI font setting.
        self._combo_ui_font = None
        self._ui_font_status = None
        self._committed_ui_font = UI_FONT_DEFAULT
        if ui_font_preference_supported():
            font_row = QHBoxLayout()
            font_row.setSpacing(8)
            font_lbl = QLabel("UI font")
            font_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
            self._combo_ui_font = QComboBox()
            for value, label in UI_FONT_LABELS:
                self._combo_ui_font.addItem(label, value)
            cur_font = normalize_ui_font(settings.get(KEY_UI_FONT, UI_FONT_DEFAULT))
            self._committed_ui_font = cur_font
            fidx = self._combo_ui_font.findData(cur_font)
            self._combo_ui_font.setCurrentIndex(max(0, fidx))
            font_row.addWidget(font_lbl)
            font_row.addWidget(self._combo_ui_font, 1)
            v.addLayout(font_row)
            self._ui_font_status = self._hint("")
            v.addWidget(self._ui_font_status)
            self._refresh_ui_font_status()


        yield

        v.addWidget(self._section("Interface scale"))
        scale_row = QHBoxLayout()
        scale_label = QLabel("Scale")
        scale_label.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_interface_scale = QComboBox()
        self._combo_interface_scale.setAccessibleName("Interface scale")
        self._combo_interface_scale.setMaxVisibleItems(8)
        from steempeg.ui.library.library_styles import install_library_vertical_scrollbar

        scale_options = self._combo_interface_scale.view()
        install_library_vertical_scrollbar(scale_options)
        scale_options.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scale_label.setBuddy(self._combo_interface_scale)
        for value, label in INTERFACE_SCALE_LABELS:
            self._combo_interface_scale.addItem(label, value)
        scale_row.addWidget(scale_label)
        scale_row.addWidget(self._combo_interface_scale, 1)
        v.addLayout(scale_row)

        self._chk_live_interface_scale = SteempegCheckBox("Qt Live")
        self._chk_live_interface_scale.setChecked(load_live_interface_scale(settings))
        v.addWidget(self._chk_live_interface_scale)
        v.addWidget(
            self._hint(
                "Scale the whole interface live with Ctrl + and Ctrl −. "
                "Changes in Scale above also apply live on Apply."
            )
        )
        self._applying_interface_scale_from_settings = False
        self._sync_interface_scale_controls(settings)
        scale_controller = getattr(QApplication.instance(), "native_interface_scale", None)
        if scale_controller is not None:
            scale_controller.changed.connect(self._on_live_interface_scale_changed)

        v.addWidget(self._section("Side panels"))
        sides_row = QHBoxLayout()
        sides_row.setSpacing(8)
        sides_lbl = QLabel("Sides")
        sides_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_shell_sides = QComboBox()
        for value, label in SHELL_SIDE_LAYOUT_LABELS:
            self._combo_shell_sides.addItem(label, value)
        cur_sides = load_shell_side_layout(settings)
        self._committed_shell_sides = cur_sides
        sides_idx = self._combo_shell_sides.findData(cur_sides)
        self._combo_shell_sides.setCurrentIndex(max(0, sides_idx))
        sides_row.addWidget(sides_lbl)
        sides_row.addWidget(self._combo_shell_sides, 1)
        v.addLayout(sides_row)
        if portable_shell:
            self._combo_shell_sides.setEnabled(False)
            v.addWidget(self._hint("Desktop only. Portable has no side docks."))

        self._chk_queue_hover = SteempegCheckBox("Hover Render Queue")
        cur_hover = load_queue_hover(settings)
        self._committed_queue_hover = cur_hover
        self._chk_queue_hover.setChecked(cur_hover)
        v.addWidget(self._chk_queue_hover)
        if portable_shell:
            self._chk_queue_hover.setEnabled(False)
            v.addWidget(
                self._hint(
                    "Desktop only. Hover the window edge to slide Render Queue out. "
                    "Off keeps the docked splitter pane."
                )
            )
        else:
            hover_hint = self._hint(
                "Hover the window edge on the Render Queue side to slide a "
                "rounded copy out. Drag the inner edge to resize. "
                "Off keeps the docked splitter pane."
            )
            v.addWidget(hover_hint)
            if isinstance(hover_hint, SettingHelpButton):
                hover_hint.set_help_diagram(
                    "queue_hover",
                    lambda: (
                        f"{'on' if self._chk_queue_hover.isChecked() else 'off'}"
                        f"|{normalize_shell_side_layout(self._combo_shell_sides.currentData())}"
                    ),
                )
                self._queue_hover_hint = hover_hint
            self._chk_queue_hover.toggled.connect(self._preview_queue_hover)
        self._sync_queue_hover_lock_for_splitters()
        self._load_pane_spins(settings)
        self._refit_pane_percent_spins(seed_hover_queue=True, remember_baseline=True)

        self._chk_shell_tools_title = SteempegCheckBox(
            "About / Updates / Settings / Dev in title bar"
        )
        cur_shell_tools = load_desktop_shell_tools_in_title_bar(settings)
        self._committed_shell_tools_title = cur_shell_tools
        self._chk_shell_tools_title.setChecked(cur_shell_tools)
        v.addWidget(self._chk_shell_tools_title)
        if portable_shell:
            self._chk_shell_tools_title.setEnabled(False)
            v.addWidget(
                self._hint(
                    "Desktop only. Portable already keeps these tools in the title bar."
                )
            )
        else:
            shell_tools_hint = self._hint(
                "Off: those tools stay in the library footer. "
                "Folder and Refresh always stay in the footer."
            )
            v.addWidget(shell_tools_hint)
            if isinstance(shell_tools_hint, SettingHelpButton):
                shell_tools_hint.set_help_diagram(
                    "shell_tools_title",
                    lambda: "on" if self._chk_shell_tools_title.isChecked() else "off",
                )
                self._shell_tools_hint = shell_tools_hint
            self._chk_shell_tools_title.toggled.connect(self._preview_shell_tools_title)

        self._shell_sides_preview_timer = QTimer(self)
        self._shell_sides_preview_timer.setSingleShot(True)
        self._shell_sides_preview_timer.setInterval(200)
        self._shell_sides_preview_timer.timeout.connect(self._apply_shell_sides_preview)
        if not portable_shell:
            self._combo_shell_sides.currentIndexChanged.connect(
                self._preview_shell_sides
            )

        v.addWidget(self._section("Game icons"))
        shape_row = QHBoxLayout()
        shape_row.setSpacing(8)
        shape_lbl = QLabel("Corner shape")
        shape_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.icon_shape_guide import (
            IconShapeCombo,
            icon_shape_help,
        )

        self._combo_icon_shape = IconShapeCombo()
        for value, label in ICON_SHAPE_LABELS:
            self._combo_icon_shape.addItem(label, value)
        cur_shape = normalize_icon_shape(
            settings.get(KEY_GAME_ICON_SHAPE, ICON_SHAPE_DEFAULT)
        )
        self._committed_icon_shape = cur_shape
        sidx = self._combo_icon_shape.findData(cur_shape)
        self._combo_icon_shape.setCurrentIndex(max(0, sidx))
        shape_row.addWidget(shape_lbl)
        shape_row.addWidget(self._combo_icon_shape, 1)
        v.addLayout(shape_row)
        shape_hint = self._hint(icon_shape_help(cur_shape))
        v.addWidget(shape_hint)
        if isinstance(shape_hint, SettingHelpButton):
            shape_hint.set_help_diagram(
                "icon_shape",
                lambda: normalize_icon_shape(self._combo_icon_shape.currentData()),
                text_of=lambda: icon_shape_help(
                    normalize_icon_shape(self._combo_icon_shape.currentData())
                ),
            )
            self._icon_shape_hint = shape_hint
        self._icon_shape_preview_timer = QTimer(self)
        self._icon_shape_preview_timer.setSingleShot(True)
        self._icon_shape_preview_timer.setInterval(200)
        self._icon_shape_preview_timer.timeout.connect(self._apply_icon_shape_preview)
        self._combo_icon_shape.currentIndexChanged.connect(self._preview_icon_shape)

        v.addWidget(self._section("Library images"))
        quality_row = QHBoxLayout()
        quality_row.setSpacing(8)
        quality_label = QLabel("Image quality")
        quality_label.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_library_image_quality = QComboBox()
        for value, label in LIBRARY_IMAGE_QUALITY_LABELS:
            self._combo_library_image_quality.addItem(label, value)
        quality = normalize_library_image_quality(settings.get(KEY_LIBRARY_IMAGE_QUALITY))
        self._combo_library_image_quality.setCurrentIndex(
            self._combo_library_image_quality.findData(quality)
        )
        quality_label.setBuddy(self._combo_library_image_quality)
        quality_row.addWidget(quality_label)
        quality_row.addWidget(self._combo_library_image_quality, 1)
        v.addLayout(quality_row)
        v.addWidget(self._hint(
            "Applies after restart to game icons, banners, and generated video previews. "
            "Existing previews in clip folders are used as-is."
        ))
        self._btn_manage_game_assets = QPushButton("Manage Game Icons & Banners…")
        self._btn_manage_game_assets.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_manage_game_assets.clicked.connect(self._open_game_assets_manager)
        v.addWidget(self._btn_manage_game_assets)

        v.addWidget(self._section("Library cards"))
        card_row = QHBoxLayout()
        card_row.setSpacing(8)
        card_lbl = QLabel("ClipCard style")
        card_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.clip_card_style_guide import (
            ClipCardStyleCombo,
            clip_card_style_help,
        )

        self._combo_clip_card_style = ClipCardStyleCombo()
        for value, label in CARD_STYLE_LABELS:
            self._combo_clip_card_style.addItem(label, value)
        migrate_clip_card_style_in_settings(settings)
        cur_card = normalize_clip_card_style(
            settings.get(KEY_CLIP_CARD_STYLE, get_clip_card_style())
        )
        self._committed_clip_card_style = cur_card
        csidx = self._combo_clip_card_style.findData(cur_card)
        self._combo_clip_card_style.setCurrentIndex(max(0, csidx))
        card_row.addWidget(card_lbl)
        card_row.addWidget(self._combo_clip_card_style, 1)
        v.addLayout(card_row)
        card_hint = self._hint(clip_card_style_help(cur_card))
        v.addWidget(card_hint)

        if isinstance(card_hint, SettingHelpButton):
            card_hint.set_help_diagram(
                "clip_card_style",
                lambda: normalize_clip_card_style(
                    self._combo_clip_card_style.currentData()
                ),
            )
            self._clip_card_style_hint = card_hint
        self._clip_card_style_preview_timer = QTimer(self)
        self._clip_card_style_preview_timer.setSingleShot(True)
        self._clip_card_style_preview_timer.setInterval(200)
        self._clip_card_style_preview_timer.timeout.connect(self._apply_clip_card_style_preview)
        self._combo_clip_card_style.currentIndexChanged.connect(self._preview_clip_card_style)

        hover_prev_row = QHBoxLayout()
        hover_prev_row.setSpacing(8)
        hover_prev_lbl = QLabel("Hover video preview")
        hover_prev_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_clip_card_hover_preview = QComboBox()
        for sec, label in CLIP_CARD_HOVER_PREVIEW_DELAY_LABELS:
            self._combo_clip_card_hover_preview.addItem(label, sec)
        apply_dark_combo_popup(self._combo_clip_card_hover_preview)
        if KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC in settings:
            cur_delay = normalize_clip_card_hover_preview_delay_sec(
                settings.get(KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC)
            )
        elif KEY_CLIP_CARD_HOVER_PREVIEW in settings:
            enabled = normalize_clip_card_hover_preview(settings.get(KEY_CLIP_CARD_HOVER_PREVIEW))
            cur_delay = 1 if enabled else 0
        else:
            cur_delay = get_clip_card_hover_preview_delay_sec()
        self._committed_clip_card_hover_preview_delay_sec = cur_delay
        hd_idx = self._combo_clip_card_hover_preview.findData(cur_delay)
        self._combo_clip_card_hover_preview.setCurrentIndex(max(0, hd_idx))
        hover_prev_row.addWidget(hover_prev_lbl)
        hover_prev_row.addWidget(self._combo_clip_card_hover_preview, 1)
        v.addLayout(hover_prev_row)
        v.addWidget(self._hint(
            "Play a muted video preview inside a card after hovering for the chosen delay "
            "(1s default). Choose Off to disable."
        ))

        yield

        v.addWidget(self._section("Player header"))
        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        header_lbl = QLabel("Layout")
        header_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.header_layout_guide import (
            HeaderLayoutCombo,
            header_layout_help,
        )

        self._combo_header_layout = HeaderLayoutCombo()
        for value, label in HEADER_LAYOUT_LABELS:
            self._combo_header_layout.addItem(label, value)
        cur_header = normalize_header_layout(
            settings.get(KEY_PLAYER_HEADER_LAYOUT, HEADER_LAYOUT_DEFAULT)
        )
        self._committed_header_layout = cur_header
        hidx = self._combo_header_layout.findData(cur_header)
        self._combo_header_layout.setCurrentIndex(max(0, hidx))
        header_row.addWidget(header_lbl)
        header_row.addWidget(self._combo_header_layout, 1)
        v.addLayout(header_row)
        header_hint = self._hint(header_layout_help(cur_header))
        v.addWidget(header_hint)
        if isinstance(header_hint, SettingHelpButton):
            header_hint.set_help_diagram(
                "header_layout",
                lambda: normalize_header_layout(self._combo_header_layout.currentData()),
                text_of=lambda: header_layout_help(
                    normalize_header_layout(self._combo_header_layout.currentData())
                ),
            )
            self._header_layout_hint = header_hint
        self._header_layout_preview_timer = QTimer(self)
        self._header_layout_preview_timer.setSingleShot(True)
        self._header_layout_preview_timer.setInterval(200)
        self._header_layout_preview_timer.timeout.connect(self._apply_header_layout_preview)
        self._combo_header_layout.currentIndexChanged.connect(self._preview_header_layout)

        header_size_row = QHBoxLayout()
        header_size_row.setSpacing(8)
        header_size_lbl = QLabel("Size")
        header_size_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.header_layout_guide import HeaderSizeCombo

        self._combo_header_size = HeaderSizeCombo(
            layout_of=lambda: normalize_header_layout(
                self._combo_header_layout.currentData()
            ),
        )
        for value, label in PLAYER_HEADER_SIZE_LABELS:
            self._combo_header_size.addItem(label, value)
        migrate_player_header_size_in_settings(settings)
        cur_header_size = normalize_player_header_size(
            settings.get(KEY_PLAYER_HEADER_SIZE, get_player_header_size())
        )
        self._committed_header_size = cur_header_size
        hsidx = self._combo_header_size.findData(cur_header_size)
        self._combo_header_size.setCurrentIndex(max(0, hsidx))
        header_size_row.addWidget(header_size_lbl)
        header_size_row.addWidget(self._combo_header_size, 1)
        v.addLayout(header_size_row)
        size_hint = self._hint("")
        v.addWidget(size_hint)
        if isinstance(size_hint, SettingHelpButton):
            size_hint.set_help_diagram(
                "header_size",
                lambda: (
                    f"{normalize_player_header_size(self._combo_header_size.currentData())}"
                    f"|{normalize_header_layout(self._combo_header_layout.currentData())}"
                ),
                text_of=lambda: "",
            )
            self._header_size_hint = size_hint
        self._header_size_preview_timer = QTimer(self)
        self._header_size_preview_timer.setSingleShot(True)
        self._header_size_preview_timer.setInterval(200)
        self._header_size_preview_timer.timeout.connect(self._apply_header_size_preview)
        self._combo_header_size.currentIndexChanged.connect(self._preview_header_size)

        v.addWidget(self._section("Player layout"))
        player_layout_row = QHBoxLayout()
        player_layout_row.setSpacing(8)
        player_layout_lbl = QLabel("Layout")
        player_layout_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.player_layout_guide import (
            PlayerLayoutCombo,
            player_layout_help,
        )

        self._combo_player_layout = PlayerLayoutCombo(
            outline_of=lambda: normalize_player_outline(
                self._combo_player_outline.currentData()
            ),
        )
        for value, label in PLAYER_LAYOUT_LABELS:
            self._combo_player_layout.addItem(label, value)
        cur_player_layout = normalize_player_layout(
            settings.get(KEY_PLAYER_LAYOUT, PLAYER_LAYOUT_DEFAULT)
        )
        self._committed_player_layout = cur_player_layout
        plidx = self._combo_player_layout.findData(cur_player_layout)
        self._combo_player_layout.setCurrentIndex(max(0, plidx))
        player_layout_row.addWidget(player_layout_lbl)
        player_layout_row.addWidget(self._combo_player_layout, 1)
        v.addLayout(player_layout_row)
        layout_hint = self._hint(player_layout_help(cur_player_layout))
        v.addWidget(layout_hint)
        if isinstance(layout_hint, SettingHelpButton):
            layout_hint.set_help_diagram(
                "player_layout",
                lambda: (
                    f"{normalize_player_layout(self._combo_player_layout.currentData())}"
                    f"|{normalize_player_outline(self._combo_player_outline.currentData())}"
                ),
                text_of=lambda: player_layout_help(
                    normalize_player_layout(self._combo_player_layout.currentData())
                ),
            )
            self._player_layout_hint = layout_hint
        self._player_layout_preview_timer = QTimer(self)
        self._player_layout_preview_timer.setSingleShot(True)
        self._player_layout_preview_timer.setInterval(200)
        self._player_layout_preview_timer.timeout.connect(self._apply_player_layout_preview)
        self._combo_player_layout.currentIndexChanged.connect(self._preview_player_layout)

        outline_row = QHBoxLayout()
        outline_row.setSpacing(8)
        outline_lbl = QLabel("Outline")
        outline_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.player_layout_guide import (
            PlayerOutlineCombo,
            player_outline_help,
        )

        self._combo_player_outline = PlayerOutlineCombo(
            layout_of=lambda: normalize_player_layout(
                self._combo_player_layout.currentData()
            ),
        )
        for value, label in PLAYER_OUTLINE_LABELS:
            self._combo_player_outline.addItem(label, value)
        cur_player_outline = normalize_player_outline(
            settings.get(KEY_PLAYER_OUTLINE, PLAYER_OUTLINE_DEFAULT)
        )
        self._committed_player_outline = cur_player_outline
        oidx = self._combo_player_outline.findData(cur_player_outline)
        self._combo_player_outline.setCurrentIndex(max(0, oidx))
        outline_row.addWidget(outline_lbl)
        outline_row.addWidget(self._combo_player_outline, 1)
        v.addLayout(outline_row)
        outline_hint = self._hint(player_outline_help(cur_player_outline))
        v.addWidget(outline_hint)
        if isinstance(outline_hint, SettingHelpButton):
            outline_hint.set_help_diagram(
                "player_outline",
                lambda: (
                    f"{normalize_player_outline(self._combo_player_outline.currentData())}"
                    f"|{normalize_player_layout(self._combo_player_layout.currentData())}"
                ),
                text_of=lambda: player_outline_help(
                    normalize_player_outline(self._combo_player_outline.currentData())
                ),
            )
            self._player_outline_hint = outline_hint
        self._player_outline_preview_timer = QTimer(self)
        self._player_outline_preview_timer.setSingleShot(True)
        self._player_outline_preview_timer.setInterval(200)
        self._player_outline_preview_timer.timeout.connect(
            self._apply_player_outline_preview
        )
        self._combo_player_outline.currentIndexChanged.connect(
            self._preview_player_outline
        )

        yield

        v.addWidget(self._section("Player timeline"))
        strip_row = QHBoxLayout()
        strip_row.setSpacing(8)
        strip_lbl = QLabel("Strip size")
        strip_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.timeline_strip_guide import STRIP_SIZE_HELP, TimelineStripCombo

        self._combo_timeline_strip = TimelineStripCombo()
        for value, label in TIMELINE_STRIP_LABELS:
            self._combo_timeline_strip.addItem(label, value)
        migrate_timeline_strip_size_in_settings(settings)
        cur_strip = normalize_timeline_strip_size(
            settings.get(KEY_TIMELINE_STRIP_SIZE, get_timeline_strip_size())
        )
        self._committed_timeline_strip = cur_strip
        tsidx = self._combo_timeline_strip.findData(cur_strip)
        self._combo_timeline_strip.setCurrentIndex(max(0, tsidx))
        strip_row.addWidget(strip_lbl)
        strip_row.addWidget(self._combo_timeline_strip, 1)
        v.addLayout(strip_row)
        strip_hint = self._hint(STRIP_SIZE_HELP)
        v.addWidget(strip_hint)
        if isinstance(strip_hint, SettingHelpButton):
            strip_hint.set_help_diagram(
                "timeline_strip",
                lambda: normalize_timeline_strip_size(self._combo_timeline_strip.currentData()),
            )
            self._timeline_strip_hint = strip_hint
        self._timeline_strip_preview_timer = QTimer(self)
        self._timeline_strip_preview_timer.setSingleShot(True)
        self._timeline_strip_preview_timer.setInterval(200)
        self._timeline_strip_preview_timer.timeout.connect(self._apply_timeline_strip_preview)
        self._combo_timeline_strip.currentIndexChanged.connect(self._preview_timeline_strip)

        v.addWidget(self._section("Player controls"))
        vol_row = QHBoxLayout()
        vol_row.setSpacing(8)
        vol_lbl = QLabel("Volume ceiling")
        vol_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.player_ceiling_guide import PlayerCeilingCombo

        self._combo_volume_ceiling = PlayerCeilingCombo("volume")
        for value, label in VOLUME_CEILING_LABELS:
            self._combo_volume_ceiling.addItem(label, value)
        cur_vol = normalize_volume_boost_ceiling(
            settings.get(KEY_VOLUME_BOOST_CEILING, get_volume_boost_ceiling())
        )
        self._committed_volume_ceiling = cur_vol
        vidx = self._combo_volume_ceiling.findData(cur_vol)
        self._combo_volume_ceiling.setCurrentIndex(max(0, vidx))
        vol_row.addWidget(vol_lbl)
        vol_row.addWidget(self._combo_volume_ceiling, 1)
        v.addLayout(vol_row)
        volume_hint = self._hint(
            "Raises the volume slider past the normal cap. It starts at 100%."
        )
        v.addWidget(volume_hint)
        if isinstance(volume_hint, SettingHelpButton):
            volume_hint.set_help_diagram(
                "player_ceiling",
                lambda: f"volume|{self._combo_volume_ceiling.currentData()}",
            )
            self._volume_ceiling_hint = volume_hint

        spd_row = QHBoxLayout()
        spd_row.setSpacing(8)
        spd_lbl = QLabel("Speed ceiling")
        spd_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_speed_ceiling = PlayerCeilingCombo("speed")
        for value, label in SPEED_CEILING_LABELS:
            self._combo_speed_ceiling.addItem(label, value)
        cur_spd = normalize_speed_boost_ceiling(
            settings.get(KEY_SPEED_BOOST_CEILING, get_speed_boost_ceiling())
        )
        self._committed_speed_ceiling = cur_spd
        sidx = self._combo_speed_ceiling.findData(cur_spd)
        self._combo_speed_ceiling.setCurrentIndex(max(0, sidx))
        spd_row.addWidget(spd_lbl)
        spd_row.addWidget(self._combo_speed_ceiling, 1)
        v.addLayout(spd_row)
        speed_hint = self._hint(
            "Raises the speed slider past the normal cap. It starts at 5.0x."
        )
        v.addWidget(speed_hint)
        if isinstance(speed_hint, SettingHelpButton):
            speed_hint.set_help_diagram(
                "player_ceiling",
                lambda: f"speed|{self._combo_speed_ceiling.currentData()}",
            )
            self._speed_ceiling_hint = speed_hint
        self._player_boost_preview_timer = QTimer(self)
        self._player_boost_preview_timer.setSingleShot(True)
        self._player_boost_preview_timer.setInterval(200)
        self._player_boost_preview_timer.timeout.connect(self._apply_player_boost_preview)
        self._combo_volume_ceiling.currentIndexChanged.connect(self._preview_player_boost)
        self._combo_speed_ceiling.currentIndexChanged.connect(self._preview_player_boost)

        v.addWidget(self._section("Date & time"))
        date_row = QHBoxLayout()
        date_row.setSpacing(8)
        date_lbl = QLabel("Date format")
        date_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_date_format = QComboBox()
        for value, label in DATE_FORMAT_LABELS:
            self._combo_date_format.addItem(label, value)
        cur_date = load_date_format(settings)
        didx = self._combo_date_format.findData(cur_date)
        self._combo_date_format.setCurrentIndex(max(0, didx))
        date_row.addWidget(date_lbl)
        date_row.addWidget(self._combo_date_format, 1)
        v.addLayout(date_row)

        clock_row = QHBoxLayout()
        clock_row.setSpacing(8)
        clock_lbl = QLabel("Clock")
        clock_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_clock_format = QComboBox()
        for value, label in CLOCK_FORMAT_LABELS:
            self._combo_clock_format.addItem(label, value)
        cur_clock = load_clock_format(settings)
        cidx = self._combo_clock_format.findData(cur_clock)
        self._combo_clock_format.setCurrentIndex(max(0, cidx))
        clock_row.addWidget(clock_lbl)
        clock_row.addWidget(self._combo_clock_format, 1)
        v.addLayout(clock_row)

        tz_row = QHBoxLayout()
        tz_row.setSpacing(8)
        tz_lbl = QLabel("Timezone")
        tz_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_timezone = QComboBox()
        for value, label in DISPLAY_TIMEZONE_LABELS:
            self._combo_timezone.addItem(label, value)
        cur_tz = load_display_timezone(settings)
        tidx = self._combo_timezone.findData(cur_tz)
        if tidx < 0 and cur_tz != TZ_SYSTEM:
            self._combo_timezone.addItem(cur_tz, cur_tz)
            tidx = self._combo_timezone.findData(cur_tz)
        self._combo_timezone.setCurrentIndex(max(0, tidx))
        tz_row.addWidget(tz_lbl)
        tz_row.addWidget(self._combo_timezone, 1)
        v.addLayout(tz_row)

        v.addWidget(self._section("Markers"))
        self._chk_markers_on_strip = SteempegCheckBox("Markers on the strip")
        cur_on_strip = load_markers_on_strip(settings)
        self._committed_markers_on_strip = cur_on_strip
        self._chk_markers_on_strip.setChecked(cur_on_strip)
        self._chk_markers_on_strip.toggled.connect(self._preview_markers_on_strip)
        v.addWidget(self._chk_markers_on_strip)
        markers_hint = self._hint(
            "Draws kill and round icons on the purple seekbar instead of "
            "the row above. Hover shows a tooltip. Ctrl+click jumps to a marker."
        )
        v.addWidget(markers_hint)
        if isinstance(markers_hint, SettingHelpButton):
            markers_hint.set_help_diagram(
                "markers_on_strip",
                lambda: "on" if self._chk_markers_on_strip.isChecked() else "off",
            )
            self._markers_on_strip_hint = markers_hint
        jump_row = QHBoxLayout()
        jump_row.setSpacing(8)
        jump_lbl = QLabel("Click marker jump")
        jump_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_marker_jump = QComboBox()
        self._combo_marker_jump.setToolTip(
            "Where the playhead lands when you click a timeline marker."
        )
        for value, label in MARKER_JUMP_LABELS:
            self._combo_marker_jump.addItem(label, value)
        cur_jump = load_marker_jump_offset_ms(settings)
        jidx = self._combo_marker_jump.findData(cur_jump)
        self._combo_marker_jump.setCurrentIndex(max(0, jidx))
        jump_row.addWidget(jump_lbl)
        jump_row.addWidget(self._combo_marker_jump, 1)
        v.addLayout(jump_row)

        trim_row = QHBoxLayout()
        trim_row.setSpacing(8)
        trim_lbl = QLabel("New trim lead-in")
        trim_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_marker_trim = QComboBox()
        self._combo_marker_trim.setToolTip(
            "Applies to right-click New trim and marker trim actions."
        )
        for value, label in MARKER_TRIM_LABELS:
            self._combo_marker_trim.addItem(label, value)
        cur_trim = load_marker_trim_offset_ms(settings)
        tridx = self._combo_marker_trim.findData(cur_trim)
        self._combo_marker_trim.setCurrentIndex(max(0, tridx))
        trim_row.addWidget(trim_lbl)
        trim_row.addWidget(self._combo_marker_trim, 1)
        v.addLayout(trim_row)

        btn_trim_row = QHBoxLayout()
        btn_trim_row.setSpacing(8)
        btn_trim_lbl = QLabel("Trim button lead-in")
        btn_trim_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_trim_button = QComboBox()
        self._combo_trim_button.setToolTip(
            "Where a new Trim starts when you click the Trim button in the player bar."
        )
        for value, label in TRIM_BUTTON_LABELS:
            self._combo_trim_button.addItem(label, value)
        cur_btn_trim = load_trim_button_offset_ms(settings)
        btidx = self._combo_trim_button.findData(cur_btn_trim)
        self._combo_trim_button.setCurrentIndex(max(0, btidx))
        btn_trim_row.addWidget(btn_trim_lbl)
        btn_trim_row.addWidget(self._combo_trim_button, 1)
        v.addLayout(btn_trim_row)

        v.addStretch(1)
        self._settings_pages.append(("Visual", visual, v))

        yield

        # ----- Notifications -----
        notify, n = _tab_page(self)
        n.addWidget(self._section("Notifications"))
        self._chk_show_notice_bell = SteempegCheckBox("Show announcements bell in title bar")
        self._chk_show_notice_bell.setChecked(not load_hide_release_notice_bell(settings))
        n.addWidget(self._chk_show_notice_bell)
        self._chk_notify = SteempegCheckBox("Notify when render finishes or fails")
        self._chk_notify.setChecked(
            bool(settings.get(KEY_NOTIFY_ON_RENDER_COMPLETE, True))
        )
        n.addWidget(self._chk_notify)
        n.addWidget(
            self._hint(
                "When Steempeg is minimized: OS notification center toast + "
                "system alert sound (Windows / Linux / SteamOS). Off = silent."
            )
        )
        self._chk_notify_new_clip = SteempegCheckBox("Notify when a new clip appears")
        self._chk_notify_new_clip.setChecked(
            bool(settings.get(KEY_NOTIFY_ON_NEW_CLIP, True))
        )
        n.addWidget(self._chk_notify_new_clip)
        n.addWidget(
            self._hint(
                "When Steempeg is minimized or in the tray: an OS notification. "
                "Clicking it opens the clip. While the window is open, the "
                "New clip card is enough."
            )
        )
        from steempeg.ui.settings_prefs import NEW_CLIP_POPUP_CORNERS, load_new_clip_popup_corner
        from steempeg.ui.settings_prefs import normalize_new_clip_popup_corner
        from steempeg.ui.widgets.new_clip_corner_guide import (
            NewClipCornerCombo,
            new_clip_corner_help,
        )

        corner_row = QHBoxLayout()
        corner_row.setSpacing(8)
        corner_label = QLabel("New clip card corner")
        corner_label.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_new_clip_corner = NewClipCornerCombo()
        corner_label.setBuddy(self._combo_new_clip_corner)
        for value, label in NEW_CLIP_POPUP_CORNERS:
            self._combo_new_clip_corner.addItem(label, value)
        cur_corner = load_new_clip_popup_corner(settings)
        self._combo_new_clip_corner.setCurrentIndex(
            self._combo_new_clip_corner.findData(cur_corner)
        )
        corner_row.addWidget(corner_label)
        corner_row.addWidget(self._combo_new_clip_corner, 1)
        n.addLayout(corner_row)
        corner_hint = self._hint(new_clip_corner_help(cur_corner))
        n.addWidget(corner_hint)
        if isinstance(corner_hint, SettingHelpButton):
            corner_hint.set_help_diagram(
                "new_clip_corner",
                lambda: normalize_new_clip_popup_corner(
                    self._combo_new_clip_corner.currentData()
                ),
                text_of=lambda: new_clip_corner_help(
                    normalize_new_clip_popup_corner(self._combo_new_clip_corner.currentData())
                ),
            )
            self._new_clip_corner_hint = corner_hint
            self._combo_new_clip_corner.currentIndexChanged.connect(corner_hint.refresh_diagram)
        n.addStretch(1)
        self._settings_pages.append(("Notifications", notify, n))

        yield

        # ----- Performance -----
        perf, p = _tab_page(self)
        p.addWidget(self._section("Performance"))
        prio_row = QHBoxLayout()
        prio_row.setSpacing(8)
        prio_lbl = QLabel("Priority while rendering")
        prio_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_priority = QComboBox()
        self._combo_priority.setToolTip(
            "CPU priority of FFmpeg while rendering; the Steempeg interface keeps its priority. "
            "Higher priority can affect other busy applications. If the system denies "
            "the request, rendering continues and the reason is written to the log."
        )
        for value, label in _PRIORITY_LABELS:
            self._combo_priority.addItem(label, value)
        cur_prio = str(settings.get(KEY_RENDER_PROCESS_PRIORITY, PRIORITY_NORMAL))
        pidx = self._combo_priority.findData(cur_prio)
        self._combo_priority.setCurrentIndex(max(0, pidx))
        prio_row.addWidget(prio_lbl)
        prio_row.addWidget(self._combo_priority, 1)
        p.addLayout(prio_row)

        self._chk_pause_preview = SteempegCheckBox("Pause preview while rendering")
        self._chk_pause_preview.setChecked(
            bool(settings.get(KEY_PAUSE_PREVIEW_DURING_RENDER, False))
        )
        p.addWidget(self._chk_pause_preview)
        from steempeg.ui.settings_prefs import load_friendly_repeat_render_titles

        self._chk_friendly_repeat_titles = SteempegCheckBox(
            "Show the clip date on a repeat render"
        )
        self._chk_friendly_repeat_titles.setChecked(
            load_friendly_repeat_render_titles(settings)
        )
        p.addWidget(self._chk_friendly_repeat_titles)
        p.addWidget(
            self._hint(
                "Off, a second render of the same clip keeps the file name in the player. "
                "On, the player shows the game and the clip's date. "
                "The info button still shows the real file name. "
                "The file on disk stays the same."
            )
        )

        p.addWidget(self._section("Library startup"))
        scan_row = QHBoxLayout()
        scan_row.setSpacing(8)
        scan_lbl = QLabel("On launch")
        scan_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        from steempeg.ui.widgets.startup_mode_guide import MODE_SUMMARIES, STARTUP_HELP, StartupModeCombo
        from steempeg.ui.startup_metrics import StartupTimeLabel

        self._combo_startup_scan = StartupModeCombo()
        for value, label in STARTUP_SCAN_LABELS:
            self._combo_startup_scan.addItem(label, value)
        cur_scan = load_startup_library_scan(settings)
        scidx = self._combo_startup_scan.findData(cur_scan)
        self._combo_startup_scan.setCurrentIndex(max(0, scidx))
        scan_row.addWidget(scan_lbl)
        scan_row.addWidget(self._combo_startup_scan, 1)
        p.addLayout(scan_row)
        startup_hint = self._hint(STARTUP_HELP)
        self._startup_mode_hint = startup_hint
        p.addWidget(startup_hint)
        startup_hint.set_help_diagram("startup_mode", lambda: self._combo_startup_scan.currentData())
        summary = QLabel()
        summary.setStyleSheet(_HINT)
        summary.setWordWrap(True)
        p.addWidget(summary)
        def refresh_startup_mode():
            mode = self._combo_startup_scan.currentData()
            summary.setText(MODE_SUMMARIES.get(mode, ""))
            startup_hint.refresh_diagram()

        self._combo_startup_scan.currentIndexChanged.connect(refresh_startup_mode)
        refresh_startup_mode()
        self._startup_time_label = StartupTimeLabel(app)
        self._startup_time_label.setStyleSheet(_HINT)
        p.addWidget(self._startup_time_label)

        p.addWidget(self._section("Media cache"))
        cache_row = QHBoxLayout()
        cache_row.setSpacing(8)
        cache_lbl = QLabel("Size limit")
        cache_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_cache_limit = QComboBox()
        for value, label in MEDIA_CACHE_LIMIT_LABELS:
            self._combo_cache_limit.addItem(label, value)
        cur_cache = load_media_cache_limit_gb(settings)
        caidx = self._combo_cache_limit.findData(cur_cache)
        self._combo_cache_limit.setCurrentIndex(max(0, caidx))
        cache_row.addWidget(cache_lbl)
        cache_row.addWidget(self._combo_cache_limit, 1)
        p.addLayout(cache_row)
        p.addWidget(
            self._hint(
                "Caps clip posters, rendered posters, and remux leftovers. "
                "Oldest files prune first. Deleting a clip also purges its cache."
            )
        )

        p.addStretch(1)
        self._settings_pages.append(("Performance", perf, p))

        yield

        # ----- Support -----
        support, s = _tab_page(self)
        s.addWidget(self._section("Donations"))
        self._chk_show_kofi = SteempegCheckBox("Show Ko-fi in Steempeg")
        self._chk_show_kofi.setChecked(not self._hide_kofi)
        self._chk_show_kofi.toggled.connect(lambda shown: self._set_hide_kofi(not shown))
        s.addWidget(self._chk_show_kofi)

        s.addWidget(self._section("Hints"))
        self._chk_hide_helper_text = SteempegCheckBox("Hide helper text")
        self._committed_hide_helper_text = load_hide_settings_hints(settings)
        self._chk_hide_helper_text.setChecked(self._committed_hide_helper_text)
        self._chk_hide_helper_text.toggled.connect(self._apply_helper_visibility)
        s.addWidget(self._chk_hide_helper_text)
        hints_row = QHBoxLayout()
        hints_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        hints_row.addWidget(
            self._hint(
                "Restore dismissed «Don't show again» dialogs.",
                optional=False,
            ),
            1,
            Qt.AlignmentFlag.AlignVCenter,
        )
        btn_reset_hints = QPushButton("Reset all")
        btn_reset_hints.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reset_hints.clicked.connect(self._reset_hints)
        hints_row.addWidget(btn_reset_hints, 0, Qt.AlignmentFlag.AlignVCenter)
        s.addLayout(hints_row)
        self._hints_status = QLabel("")
        self._hints_status.setStyleSheet(_HINT)
        s.addWidget(self._hints_status)

        s.addWidget(self._section("Logs / support"))
        support_row = QHBoxLayout()
        support_row.setSpacing(8)
        btn_logs = QPushButton("Open logs folder")
        btn_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_logs.clicked.connect(self._open_logs)
        btn_cache = QPushButton("Clear cache…")
        btn_cache.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cache.clicked.connect(self._clear_cache)
        support_row.addWidget(btn_logs)
        support_row.addWidget(btn_cache)
        support_row.addStretch(1)
        s.addLayout(support_row)

        s.addWidget(self._section("Log levels"))
        for attr, label, loader, _default, help_text in (
            ("_combo_app_log", "App", load_app_log_level, DEFAULT_APP_LOG_LEVEL,
             "Applies immediately."),
            ("_combo_ffmpeg_log", "FFmpeg", load_ffmpeg_log_level, DEFAULT_FFMPEG_LOG_LEVEL,
             "Applies on the next encode or thumbnail."),
            ("_combo_mpv_log", "MPV / PyAV", load_mpv_log_level, DEFAULT_MPV_LOG_LEVEL,
             "Applies to MPV player and PyAV preview logs (MPV changes apply on next player creation or restart)."),
        ):
            row = QHBoxLayout()
            row.setSpacing(8)
            lbl = QLabel(label)
            lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
            combo = QComboBox()
            for value, text in LOG_LEVEL_LABELS:
                combo.addItem(text, value)
            cur = loader(settings)
            idx = combo.findData(cur)
            combo.setCurrentIndex(max(0, idx))
            setattr(self, attr, combo)
            row.addWidget(lbl)
            row.addWidget(combo, 1)
            s.addLayout(row)
            s.addWidget(self._hint(help_text))

        import_row = QHBoxLayout()
        import_row.setSpacing(8)
        import_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        import_row.addWidget(
            self._hint(
                "Pull rendered videos, Screenshots, and cache from an "
                "old_version backup (skips files that already exist)."
            ),
            1,
            Qt.AlignmentFlag.AlignVCenter,
        )
        btn_import = QPushButton("Import from backup…")
        btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_import.clicked.connect(self._import_from_backup)
        import_row.addWidget(btn_import, 0, Qt.AlignmentFlag.AlignVCenter)
        s.addLayout(import_row)
        self._import_status = QLabel("")
        self._import_status.setWordWrap(True)
        self._import_status.setStyleSheet(_HINT)
        s.addWidget(self._import_status)
        s.addStretch(1)
        self._settings_pages.append(("Support", support, s))

        yield

        # ----- PRO -----
        pro_page, pro_lay = _tab_page(self)
        self._steempeg_pro = resolve_steempeg_pro(settings)
        self._pro_banner = self._build_pro_promo_banner()
        pro_lay.addWidget(self._pro_banner)
        self._pro_appearance_options = QWidget(pro_page)
        appearance_layout = QVBoxLayout(self._pro_appearance_options)
        appearance_layout.setContentsMargins(0, 6, 0, 0)
        color_row = QHBoxLayout()
        color_row.addWidget(QLabel("Accent color"))
        self._pro_accent_button = QPushButton()
        self._pro_accent_button.setAccessibleName("Accent color")
        self._pro_accent_button.setIconSize(QSize(16, 16))
        self._pro_accent_button.clicked.connect(self._pick_pro_accent)
        color_row.addWidget(self._pro_accent_button)
        reset_color = QPushButton("Reset")
        reset_color.clicked.connect(lambda: self._set_pro_accent(DEFAULT_PRO_ACCENT))
        color_row.addWidget(reset_color)
        color_row.addStretch()
        appearance_layout.addLayout(color_row)
        self._show_pro_accent(normalize_pro_accent(settings.get(KEY_PRO_ACCENT_COLOR)))
        for key, label, default in (
            (KEY_PRO_RED_ACCENTS, "Use PRO accent colors", True),
            (KEY_PRO_RED_LOGO, "Tint Steempeg logo", True),
            (KEY_PRO_RENDER_BAR_ACCENT, "Use PRO accent for render progress", False),
        ):
            option = SteempegCheckBox(label)
            option.setChecked(bool(settings.get(key, default)))
            option.toggled.connect(lambda checked, pref=key: self._set_pro_appearance(pref, checked))
            appearance_layout.addWidget(option)
        self._pro_appearance_options.setVisible(self._steempeg_pro)
        pro_lay.addWidget(self._pro_appearance_options)
        pro_lay.addStretch(1)
        self._settings_pages.append(("PRO", pro_page, pro_lay))

        kofi, kofi_layout = _tab_page(self)
        kofi_layout.addWidget(self._build_kofi_banner())
        kofi_layout.addStretch(1)
        self._settings_pages.append(("Ko-fi", kofi, kofi_layout))

        yield

        # ----- Advanced -----
        advanced, a = _tab_page(self)
        a.addWidget(self._section("Experimental features"))
        from steempeg.ui.workspace_session import RESTORE_WORKSPACE, restore_workspace_enabled

        override = settings.get(RESTORE_WORKSPACE)
        self._workspace_session_override = override if isinstance(override, bool) else None
        self._chk_workspace_session = SteempegCheckBox("Save Session")

        def refresh_workspace_default():
            if self._workspace_session_override is None:
                self._chk_workspace_session.setChecked(restore_workspace_enabled({
                    KEY_STARTUP_LIBRARY_SCAN: self._combo_startup_scan.currentData(),
                }))

        def set_workspace_override(checked):
            self._workspace_session_override = checked
            self._update_apply_state()

        self._chk_workspace_session.setChecked(restore_workspace_enabled(settings))
        self._chk_workspace_session.clicked.connect(set_workspace_override)
        self._combo_startup_scan.currentIndexChanged.connect(refresh_workspace_default)
        a.addWidget(self._chk_workspace_session)
        a.addWidget(self._hint(
            "Save and restore the working session and show its controls in the title bar. "
            "On by default in Skip, off by default in Progressive, Quick and Full."
        ))

        a.addWidget(self._section("Safety"))
        self._chk_confirm_delete = SteempegCheckBox("Confirm before deleting clips / renders")
        self._chk_confirm_delete.setChecked(load_confirm_before_delete(settings))
        a.addWidget(self._chk_confirm_delete)

        a.addWidget(self._section("Library"))
        self._chk_remember_tab = SteempegCheckBox("Remember last library tab")
        self._chk_remember_tab.setChecked(load_remember_library_tab(settings))
        a.addWidget(self._chk_remember_tab)
        self._chk_allow_list = SteempegCheckBox(
            "Restore classic List view (Clips / Rendered / Screenshots)"
        )
        self._chk_allow_list.setChecked(load_library_allow_list_view(settings))
        a.addWidget(self._chk_allow_list)
        a.addWidget(
            self._hint(
                "Off (default) = Size Big/Medium/Small only. "
                "On = add a List tile inside the Size popup (classic table layout)."
            )
        )

        a.addWidget(self._section("Screenshots"))
        shot_row = QHBoxLayout()
        shot_row.setSpacing(8)
        self._edit_screenshots = QLineEdit()
        self._edit_screenshots.setAccessibleName("Screenshots folder")
        self._edit_screenshots.setPlaceholderText(default_screenshots_dir())
        self._edit_screenshots.setText(resolve_screenshots_folder(settings))
        btn_browse_shots = QPushButton("Browse…")
        btn_browse_shots.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_browse_shots.clicked.connect(self._browse_screenshots_folder)
        btn_reset_shots = QPushButton("Reset")
        btn_reset_shots.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_reset_shots.clicked.connect(self._reset_screenshots_folder)
        shot_row.addWidget(self._edit_screenshots, 1)
        shot_row.addWidget(btn_browse_shots, 0)
        shot_row.addWidget(btn_reset_shots, 0)
        a.addLayout(shot_row)

        a.addWidget(self._section("Preview decode"))
        hw_row = QHBoxLayout()
        hw_row.setSpacing(8)
        hw_lbl = QLabel("Hardware decode")
        hw_lbl.setStyleSheet(_HINT.replace(tok.TEXT_MUTED, tok.TEXT_PRIMARY))
        self._combo_hwdec = QComboBox()
        for value, label in HWDEC_LABELS:
            self._combo_hwdec.addItem(label, value)
        cur_hw = load_hwdec_preview(settings)
        hwidx = self._combo_hwdec.findData(cur_hw)
        self._combo_hwdec.setCurrentIndex(max(0, hwidx))
        hw_row.addWidget(hw_lbl)
        hw_row.addWidget(self._combo_hwdec, 1)
        a.addLayout(hw_row)
        a.addWidget(
            self._hint(
                "Applies the next time the player is created. On Linux, Auto uses "
                "software on NVIDIA and VAAPI on Deck, AMD, and Intel. "
                "Force on uses auto-copy."
            )
        )

        a.addWidget(self._section("Dev tools"))
        self._chk_dev_mode = SteempegCheckBox("Developer mode")
        self._chk_dev_mode.setChecked(load_dev_mode(settings))
        self._chk_dev_mode.setToolTip(
            "Show the Dev footer/title-bar button and Developer Tools dialog. "
            "Also enables Console gamepad actions for QA."
        )
        a.addWidget(self._chk_dev_mode)

        a.addStretch(1)
        self._settings_pages.append(("Advanced", advanced, a))
        yield
        yield from self._mount_settings_frame(root)
        self._sync_kofi_visibility()

        actions = QHBoxLayout()
        actions.setSpacing(8)
        btn_restart = QPushButton(app_window_icon(), "\u2002Restart")
        btn_restart.setAccessibleName("Restart")
        btn_restart.setIconSize(QSize(16, 16))
        btn_restart.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_restart.clicked.connect(self._restart_app)
        self._btn_restart = btn_restart
        actions.addWidget(btn_restart)
        actions.addStretch(1)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.clicked.connect(self.reject)
        from steempeg.ui.widgets.apply_button import ApplyButton

        btn_apply = ApplyButton()
        btn_apply.setObjectName("settingsApplyBtn")
        btn_apply.setMinimumWidth(86)
        btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_apply.clicked.connect(self._apply)
        btn_save = QPushButton("Save")
        btn_save.setObjectName("settingsPrimaryBtn")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.clicked.connect(self._save)
        self._btn_cancel = btn_cancel
        self._btn_apply = btn_apply
        self._btn_save = btn_save
        actions.addWidget(btn_cancel)
        actions.addWidget(btn_apply)
        actions.addWidget(btn_save)
        root.addLayout(actions)

        # Wheel over closed combos/spins must scroll the tab, not change values.
        from steempeg.ui.widgets.no_wheel_filter import install_no_wheel_value_filter

        install_no_wheel_value_filter(self)

        yield
        yield from self._prepare_form_chrome()
        self._apply_helper_visibility()

        # Content can inflate sizeHint during build — re-cap before first map/center.
        self._apply_settings_geometry()
        self._init_apply_tracking()
        for _title, page, _layout in self._settings_pages:
            yield
            page.ensurePolished()
            page.layout().activate()

    def _mount_settings_frame(self, root: QVBoxLayout):
        """Puts the built pages into the picked frame: rail + cards, one scroll, or classic tabs."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.settings_search import SettingsSearch
        from steempeg.ui.widgets.setting_help import place_setting_help

        self._settings_search = SettingsSearch(self, self._settings_page_visible)
        self._settings_search.setting_selected.connect(self._reveal_search_result)
        self._settings_search.results_visible.connect(self._show_settings_search_results)
        self._settings_search_scroll = _scroll_settings_tab(
            self._settings_search.results_body, self._settings_body_bg()
        )
        self._settings_search_scroll.hide()
        classic_tabs = self._settings_layout == settings_layouts.SETTINGS_LAYOUT_TABS
        place_setting_help(self._pane_controls.layout())
        for index, (title, _page, page_layout) in enumerate(self._settings_pages):
            place_setting_help(page_layout)
            # PRO and Ko-fi already have their own panels.
            if title not in ("PRO", "Ko-fi"):
                settings_layouts.regroup_page_into_cards(page_layout, framed=not classic_tabs)
            self._settings_search.index_page(index, title, page_layout)
            yield

        if classic_tabs:
            tabs = QTabWidget()
            tabs.setStyleSheet(ut.settings_dialog_tabs_stylesheet())
            tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            for title, page, _layout in self._settings_pages:
                tab = _scroll_settings_tab(page)
                if title == "Ko-fi":
                    tabs.addTab(tab, load_icon("kofi.png", 16), title)
                else:
                    tabs.addTab(tab, title)
            self._settings_tabs = tabs
            self._settings_search.setMaximumWidth(settings_layouts.SETTINGS_RAIL_WIDTH)
            tabs.currentChanged.connect(self._on_settings_page_changed)
            root.addWidget(self._settings_search)
            body = QHBoxLayout()
            body.addWidget(tabs, 1)
            body.addWidget(self._settings_search_scroll, 1)
            root.addLayout(body, 1)
            return

        pages = [(title, page) for title, page, _layout in self._settings_pages]

        def wrap_on_dialog_face(page: QWidget) -> QScrollArea:
            """Cards sit straight on the dialog face, same as the rail beside them."""
            return _scroll_settings_tab(page, bg=self._settings_body_bg())

        if self._settings_layout == settings_layouts.SETTINGS_LAYOUT_SCROLL:
            frame = settings_layouts.SettingsScrollFrame(pages, wrap_on_dialog_face)
            root.addWidget(frame, 1)
        else:
            frame = settings_layouts.SettingsRailFrame([title for title, _page in pages], self)
            root.addWidget(frame, 1)
            for _title, page in pages:
                frame.add_page(_scroll_settings_tab(page, self._settings_body_bg(), parent=frame.stack))
                yield
        self._settings_frame = frame
        self._settings_tabs = frame.stack
        self._settings_tabs.currentChanged.connect(self._on_settings_page_changed)
        frame.rail.layout().insertWidget(0, self._settings_search)
        frame.layout().addWidget(self._settings_search_scroll, 1)
        for button in frame.buttons:
            button.pressed.connect(self._settings_search.clear)

    def _page_title_at(self, index: int) -> str:
        pages = getattr(self, "_settings_pages", ())
        if 0 <= index < len(pages):
            return str(pages[index][0])
        return str(index)

    def _on_settings_page_changed(self, index: int) -> None:
        started = time.perf_counter()
        prev_idx = getattr(self, "_last_tab_index", 0)
        self._last_tab_index = index
        preview = getattr(self, "_settings_preview_theme", None)
        if preview is not None and index not in self._settings_preview_styled_pages:
            tabs = getattr(self, "_settings_tabs", None)
            widget = tabs.widget(index) if tabs is not None else None
            if isinstance(widget, QScrollArea):
                from steempeg.ui import ui_theme as ut

                with ut.temporary_palette(preview) as palette:
                    self._apply_preview_theme_to_scroll(widget, palette)
                self._settings_preview_styled_pages.add(index)
        switch_ms = (time.perf_counter() - started) * 1000
        if not self.isVisible():
            return
        tel = SettingsDialog._settings_telemetry_enabled(self._app)
        from_name = self._page_title_at(prev_idx)
        to_name = self._page_title_at(index)

        def _log_tab_turn() -> None:
            turn_ms = (time.perf_counter() - started) * 1000
            if tel or switch_ms >= 50.0 or turn_ms >= 100.0:
                logging.info(
                    "[settings-tel] tab_switch from=%s to=%s switch=%.1fms turn=%.1fms",
                    from_name,
                    to_name,
                    switch_ms,
                    turn_ms,
                )

        QTimer.singleShot(0, _log_tab_turn)

    def _show_settings_search_results(self, active: bool) -> None:
        self._settings_tabs.setVisible(not active)
        self._settings_search_scroll.setVisible(active)
        if active:
            self._settings_search_scroll.verticalScrollBar().setValue(0)

    def _settings_page_visible(self, index: int) -> bool:
        if isinstance(self._settings_tabs, QTabWidget):
            return self._settings_tabs.isTabVisible(index)
        return not self._settings_frame.buttons[index].isHidden()

    def _reveal_search_result(self, target: QWidget) -> None:
        self._settings_search_scroll.ensureWidgetVisible(target, 0, 20)
        if target.isEnabled() and target.focusPolicy() != Qt.FocusPolicy.NoFocus:
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    def _settings_body_bg(self) -> str:
        """Fill behind the pages: shell gray for classic tabs, the dialog face for card frames."""
        if self._settings_layout == settings_layouts.SETTINGS_LAYOUT_TABS:
            return tok.BG_SHELL
        return getattr(self, "_bg_color", None) or tok.BG_SHELL

    def _apply_settings_geometry(self) -> None:
        """Comfort design size, capped so the shell stays on-screen and centerable."""
        from steempeg.ui.ui_density import scaled_dialog_size

        parent = self.parentWidget()
        w, h = scaled_dialog_size(
            getattr(self, "_design_w", _SETTINGS_DESIGN_W), _SETTINGS_DESIGN_H, parent=parent
        )
        max_h = _settings_max_height(parent)
        target_h = min(h, max_h)
        self.setMaximumHeight(max_h)
        self.setMinimumHeight(min(_SETTINGS_MIN_H, target_h))
        self._map_w = w
        self._map_h = target_h
        self.resize(w, target_h)

    def _prepare_geometry_before_map(self) -> None:
        # Re-apply cap + exact parent center on every open (before DWM maps us).
        self._map_started_at = time.perf_counter()
        self._apply_settings_geometry()
        self.ensurePolished()
        self._center_on_parent()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        started = getattr(self, "_map_started_at", None)
        if started is not None:
            self._map_ms = (time.perf_counter() - started) * 1000

    def _center_on_parent(self) -> None:
        """Dead-center on the Steempeg main window using the capped map size."""
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtWidgets import QApplication, QWidget

        ref: QWidget | None = None
        parent = self.parentWidget()
        if isinstance(parent, QWidget) and parent.isVisible():
            ref = parent.window() if parent.window() is not None else parent
        if ref is None:
            aw = QApplication.activeWindow()
            if isinstance(aw, QWidget):
                ref = aw

        dw = max(int(getattr(self, "_map_w", 0) or self.width() or 1), 1)
        dh = max(int(getattr(self, "_map_h", 0) or self.height() or 1), 1)

        if ref is not None and ref.isVisible():
            origin = ref.mapToGlobal(QPoint(0, 0))
            rw, rh = max(ref.width(), 1), max(ref.height(), 1)
            x = origin.x() + (rw - dw) // 2
            y = origin.y() + (rh - dh) // 2
            # If somehow still taller/wider than the host, pin to the host origin
            # rather than drifting with negative half-deltas.
            if dw > rw:
                x = origin.x()
            if dh > rh:
                y = origin.y()
        else:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            avail = screen.availableGeometry()
            x = avail.x() + (avail.width() - dw) // 2
            y = avail.y() + (avail.height() - dh) // 2

        screen = None
        if ref is not None:
            screen = QGuiApplication.screenAt(ref.mapToGlobal(ref.rect().center()))
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.x(), min(x, avail.x() + max(0, avail.width() - dw)))
            y = max(avail.y(), min(y, avail.y() + max(0, avail.height() - dh)))
        self.move(x, y)

    @staticmethod
    def _section(text: str) -> QLabel:
        """Bold section title; in the rail / scroll frames each one opens a new card."""
        lbl = QLabel(text)
        lbl.setStyleSheet(_SECTION)
        settings_layouts.mark_section_title(lbl)
        return lbl

    @staticmethod
    def _hint(
        text: str,
        *,
        optional: bool = True,
        inline: bool = False,
        parent: QWidget | None = None,
    ) -> QWidget:
        """Explanation for one setting.

        The usual result is a ? circle. ``inline`` and ``optional=False`` keep
        a line on the card: a live warning, or the only label a control has.
        Optional circles hide together from Support → Hints.
        """
        if not inline and optional:
            from steempeg.ui.widgets.setting_help import SettingHelpButton

            return SettingHelpButton(text, parent=parent)
        row = QWidget(parent)
        row.setStyleSheet("background: transparent;")
        if optional:
            row.setProperty("settings_helper", True)
        # Prefer intrinsic height so a button row cannot stretch the icon to the top.
        row.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        lbl.setStyleSheet(_HINT)
        lbl.ensurePolished()
        icon_sz = 12
        icon_lbl = QLabel()
        # Use the actual styled font, including when the text wraps.
        icon_lbl.setFixedSize(icon_sz, max(icon_sz, lbl.fontMetrics().height()))
        icon_lbl.setStyleSheet("background: transparent; border: none; padding: 0;")
        pix = title_bar_info_pixmap(tok.TEXT_MUTED, icon_sz)
        if pix is not None and not pix.isNull():
            icon_lbl.setPixmap(pix)
        icon_lbl.setAlignment(
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter
        )

        lay.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
        lay.addWidget(lbl, 1, Qt.AlignmentFlag.AlignTop)
        lay.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        row._hint_label = lbl  # type: ignore[attr-defined]
        return row

    @staticmethod
    def _set_hint_text(hint_widget: QWidget, text: str) -> None:
        from steempeg.ui.widgets.setting_help import SettingHelpButton

        if isinstance(hint_widget, SettingHelpButton):
            hint_widget.set_help_text(text)
            return
        lbl = getattr(hint_widget, "_hint_label", None)
        if isinstance(lbl, QLabel):
            lbl.setText(text)
        elif isinstance(hint_widget, QLabel):
            hint_widget.setText(text)

    def _apply_helper_visibility(self, *_args) -> None:
        """Show or hide every optional helper line. The checkbox itself stays."""
        chk = getattr(self, "_chk_hide_helper_text", None)
        show = True if chk is None else not chk.isChecked()
        edit = getattr(self, "_edit_export_folder", None)
        folder = ""
        if edit is not None:
            folder = normalize_export_folder(edit.text()) or default_export_dir()
        outside = is_outside_default_rendered(folder) if folder else False
        for widget in self.findChildren(QWidget):
            if not widget.property("settings_helper"):
                continue
            if widget.property("helper_when_outside"):
                widget.setVisible(show and outside)
            else:
                widget.setVisible(show)
        self._sync_deck_style_rows()

    def _on_hotkey_binding_changed(self, action_id: str, new_value: str) -> None:
        """Resolve conflicts when a shortcut is assigned to a different action."""
        from steempeg.ui.player_hotkeys import (
            HOTKEY_ACTION_LABELS,
            format_hotkey_display,
        )

        buttons = getattr(self, "_hotkey_buttons", {})
        status = getattr(self, "_hotkey_status_label", None)
        reassigned_from: list[str] = []
        if new_value:
            fold = new_value.casefold()
            for other_id, other_btn in buttons.items():
                if other_id == action_id:
                    continue
                other_val = other_btn.binding()
                if other_val and other_val.casefold() == fold:
                    other_btn.set_binding("", emit=False)
                    reassigned_from.append(HOTKEY_ACTION_LABELS.get(other_id, other_id))
        if status is not None:
            if reassigned_from:
                names = ", ".join(reassigned_from)
                self._set_hint_text(
                    status,
                    f"Reassigned '{format_hotkey_display(new_value)}' from {names}.",
                )
                status.setVisible(True)
            else:
                status.setVisible(False)
        self._sync_hotkey_reset_button()
        self._update_apply_state()

    def _reset_player_hotkeys(self) -> None:
        """Reset all player shortcut fields in the form to their defaults."""
        from steempeg.ui.player_hotkeys import DEFAULT_PLAYER_HOTKEYS

        buttons = getattr(self, "_hotkey_buttons", {})
        for action_id, btn in buttons.items():
            btn.set_binding(DEFAULT_PLAYER_HOTKEYS.get(action_id, ""), emit=False)
        status = getattr(self, "_hotkey_status_label", None)
        if status is not None:
            status.setVisible(False)
        self._sync_hotkey_reset_button()
        self._update_apply_state()

    def _sync_hotkey_reset_button(self) -> None:
        """Enable Reset only when at least one binding differs from defaults."""
        btn_reset = getattr(self, "_btn_reset_hotkeys", None)
        buttons = getattr(self, "_hotkey_buttons", None)
        if btn_reset is None or not buttons:
            return
        from steempeg.ui.player_hotkeys import DEFAULT_PLAYER_HOTKEYS

        current = {aid: btn.binding() for aid, btn in buttons.items()}
        btn_reset.setEnabled(current != DEFAULT_PLAYER_HOTKEYS)
