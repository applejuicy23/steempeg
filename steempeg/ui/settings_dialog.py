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
    load_clip_card_hover_preview,
    load_clip_card_hover_preview_delay_sec,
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
    get_clip_card_hover_preview,
    set_clip_card_hover_preview,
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

# Persisted preference keys
KEY_NOTIFY_ON_RENDER_COMPLETE = "notify_on_render_complete"
KEY_NOTIFY_ON_NEW_CLIP = "notify_on_new_clip"
KEY_RENDER_PROCESS_PRIORITY = "render_process_priority"
KEY_PAUSE_PREVIEW_DURING_RENDER = "pause_preview_during_render"

HINT_DISMISS_KEYS: tuple[str, ...] = (
    "original_preset_warning_dismissed",
    "render_queue_duplicate_notice_dismissed",
    "render_queue_empty_hint_dismissed",
    "portable_queue_empty_hint_dismissed",
    "small_screen_warning_dismissed",
)

KEY_SMALL_SCREEN_WARNING_DISMISSED = "small_screen_warning_dismissed"

PRIORITY_NORMAL = "normal"
PRIORITY_ABOVE = "above_normal"
PRIORITY_HIGH = "high"
_PRIORITY_LABELS = (
    (PRIORITY_NORMAL, "Normal"),
    (PRIORITY_ABOVE, "Above normal"),
    (PRIORITY_HIGH, "High"),
)

_SECTION = (
    f"color: {tok.TEXT_TITLE}; font-size: 13px; font-weight: bold; "
    f"background: transparent; font-family: {tok.FONT_APP};"
)
_HINT = (
    f"color: {tok.TEXT_MUTED}; font-size: 11px; background: transparent; "
    f"font-family: {tok.FONT_APP};"
)

_SETTINGS_DESIGN_W = 540
# Rail and one-scroll frames carry a section rail beside the cards.
_SETTINGS_RAIL_DESIGN_W = 780
_SETTINGS_RAIL_MIN_W = 640
_SETTINGS_DESIGN_H = 560
# Keep the shell shorter than the Steempeg window / work area so it can center.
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


def _apply_scroll_surface_palette(widget: QWidget | None, bg: str) -> None:
    """Paint scroll surface/viewport via QPalette so theme swaps skip QSS repolish."""
    if widget is None:
        return
    from PySide6.QtGui import QPalette

    widget.setAutoFillBackground(True)
    pal = widget.palette()
    qc = QColor(bg)
    for group in (
        QPalette.ColorGroup.Active,
        QPalette.ColorGroup.Inactive,
        QPalette.ColorGroup.Disabled,
    ):
        pal.setColor(group, QPalette.ColorRole.Window, qc)
        pal.setColor(group, QPalette.ColorRole.Base, qc)
    widget.setPalette(pal)


def _settings_scroll_stylesheet(bg: str) -> str:
    """Single scroll QSS covering viewport, inner page body, and suppressed scrollbar."""
    from steempeg.ui.library.library_styles import LIBRARY_SCROLLBAR_VERTICAL

    return (
        tok.dialog_scroll_stylesheet(bg)
        + f"\nQWidget#settingsPageInner {{ background-color: {bg}; }}\n"
        + LIBRARY_SCROLLBAR_VERTICAL
    )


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


def _render_pro_icon(size: int, draw_fn) -> QIcon:
    """Render a crisp 2x HiDPI white vector icon for PRO banner action buttons."""
    dpr = 2.0
    pm = QPixmap(int(size * dpr), int(size * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    pm.setDevicePixelRatio(dpr)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor("#ffffff"))
    pen.setWidthF(2.1 * (size / 16.0))
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    draw_fn(painter, size / 16.0)
    painter.end()
    return QIcon(pm)


def _make_pro_upgrade_icon(size: int = 16) -> QIcon:
    """Bold circle with an upward arrow for the Get PRO action button."""
    def _draw(painter: QPainter, k: float) -> None:
        painter.drawEllipse(QPointF(8.0 * k, 8.0 * k), 6.2 * k, 6.2 * k)
        painter.drawLine(QPointF(8.0 * k, 11.1 * k), QPointF(8.0 * k, 5.0 * k))
        painter.drawPolyline([
            QPointF(5.5 * k, 7.4 * k),
            QPointF(8.0 * k, 4.9 * k),
            QPointF(10.5 * k, 7.4 * k),
        ])

    return _render_pro_icon(size, _draw)


def _make_pro_exit_icon(size: int = 16) -> QIcon:
    """Bold left-pointing arrow centered for the Turn off PRO action button."""
    def _draw(painter: QPainter, k: float) -> None:
        painter.drawLine(QPointF(12.8 * k, 8.0 * k), QPointF(3.5 * k, 8.0 * k))
        painter.drawPolyline([
            QPointF(7.1 * k, 4.4 * k),
            QPointF(3.4 * k, 8.0 * k),
            QPointF(7.1 * k, 11.6 * k),
        ])

    return _render_pro_icon(size, _draw)


def _pro_action_button_stylesheet() -> str:
    """Solid red face for Get it now for free and Turn off PRO."""
    return f"""
        QPushButton {{
            background-color: #d64545;
            color: #ffffff;
            border: 1px solid #e85a5a;
            border-radius: 10px;
            padding: 10px 18px;
            font-size: 13px;
            font-weight: bold;
            font-family: {tok.FONT_APP};
        }}
        QPushButton:hover {{
            background-color: #e25555;
            border-color: #ff8a8a;
        }}
        QPushButton:pressed {{
            background-color: #b33838;
        }}
    """


def _pro_kofi_support_stylesheet() -> str:
    """Cream Ko-fi pill, the same height as the red PRO action."""
    return """
        QPushButton {
            background-color: #FFF9F3;
            color: #3A342E;
            border: 1px solid #E0D5C8;
            border-radius: 18px;
            padding: 10px 15px;
            font-family: "Fredoka", "Candara", "Calibri", "Segoe UI", sans-serif;
            font-size: 14px;
            font-weight: 700;
            outline: none;
        }
        QPushButton:hover {
            background-color: #F3EBE2;
            border-color: #D4C8B8;
        }
        QPushButton:pressed {
            background-color: #EDE4D8;
        }
    """


class SettingsDialog(SteempegDialog):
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
        self._export_folder_hint = self._hint("", inline=True)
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

        self._deck_style_host = QWidget()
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
    def _hint(text: str, *, optional: bool = True, inline: bool = False) -> QWidget:
        """Explanation for one setting.

        The usual result is a ? circle. ``inline`` and ``optional=False`` keep
        a line on the card: a live warning, or the only label a control has.
        Optional circles hide together from Support → Hints.
        """
        if not inline and optional:
            from steempeg.ui.widgets.setting_help import SettingHelpButton

            return SettingHelpButton(text)
        row = QWidget()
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

        pix = app_logo_pixmap(48, dpr=1.0)
        if pix is None or pix.isNull():
            from PySide6.QtGui import QPixmap

            pix = QPixmap(get_resource_path("logo.png"))
        # logo.png is a disc on an opaque square — mask corners for the red banner.
        if pix is not None and not pix.isNull():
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
        btn_get = QPushButton("Get it now for free")
        btn_get.setObjectName("ProPromoGetBtn")
        btn_get.setIcon(_make_pro_upgrade_icon(16))
        btn_get.setIconSize(QSize(16, 16))
        btn_get.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_get.setStyleSheet(_pro_action_button_stylesheet())
        btn_get.clicked.connect(self._on_get_steempeg_pro)
        btn_off = QPushButton("Turn off PRO")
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
        for widget in self._apply_controls.values():
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._update_apply_state)
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(self._update_apply_state)
            elif isinstance(widget, QSpinBox):
                widget.valueChanged.connect(self._update_apply_state)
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
        values = {}
        for name, widget in self._apply_controls.items():
            if isinstance(widget, QComboBox):
                values[name] = (widget.currentData(), widget.currentText())
            elif isinstance(widget, QCheckBox):
                values[name] = widget.isChecked()
            elif isinstance(widget, QSpinBox):
                values[name] = widget.value()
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

    def _apply_settings_form_chrome(self) -> None:
        for _ in self._prepare_form_chrome():
            pass

    def _prepare_form_chrome(self):
        """Theme-aware combos, line edits, and secondary buttons across all tabs."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.window_chrome import _TrafficLight

        palette = ut.active_palette()
        self._pane_controls.setStyleSheet(
            f"QFrame#paneWidthControls {{background: {palette.bg_settings_panel}; "
            f"border: 1px solid {palette.border_card}; border-radius: 10px;}}"
        )
        combo_qss = ut.settings_dialog_combo_stylesheet()
        for index, combo in enumerate(self.findChildren(QComboBox), 1):
            combo.setStyleSheet(combo_qss)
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
            edit.setStyleSheet(edit_qss)
        self._settings_search.apply_chrome()

        from steempeg.ui.smart_deletor_panel import _field_style

        pane_qss = _field_style()
        for spin in getattr(self, "_pane_spins", {}).values():
            inner = spin.lineEdit()
            if inner is not None:
                inner.setStyleSheet("")
            spin.setStyleSheet(pane_qss)

        sec_qss = ut.settings_dialog_secondary_button_stylesheet()
        about_sec = ut.about_secondary_button_stylesheet()
        about_accent = ut.about_accent_button_stylesheet()
        for index, btn in enumerate(self.findChildren(QPushButton)):
            if index % 8 == 0:
                yield
            # Title-bar traffic lights are QPushButtons — never restyle them as
            # form secondary buttons (idle becomes a gray square outline; they
            # paint the disc themselves).
            if isinstance(btn, _TrafficLight):
                btn.update()
                continue
            if btn.objectName() == settings_layouts.RAIL_BUTTON_OBJECT_NAME:
                continue
            if btn.objectName() in ("ProPromoGetBtn", "ProPromoOffBtn"):
                btn.setStyleSheet(_pro_action_button_stylesheet())
                continue
            if btn.objectName() == "ProPromoSupportBtn":
                btn.setStyleSheet(_pro_kofi_support_stylesheet())
                continue
            if btn.objectName() == "KofiCopyLink":
                continue
            if btn.objectName() == "KofiHideButton":
                btn.setStyleSheet(sec_qss + "QPushButton { padding: 0px; }")
                continue
            if btn.objectName() == "settingsPrimaryBtn" or btn is getattr(
                self, "_btn_save", None
            ):
                btn.setStyleSheet(about_accent)
                continue
            if btn is getattr(self, "_btn_apply", None):
                btn.setStyleSheet(about_sec + "QPushButton#settingsApplyBtn { padding: 6px 14px; }")
                continue
            if btn in (self._btn_cancel, self._btn_restart):
                btn.setStyleSheet(about_sec)
                continue
            btn.setStyleSheet(sec_qss)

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
                tabs.setStyleSheet(ut.settings_dialog_tabs_stylesheet())
            elif tabs is not None:
                tabs.setStyleSheet("")
            frame = getattr(self, "_settings_frame", None)
            if frame is not None:
                frame.apply_ui_theme_chrome(preview_palette=None)
            card_qss = settings_layouts.settings_card_stylesheet()
            for card in self.findChildren(QFrame, settings_layouts.CARD_OBJECT_NAME):
                card.setStyleSheet(card_qss)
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
                scroll.setStyleSheet(scroll_qss)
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
            theme_combo.setStyleSheet(ut.settings_dialog_combo_stylesheet())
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
        scroll.setStyleSheet(_settings_scroll_stylesheet(bg))
        card_qss = settings_layouts.settings_card_stylesheet()
        for card in scroll.findChildren(QFrame, settings_layouts.CARD_OBJECT_NAME):
            card.setStyleSheet(card_qss)
        pane_controls = getattr(self, "_pane_controls", None)
        if pane_controls is not None and scroll.isAncestorOf(pane_controls):
            pane_controls.setStyleSheet(
                f"QFrame#paneWidthControls {{background: {palette.bg_settings_panel}; "
                f"border: 1px solid {palette.border_card}; border-radius: 10px;}}"
            )
        combo_qss = ut.settings_dialog_combo_stylesheet()
        for combo in scroll.findChildren(QComboBox):
            if skip_combo is not None and combo is skip_combo:
                continue
            combo.setStyleSheet(combo_qss)
        edit_qss = ut.settings_dialog_line_edit_stylesheet()
        for edit in scroll.findChildren(QLineEdit):
            if (
                isinstance(edit.parentWidget(), QSpinBox)
                or edit.objectName() == "settingsSearchInput"
            ):
                continue
            edit.setStyleSheet(edit_qss)
        pane_spins = getattr(self, "_pane_spins", {})
        if pane_spins:
            from steempeg.ui.smart_deletor_panel import _field_style

            pane_qss = _field_style()
            for spin in pane_spins.values():
                if not scroll.isAncestorOf(spin):
                    continue
                inner_edit = spin.lineEdit()
                if inner_edit is not None:
                    inner_edit.setStyleSheet("")
                spin.setStyleSheet(pane_qss)
        sec_qss = ut.settings_dialog_secondary_button_stylesheet()
        for btn in scroll.findChildren(QPushButton):
            if btn.objectName() in ("ProPromoGetBtn", "ProPromoOffBtn"):
                btn.setStyleSheet(_pro_action_button_stylesheet())
                continue
            if btn.objectName() == "ProPromoSupportBtn":
                btn.setStyleSheet(_pro_kofi_support_stylesheet())
                continue
            if btn.objectName() == "KofiCopyLink":
                continue
            if btn.objectName() == "KofiHideButton":
                btn.setStyleSheet(sec_qss + "QPushButton { padding: 0px; }")
                continue
            btn.setStyleSheet(sec_qss)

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
                    tabs.setStyleSheet(ut.settings_dialog_tabs_stylesheet())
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
                    btn_save.setStyleSheet(about_accent)
                btn_apply = getattr(self, "_btn_apply", None)
                if btn_apply is not None:
                    btn_apply.setStyleSheet(
                        about_sec + "QPushButton#settingsApplyBtn { padding: 6px 14px; }"
                    )
                for btn in (
                    getattr(self, "_btn_cancel", None),
                    getattr(self, "_btn_restart", None),
                ):
                    if btn is not None:
                        btn.setStyleSheet(about_sec)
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
        tel = SettingsDialog._settings_telemetry_enabled(self._app)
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
            else:
                widget.setText(saved)
        # Combo signals keep local descriptions current but also arm live previews.
        self._stop_visual_preview_timers()
        self._refresh_export_folder_hint()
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
        if SettingsDialog._settings_telemetry_enabled(self._app) or total_ms >= 100.0:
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


def _load_settings(app) -> dict:
    try:
        return app.load_user_settings() or {}
    except Exception:
        return {}


class _SettingsSnapshot(dict):
    """Record preferences consumed by the form so unrelated saves keep it warm."""

    def __init__(self, settings: dict):
        super().__init__(deepcopy(settings))
        # Form builders migrate a few legacy values in place. Compare against
        # the original input so that normalization alone cannot invalidate it.
        self._original = deepcopy(settings)
        self.read_keys = set()

    def get(self, key, default=None):
        self.read_keys.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read_keys.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.read_keys.add(key)
        return super().__contains__(key)

    def matches(self, current: dict) -> bool:
        # Some preference loaders replace an empty dict with their defaults.
        if not self._original:
            return not current
        missing = object()
        return all(self._original.get(key, missing) == current.get(key, missing)
                   for key in self.read_keys)

    def record_save(self, previous: dict, updates: dict) -> None:
        """Keep a form current for its own writes, but invalidate external edits."""
        if self.matches(previous):
            self._original.update(deepcopy(updates))


class _SettingsWarmup(QObject):
    """Prepare and retain one stock Settings form when it still matches saved preferences."""

    # Passive MouseMove must not delay warmup while the pointer heads to Settings.
    _INPUT_EVENTS = frozenset((QEvent.Type.MouseButtonPress,
                               QEvent.Type.KeyPress, QEvent.Type.Wheel, QEvent.Type.TouchUpdate))
    _STEP_BUDGET_S = 0.012
    _STEP_INTERVAL_MS = 8
    _INPUT_COOLDOWN_S = 0.15
    _INPUT_RETRY_MS = 80
    _UI_BUSY = (
        "_startup_settle_active",
        "_scan_flush_scheduled",
        "_rendered_restore_chunk_scheduled",
    )
    _UI_BUSY_RETRY_MS = 50
    _BUSY_RETRY_MS = 150

    def __init__(self, app):
        super().__init__(app.ui)
        self.app = app
        self.dialog = None
        self.snapshot = None
        self.context = None
        self.last_input = 0.0
        self.slowest_step = 0.0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._step)

    def schedule(self, delay_ms: int = 750) -> None:
        QApplication.instance().installEventFilter(self)
        self.timer.start(max(0, int(delay_ms)))

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() in self._INPUT_EVENTS:
            self.last_input = time.monotonic()
        return False

    def _stop(self) -> None:
        self.timer.stop()
        QApplication.instance().removeEventFilter(self)

    def _context(self) -> tuple:
        from steempeg.ui import ui_theme

        screen = self.app.ui.screen()
        return (
            self.app.ui, bool(getattr(self.app, "_portable_shell", False)),
            ui_theme.active_palette().name, tok.FONT_APP, QApplication.font().toString(),
            screen.name() if screen else None, screen.logicalDotsPerInch() if screen else None,
            get_clip_card_style(), get_player_header_size(), get_timeline_strip_size(),
            get_volume_boost_ceiling(), get_speed_boost_ceiling(),
        )

    def _discard(self) -> None:
        if self.dialog is not None:
            self.dialog._form_builder = None
            self.dialog.deleteLater()
        self.dialog = self.snapshot = self.context = None

    def _step(self) -> None:
        if not self.app.ui.isVisible():
            self.timer.start(750)
            return
        if (QApplication.activeModalWidget() is not None
                or getattr(self.app, "_app_settings_open", False)
                or QApplication.mouseButtons() != Qt.MouseButton.NoButton
                or getattr(self.app, "_is_switching", False)
                or getattr(self.app, "_awaiting_first_frame", False)):
            self.timer.start(self._BUSY_RETRY_MS)
            return
        if any(getattr(self.app, key, False) for key in self._UI_BUSY):
            self.timer.start(self._UI_BUSY_RETRY_MS)
            return
        if time.monotonic() - self.last_input < self._INPUT_COOLDOWN_S:
            self.timer.start(self._INPUT_RETRY_MS)
            return
        t0 = time.perf_counter()
        deadline = t0 + self._STEP_BUDGET_S
        try:
            context = self._context()
            if self.dialog is not None and context != self.context:
                self._discard()
            if self.dialog is None:
                self.slowest_step = 0.0
                self.snapshot = _SettingsSnapshot(_load_settings(self.app))
                self.context = context
                self.dialog = SettingsDialog(self.app, prepared_settings=self.snapshot)
                ready = False
            else:
                ready = False
            while not ready:
                ready = self.dialog.prepare_next_step()
                if ready or time.perf_counter() >= deadline:
                    break
            if ready:
                settings_layouts.warm_rail_glyph_cache()
            self.slowest_step = max(self.slowest_step, time.perf_counter() - t0)
            if ready:
                logging.info("Settings warmup: all pages ready, longest slice %.1f ms",
                             self.slowest_step * 1000)
                self._stop()
            else:
                self.timer.start(self._STEP_INTERVAL_MS)
        except Exception:
            self._stop()
            self._discard()
            logging.exception("Settings warmup failed; normal opening remains available")

    def take(self) -> SettingsDialog | None:
        self._stop()
        if self.dialog is None:
            return None
        try:
            current = _load_settings(self.app)
            ctx_match = self.context == self._context()
            snap_match = self.snapshot.matches(current)
            if ctx_match and snap_match:
                prep_at = time.perf_counter()
                self.dialog.finish_preparation()
                finish_prep_ms = (time.perf_counter() - prep_at) * 1000
                # A partial build may discover additional preference dependencies.
                if self.snapshot.matches(current):
                    dialog = self.dialog
                    refresh_at = time.perf_counter()
                    dialog.refresh_before_opening(current)
                    refresh_ms = (time.perf_counter() - refresh_at) * 1000
                    dialog._last_finish_prep_ms = finish_prep_ms
                    dialog._last_refresh_ms = refresh_ms
                    self.dialog = None
                    return dialog
                logging.debug(
                    "Settings warmup invalidated after finish_preparation (snapshot_match=False)"
                )
            else:
                logging.debug(
                    "Settings warmup invalidated before open (context_match=%s snapshot_match=%s)",
                    ctx_match,
                    snap_match,
                )
        except Exception:
            logging.exception("Could not open prepared Settings; rebuilding")
        self._discard()
        return None

    def build_for_opening(self, *, between_steps=None) -> SettingsDialog:
        """Build a stock form now, optionally yielding to the startup splash."""
        self.snapshot = _SettingsSnapshot(_load_settings(self.app))
        self.context = self._context()
        dialog = SettingsDialog(self.app, prepared_settings=self.snapshot)
        while not dialog.prepare_next_step():
            if between_steps is not None:
                between_steps()
        return dialog

    def retain(self, dialog: SettingsDialog) -> bool:
        """Cache a clean form only while its preferences and presentation still match."""
        if (
            self.snapshot is None
            or dialog._form_has_unsaved_changes()
            or self.context != self._context()
            or not self.snapshot.matches(_load_settings(self.app))
        ):
            self.snapshot = self.context = None
            return False
        # Match the initial navigation on a fresh open. Do this while hidden.
        dialog._settings_search.clear()
        tabs = dialog._settings_tabs
        for index in range(tabs.count()):
            tabs.widget(index).verticalScrollBar().setValue(0)
        tabs.setCurrentIndex(0)
        self.dialog = dialog
        return True


def prepare_settings_at_startup(app, *, between_steps=None) -> None:
    """Build the hidden stock form before the main window accepts clicks."""
    warmup = app._settings_warmup = _SettingsWarmup(app)
    warmup.dialog = warmup.build_for_opening(between_steps=between_steps)
    logging.info("Settings startup warmup: all pages ready")


def schedule_settings_warmup(app, *, initial_delay_ms: int = 250) -> None:
    """Warm Settings pages in short idle slices after the main window is shown."""
    warmup = getattr(app, "_settings_warmup", None)
    if warmup is None:
        warmup = app._settings_warmup = _SettingsWarmup(app)
    if warmup.dialog is None:
        warmup.schedule(delay_ms=initial_delay_ms)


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
