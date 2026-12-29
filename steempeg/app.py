import os
import sys


# libmpv expects the process numeric locale to use a dot as the decimal
# separator.  This must run before importing any Qt or MPV-dependent module so
# direct launches (``./Steempeg-linux``) behave like the packaged desktop entry.
from steempeg.infra.numeric_locale import configure_numeric_locale

configure_numeric_locale()


if __name__ == "__main__":
    # Divert frozen Windows preview workers before loading Qt, mpv or the UI.
    import sys as _sys

    if "--preview-worker" in _sys.argv[1:]:
        from steempeg.core.preview_decoder import serve_stdio

        serve_stdio()
        _sys.exit(0)
    if "--card-preview-worker" in _sys.argv[1:]:
        from steempeg.core.card_preview_decoder import serve_stdio

        serve_stdio()
        _sys.exit(0)

from time import perf_counter as _startup_perf_counter
_STARTUP_ENTRY = _startup_perf_counter()

from steempeg.version import APP_VERSION_STR
from steempeg.ui import design_tokens as tok
from steempeg.ui.ui_theme import set_stylesheet_if_changed as _theme_style
from steempeg.ui.pro_appearance import apply_pro_appearance, playback_transport_icon, themed_asset_path
from steempeg.ui.main_window import MainWindow
from steempeg.infra.logging import (
    global_exception_handler,
    log_startup_environment,
    make_mpv_log_handler,
    prune_old_logs,
    session_timestamp,
    setup_logging,
    setup_media_logging,
)
from steempeg.infra import paths
from steempeg.ui.player.surface import MPVWrapper
from steempeg.ui.player.fullscreen import FullscreenEventFilter
from steempeg.ui.player.controls.audio import VolumeControlWidget
from steempeg.ui.player.controls.speed import SpeedControlWidget
from steempeg.ui.player.controls.timeline import CustomTimelineWidget
from steempeg.ui.library.filters import FilterMenu
from steempeg.ui.updater_mixin import UpdaterMixin
from steempeg.ui.settings.controller import SettingsMixin
from steempeg.ui.render_controller import RenderMixin, RenderSettingsInputFilter
from steempeg.render.queue import RenderQueue
from steempeg.ui.library.controller import LibraryMixin
from steempeg.ui.library.rendered_library import RenderedLibraryMixin
from steempeg.ui.player.controller import PlayerMixin
from steempeg.ui.lifecycle import LifecycleMixin
from steempeg.ui.splitter_rules import SplitterRulesMixin
from steempeg.ui.hide_watcher import HideWatcher
from steempeg.ui.widgets.combo_chrome import (
    apply_dark_combo_popup,
    compact_combo_stylesheet,
    install_wide_contents_combo_popup,
    settings_panel_stylesheet,
)




import logging


if paths.is_frozen_build():
    _base_dir = os.path.dirname(sys.executable)
else:
    _base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_bin_dir = os.path.join(_base_dir, "bin")
os.environ["PATH"] = _bin_dir + os.pathsep + _base_dir + os.pathsep + os.environ["PATH"]

# Must run before ``import mpv``: ctypes.find_library ignores PATH on Linux.
from steempeg.infra.libmpv_bootstrap import bootstrap_libmpv

bootstrap_libmpv()

import mpv

from PySide6.QtCore import Qt, QTimer, QSize, QObject
from PySide6.QtWidgets import QApplication, QMessageBox, QVBoxLayout, QWidget
from PySide6.QtWidgets import QHeaderView, QAbstractItemView
from PySide6.QtGui import QIcon

from steempeg.ui.widgets import (
    AnimatedRenderBar,
    ElidedLabel,
    FilterPillButton,
    SearchPillButton,
    TagsPillButton,
)

from steempeg.ui.shell_helpers import (
    _PLAYBACK_BUTTONS_QSS,
    _PLAYER_SLIDER_QSS,
    _is_enabled_setting,
    _launch_splash_progress,
    _seal_offscreen,
    _splash_keepalive,
    _unseal_offscreen,
    get_resource_path,
)


def _force_native_window_icon(widget, ico_path):
    """Push the .ico onto the realized HWND via WM_SETICON (+ class icons).

    Qt's setWindowIcon is not always enough on first launch: Windows caches the
    taskbar button icon per AppUserModelID, and on a cold cache the button shows
    the generic icon until a later run warms it up (the "icon only appears on the
    2nd/3rd launch" bug). Re-applying the icon directly to the native window after
    it is shown populates that cache immediately, on the very first launch.

    Dev launches under ``python.exe`` are worse: a later FRAMECHANGED (frameless
    chrome) makes Explorer fall back to the host process icon (blank document).
    Setting both WM_SETICON and the window-class HICON after chrome settle fixes it.
    """
    if os.name != 'nt' or not ico_path or not os.path.exists(ico_path):
        return
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SendMessageW.restype = ctypes.c_void_p
        user32.SendMessageW.argtypes = [
            wintypes.HWND, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p,
        ]

        WM_SETICON = 0x0080
        ICON_SMALL, ICON_BIG = 0, 1
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        GCLP_HICON = -14
        GCLP_HICONSM = -34

        hwnd = int(widget.winId())
        # Prefer exact sizes; fall back to the ico's default face if LoadImage fails.
        big = user32.LoadImageW(None, ico_path, IMAGE_ICON, 256, 256, LR_LOADFROMFILE)
        if not big:
            big = user32.LoadImageW(None, ico_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
        small = user32.LoadImageW(None, ico_path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        if not small:
            small = big
        if big:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
        if small:
            user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small)
        # Class icons survive FRAMECHANGED better than per-window WM_SETICON alone
        # when the process is still python.exe / pythonw.exe.
        set_class = getattr(user32, "SetClassLongPtrW", None) or getattr(
            user32, "SetClassLongW", None
        )
        if set_class is not None:
            if big:
                set_class(hwnd, GCLP_HICON, big)
            if small:
                set_class(hwnd, GCLP_HICONSM, small)
    except Exception:
        pass


def get_save_directory():
    return paths.get_save_directory()





    







from steempeg.ui.shell_layout_and_density import ShellLayoutDensityMixin
from steempeg.ui.shell_library_builder import build_library_shell
from steempeg.ui.shell_player_builder import build_player_and_render_shell
from steempeg.ui.shell_theme_and_header import (
    ShellThemeHeaderMixin,
    _ClipInfoBannerWidget,
)


class SteempegApp(
    ShellThemeHeaderMixin,
    ShellLayoutDensityMixin,
    RenderedLibraryMixin,
    LifecycleMixin,
    SplitterRulesMixin,
    PlayerMixin,
    LibraryMixin,
    RenderMixin,
    SettingsMixin,
    UpdaterMixin,
    QObject,
):
    def __init__(self):
        # 1. LOADING THE INTERFACE
        super().__init__()
        _launch_splash_progress(8, "Building window…")

        self.ui = MainWindow(app_host=self)
        from steempeg.ui.startup_metrics import StartupMeasurement

        self._startup_measurement = StartupMeasurement(self, _STARTUP_ENTRY)
        # Splash is already on screen. winId() / mpv / frame changes must not
        # map this shell beside it — the caption would be «Steempeg» again.
        self.ui.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.ui.hide()
        _launch_splash_progress(22, "Window ready…")
        self._install_animated_render_bar()

        # Chrome color theme (built-in default until saved settings load at startup).
        from steempeg.ui import design_tokens as _tok_boot
        from steempeg.ui.ui_theme import DEFAULT_UI_THEME

        self._chrome_theme = _tok_boot.DEFAULT_CHROME_THEME
        self._ui_theme = DEFAULT_UI_THEME
        self._ui_theme_applied = False

        from PySide6.QtGui import QColor, QPalette
        self.ui.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        dark = QColor(self._current_app_bg())
        palette = self.ui.palette()
        palette.setColor(QPalette.ColorRole.Window, dark)
        self.ui.setPalette(palette)
        self.ui.setAutoFillBackground(True)

        self.ui.setStyleSheet(self._shell_stylesheet(self._current_app_bg()))
        
        # Custom SteempegTitleBar shows the visible label; the native window title
        # still feeds the taskbar hover / Alt-Tab tooltip, so give it the app name.
        self.ui.setWindowTitle(f"Steempeg v{APP_VERSION_STR}")
        
        # Setting the application icon
        from steempeg.ui.icon_utils import app_window_icon

        _win_icon = app_window_icon()
        if not _win_icon.isNull():
            self.ui.setWindowIcon(_win_icon)

        # 2. DATABASE AND VARIABLES
        # Steam bitrate dictionary in megabits (Mbps) for different resolutions
        self.steam_bitrate_presets = {
            "Ultra": {"4320p": 120, "2160p": 50, "1440p": 32, "1080p": 24, "720p": 12, "480p": 6, "360p": 3, "260p": 1.5, "144p": 0.5},
            "High": {"4320p": 90, "2160p": 38, "1440p": 22, "1080p": 12, "720p": 7.5, "480p": 4, "360p": 2, "260p": 1.0, "144p": 0.3},
            "Medium": {"4320p": 60, "2160p": 28.5, "1440p": 16.5, "1080p": 9, "720p": 5.6, "480p": 2.5, "360p": 1.2, "260p": 0.6, "144p": 0.2},
            "Low": {"4320p": 40, "2160p": 19, "1440p": 11, "1080p": 6, "720p": 3.75, "480p": 1.5, "360p": 0.8, "260p": 0.4, "144p": 0.1}
        }

        self.game_names_cache = {} # Cache for game names to avoid spamming the Steam API
        self.game_icons_cache = {} # Cache for downloaded Steam images
        self.clips_folder = ""
        self.clips_folders = []
        
        # --- Export destination (default rendered_videos; Main Settings may override) ---
        from steempeg.ui.settings_prefs import apply_export_folder, default_export_dir

        _default_export = default_export_dir()
        self.custom_destination = _default_export
        # The button keeps a static "Save as…" label; the full path lives in the Output line.
            
        self.current_orig_bitrate = 0 # Bitrate of the selected original clip
        self.current_clip_duration_sec = 0
        self.render_queue = RenderQueue()
        self._selected_queue_job_id = None
        self._last_queue_job_id_by_clip = {}
        self._loading_queue_job = False
        self._queue_batch_active = False
        self._queue_scheme_deferred = False
        self._queue_resume_job_id = None
        # Library card preview while queue mode is on — header/dash follow the
        # playing clip instead of Ready job #1 until a queue card is activated.
        self._queue_library_preview_diversion = False
        self.render_thread = None
        self._preview_clip_path = None
        # Last successful export clip — Completed plaque in normal / deferred mode
        # (single Start Render never inserts a COMPLETED job into render_queue).
        self._completed_plaque_clip_path = None
        self._clip_session_memory = {}

        
        # Export quality ladder (Divine 4K / Goddess 8K+); rebuilt per clip when taller.
        from steempeg.render.quality_presets import build_quality_presets

        self.all_qualities = build_quality_presets()

        self.set_status("Ready")

        self.cache_dir = os.path.join(get_save_directory(), "cache")
        self.logs_dir = os.path.join(get_save_directory(), "logs")
        self.screenshots_dir = os.path.join(get_save_directory(), "Screenshots")

        from steempeg.core.library_tags import LibraryTagStore

        self.tag_store = LibraryTagStore(os.path.join(self.cache_dir, "library_tags.json"))

        if not os.path.exists(self.screenshots_dir):
            os.makedirs(self.screenshots_dir)

        if not os.path.exists(self.logs_dir):
            os.makedirs(self.logs_dir)

        self._session_ts = session_timestamp()
        # Load prefs early so log level / date / FFmpeg apply from the first line.
        early_settings = {}
        try:
            early_path = os.path.join(self.cache_dir, "settings.json")
            if os.path.isfile(early_path):
                from steempeg.infra import cache as _cache

                early_settings = _cache.read_json(early_path) or {}
        except Exception:
            early_settings = {}
        try:
            from steempeg.ui.settings_prefs import (
                configure_runtime_prefs,
                load_app_log_level,
                load_media_cache_limit_gb,
                load_mpv_log_level,
                resolve_screenshots_folder,
            )

            app_level = load_app_log_level(early_settings)
            mpv_level = load_mpv_log_level(early_settings)
        except Exception:
            app_level = "debug"
            mpv_level = "info"
            configure_runtime_prefs = None  # type: ignore
            load_media_cache_limit_gb = None  # type: ignore
            resolve_screenshots_folder = None  # type: ignore

        self.current_log_file = setup_logging(
            self.logs_dir, APP_VERSION_STR, self._session_ts, level=app_level
        )
        _launch_splash_progress(32, "Loading preferences…")
        self.current_mpv_log_file = setup_media_logging(
            self.logs_dir, APP_VERSION_STR, self._session_ts, level=mpv_level
        )
        prune_old_logs(
            self.logs_dir,
            keep_paths=(self.current_log_file, self.current_mpv_log_file),
            max_files=40,
        )
        if configure_runtime_prefs is not None:
            try:
                configure_runtime_prefs(early_settings)
            except Exception:
                logging.exception("configure_runtime_prefs failed")
        logging.info("Logs dir: %s", self.logs_dir)
        logging.info("Cache dir: %s", self.cache_dir)
        scale_status = getattr(QApplication.instance(), "native_interface_scale_status", None)
        if scale_status:
            if "disabled" in scale_status.lower():
                logging.warning("%s", scale_status)
            else:
                logging.info("%s", scale_status)
        try:
            from steempeg.infra.installed_version import sync_installed_display_version

            sync_installed_display_version()
        except Exception:
            logging.debug("Installed version sync failed", exc_info=True)

        if not os.path.exists(self.cache_dir):
            os.makedirs(self.cache_dir) # Create a cache folder if it doesn't exist

        if load_media_cache_limit_gb is not None:
            try:
                from steempeg.infra.media_cache import prune_media_cache

                prune_media_cache(
                    self.cache_dir, load_media_cache_limit_gb(early_settings)
                )
            except Exception:
                logging.exception("media cache prune at startup failed")

        if resolve_screenshots_folder is not None:
            try:
                self.screenshots_dir = resolve_screenshots_folder(early_settings)
            except Exception:
                pass
        if not os.path.exists(self.screenshots_dir):
            os.makedirs(self.screenshots_dir)

        self.json_cache_path = os.path.join(self.cache_dir, "games.json")
        self.game_names_cache = self.load_json_cache() # JSON
        self.game_icons_cache = {} # This is where we store downloaded images in memory
        try:
            from steempeg.ui.icon_shape import load_icon_shape_from_settings
            from steempeg.ui.clip_card_style import (
                KEY_CLIP_CARD_STYLE,
                KEY_CLIP_CARD_STYLE_REV,
                load_clip_card_style_from_settings,
                migrate_clip_card_style_in_settings,
            )
            from steempeg.ui.player_header_layout import load_header_layout_from_settings
            from steempeg.ui.player_layout import load_player_layout_from_settings
            from steempeg.ui.player_outline import load_player_outline_from_settings
            from steempeg.ui.player_header_size import (
                KEY_PLAYER_HEADER_SIZE,
                KEY_PLAYER_HEADER_SIZE_REV,
                load_player_header_size_from_settings,
                migrate_player_header_size_in_settings,
            )
            from steempeg.ui.timeline_strip_size import (
                KEY_TIMELINE_STRIP_SIZE,
                KEY_TIMELINE_STRIP_SIZE_REV,
                load_timeline_strip_size_from_settings,
                migrate_timeline_strip_size_in_settings,
            )
            from steempeg.ui.player_boost import load_player_boost_from_settings

            _settings0 = self.load_user_settings() or {}
            load_icon_shape_from_settings(_settings0)
            if migrate_clip_card_style_in_settings(_settings0):
                if KEY_CLIP_CARD_STYLE in _settings0:
                    self.save_user_settings(
                        KEY_CLIP_CARD_STYLE, _settings0[KEY_CLIP_CARD_STYLE]
                    )
                self.save_user_settings(
                    KEY_CLIP_CARD_STYLE_REV, _settings0[KEY_CLIP_CARD_STYLE_REV]
                )
            load_clip_card_style_from_settings(_settings0)
            load_header_layout_from_settings(_settings0)
            load_player_layout_from_settings(_settings0)
            load_player_outline_from_settings(_settings0)
            if migrate_player_header_size_in_settings(_settings0):
                if KEY_PLAYER_HEADER_SIZE in _settings0:
                    self.save_user_settings(
                        KEY_PLAYER_HEADER_SIZE, _settings0[KEY_PLAYER_HEADER_SIZE]
                    )
                self.save_user_settings(
                    KEY_PLAYER_HEADER_SIZE_REV,
                    _settings0[KEY_PLAYER_HEADER_SIZE_REV],
                )
            load_player_header_size_from_settings(_settings0)
            if migrate_timeline_strip_size_in_settings(_settings0):
                if KEY_TIMELINE_STRIP_SIZE in _settings0:
                    self.save_user_settings(
                        KEY_TIMELINE_STRIP_SIZE, _settings0[KEY_TIMELINE_STRIP_SIZE]
                    )
                self.save_user_settings(
                    KEY_TIMELINE_STRIP_SIZE_REV,
                    _settings0[KEY_TIMELINE_STRIP_SIZE_REV],
                )
            load_timeline_strip_size_from_settings(_settings0)
            load_player_boost_from_settings(_settings0)
            from steempeg.ui.settings_prefs import (
                load_clip_card_hover_preview,
                load_desktop_shell_tools_in_title_bar,
                load_queue_hover,
                load_shell_side_layout,
            )

            load_shell_side_layout(_settings0)
            load_queue_hover(_settings0)
            load_clip_card_hover_preview(_settings0)
            load_desktop_shell_tools_in_title_bar(_settings0)
            from steempeg.ui.settings_prefs import (
                KEY_PERMANENT_EXPORT_FOLDER,
                apply_export_folder,
                resolve_permanent_export_folder,
                sync_export_folder_to_settings,
            )

            _export = resolve_permanent_export_folder(_settings0)
            apply_export_folder(self, _export, persist=False)
            # One-shot migrate: seed permanent_export_folder from resolved path.
            if KEY_PERMANENT_EXPORT_FOLDER not in _settings0:
                sync_export_folder_to_settings(self, _export)
        except Exception:
            pass
        if hasattr(self, "restore_salvage_verified_clips"):
            self.restore_salvage_verified_clips()

        # Apply saved UI font then theme (theme QSS reads FONT_APP).
        # UI font preference is Linux-only; Windows stays classic Segoe-first.
        try:
            from steempeg.ui.design_tokens import (
                KEY_UI_FONT,
                apply_ui_font_preference,
                ui_font_preference_supported,
            )

            if ui_font_preference_supported():
                apply_ui_font_preference(
                    self.load_user_settings().get(KEY_UI_FONT),
                    app=QApplication.instance(),
                )
            else:
                apply_ui_font_preference(app=QApplication.instance())
        except Exception:
            pass
        from steempeg.ui.ui_theme import KEY_UI_THEME, DEFAULT_UI_THEME, normalize_ui_theme

        from steempeg.ui.settings_prefs import resolve_steempeg_pro

        settings = self.load_user_settings()
        enabled = resolve_steempeg_pro(settings)
        if apply_pro_appearance(enabled, settings)[1]:
            from steempeg.ui.icon_utils import refresh_app_logos

            refresh_app_logos(self.ui)
        saved_ui = normalize_ui_theme(settings.get(KEY_UI_THEME, DEFAULT_UI_THEME))
        self.apply_ui_theme(saved_ui, persist=False)
        _launch_splash_progress(42, "Applying theme…")
        

        build_library_shell(self)
        build_player_and_render_shell(self)

        # --- INITIALIZING THE MPV VIDEO PLAYER ---
        mpv_log_path_str = self.current_mpv_log_file
        logging.info("MPV log: %s", mpv_log_path_str)

        # Clean up any junk, if present. A parentless sink is a «Steempeg»
        # window; this runs while the launch splash is on screen.
        old_video_layout = self.ui.video_container.layout()
        if old_video_layout is not None:
            layout_sink = QWidget(self.ui.video_container)
            layout_sink.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            layout_sink.hide()
            layout_sink.setLayout(old_video_layout)
            layout_sink.deleteLater()
            
        self.ui.video_container.setStyleSheet("background-color: transparent; border: none;")
        # UI file pins min height 280 — that makes the embed overflow when the
        # player column is crushed. Allow the surface to shrink with the layout.
        self.ui.video_container.setMinimumSize(0, 0)
        
        # We place our smart wrapper into the standard layout.
        layout = QVBoxLayout(self.ui.video_container)
        layout.setContentsMargins(0, 0, 0, 0)
        
        self.mpv_wrapper = MPVWrapper()
        self.mpv_wrapper.setMinimumSize(0, 0)
        from PySide6.QtWidgets import QSizePolicy as _QSizePolicy
        self.mpv_wrapper.setSizePolicy(
            _QSizePolicy.Policy.Expanding, _QSizePolicy.Policy.Expanding
        )
        layout.addWidget(self.mpv_wrapper)
        
        
        self.aspect_frame = self.mpv_wrapper.aspect_frame
        self.mpv_screen = self.mpv_wrapper.mpv_screen
        if hasattr(self, 'video_stack'):
            self.video_stack.currentChanged.connect(self._on_video_stack_page_changed)
            self._on_video_stack_page_changed()

        # Windows: create embedded mpv immediately.
        # Linux/Bazzite: do NOT create libmpv at startup — even vo=null still
        # loads scripts and, with QT xcb + NVIDIA, the window can hard-freeze
        # (black, unkillable). Player is created lazily on first play().
        self._linux_mpv_vo_attached = False
        self.current_mpv_log_file = mpv_log_path_str
        if sys.platform == "win32":
            from steempeg.ui.settings_prefs import (
                current_hwdec_preview,
                current_mpv_loglevel,
            )

            mpv_opts = {
                "panscan": 1.0,
                "keepaspect": "no",
                "keep_open": "yes",
                "log_handler": make_mpv_log_handler("MPV"),
                "loglevel": current_mpv_loglevel(),
                "wid": int(self.mpv_screen.winId()),
                "vo": "gpu",
                "hwdec": current_hwdec_preview(),
                "ao": "wasapi",
            }
            self.player = mpv.MPV(**mpv_opts)
            self._mpv_rubberband_player = self.player
            self._mpv_rubberband_active = False
            speed_control = getattr(self, "speed_control", None)
            if speed_control is not None and speed_control.slider.value() != 10:
                self.set_vlc_speed(speed_control.slider.value())
            # Embedded wid= HWND must not activate the shell when it eats input —
            # otherwise opening Explorer while a clip plays can leave Steempeg on top.
            try:
                from steempeg.infra.window_focus import mark_embed_noactivate

                mark_embed_noactivate(self.mpv_screen)
            except Exception:
                logging.debug("mpv embed noactivate failed", exc_info=True)
            self._init_preview_quality()
            self._apply_saved_preview_quality_to_player()
        else:
            self.player = None
            logging.info("Linux mpv: lazy create (no libmpv until first play)")
            self._init_preview_quality()
        self._install_mpv_geometry_hooks()

        # Log copy-paste-ready environment header off the UI thread (read Qt metrics here).
        try:
            _screen = QApplication.primaryScreen()
            if _screen is not None:
                _sg = _screen.geometry()
                _dpr = _screen.devicePixelRatio()
                _disp_summary = f"{_sg.width()}x{_sg.height()} @ {_dpr:.2f}x"
            else:
                _disp_summary = ""
            _qt_scale = os.environ.get("QT_SCALE_FACTOR", "").strip()
            if _qt_scale:
                _disp_summary = (
                    f"{_disp_summary} (QT_SCALE_FACTOR={_qt_scale})"
                    if _disp_summary
                    else f"QT_SCALE_FACTOR={_qt_scale}"
                )
            _mpv_ver = (
                self._client_info_mpv_version()
                if hasattr(self, "_client_info_mpv_version")
                else ""
            ) or ("Lazy (Linux)" if sys.platform.startswith("linux") else "")
            _shell_mode = "portable" if getattr(self, "_portable_shell", False) else "desktop"

            def _write_startup_env() -> None:
                log_startup_environment(
                    mpv_version=_mpv_ver,
                    display_summary=_disp_summary,
                    shell_mode=_shell_mode,
                )

            import threading

            threading.Thread(
                target=_write_startup_env,
                name="startup-env-log",
                daemon=True,
            ).start()
        except Exception:
            logging.debug("Could not schedule startup environment log", exc_info=True)

        # --- FULLSCREEN SYSTEM INITIALIZATION ---
        self.is_fullscreen = False
        
        # 1. Setup the 3-second sleep timer
        self.fs_timer = QTimer(self)
        self.fs_timer.setInterval(3000) # 3 seconds
        self.fs_timer.timeout.connect(self.sleep_fullscreen_controls)
        
        # 2. Install the Global Radar to catch mouse moves and ESC
        self.fs_filter = FullscreenEventFilter(self)
        self.fs_filter.install(QApplication.instance())
        self.install_video_surface_click_handler()
        
        # 3. Connect the Fullscreen button (make sure this name matches your Qt Designer button!)
        if hasattr(self.ui, 'btn_fullscreen'):
            self._apply_fullscreen_button_icon(
                fullscreen=bool(getattr(self, "is_fullscreen", False))
            )
            self.ui.btn_fullscreen.clicked.connect(self.toggle_fullscreen)


        # Button connections 
        if hasattr(self.ui, 'btn_play'):
            self.ui.btn_play.clicked.connect(self.toggle_play)
            self.ui.btn_skip_back.clicked.connect(self.skip_backward)
            self.ui.btn_skip_forward.clicked.connect(self.skip_forward)

        self.vlc_timer = QTimer(self.ui)
        self.vlc_timer.setInterval(16) # Update the interface every 200 milliseconds
        self.vlc_timer.timeout.connect(self.update_ui_from_vlc)
        self.vlc_timer.start() # Let it always work in the background



        

        if hasattr(self.ui, 'btn_logs'):
            self.setup_logs_menu()
        
        # Quality Preset: Standard ladder + Custom recipes (single handler).
        if hasattr(self.ui, 'combo_quality'):
            # Avoid duplicate connections if the earlier bind already attached.
            try:
                self.ui.combo_quality.currentTextChanged.disconnect(self.on_quality_mode_changed)
            except (TypeError, RuntimeError):
                pass
            try:
                self.ui.combo_quality.currentTextChanged.disconnect(self.update_bitrate_options)
            except (TypeError, RuntimeError):
                pass
        if hasattr(self.ui, 'btn_quality_original_help'):
            self.ui.btn_quality_original_help.setToolTip(
                "Original preset warning — click for details.\n"
                "Fast stream copy without re-encoding may produce wrong output duration "
                "if the Steam DASH chunks are slightly broken."
            )
            self.ui.btn_quality_original_help.clicked.connect(self.show_original_help_popup)
            self.init_original_help_state()
        if hasattr(self.ui, 'combo_bitrate'): self.ui.combo_bitrate.currentTextChanged.connect(self.update_final_setup)
        if hasattr(self.ui, 'combo_codec'):
            self.ui.combo_codec.currentTextChanged.connect(self._refresh_pro_encoding_controls)
            self.ui.combo_codec.currentTextChanged.connect(self.update_final_setup)
            self.ui.combo_codec.currentTextChanged.connect(self._mark_output_preset_custom)
            self.ui.combo_codec.currentTextChanged.connect(self.refresh_output_format_availability)
            self.ui.combo_codec.currentTextChanged.connect(self.refresh_encode_speed_options)
        if hasattr(self.ui, 'combo_fps'):
            self.ui.combo_fps.currentTextChanged.connect(self.update_final_setup)
            self.ui.combo_fps.currentTextChanged.connect(self.refresh_slider_if_needed)
            self.ui.combo_fps.currentTextChanged.connect(self.update_bitrate_options)
        if hasattr(self.ui, 'input_filename'): self.ui.input_filename.textChanged.connect(self._on_output_filename_changed)

        if hasattr(self.ui, 'combo_encoder'):
            self.ui.combo_encoder.currentTextChanged.connect(self._refresh_pro_encoding_controls)
            self.ui.combo_encoder.currentTextChanged.connect(self.update_final_setup)
            self.ui.combo_encoder.currentTextChanged.connect(self.refresh_encode_speed_options)
            self.ui.combo_encoder.currentTextChanged.connect(self._mark_output_preset_custom)
        if hasattr(self.ui, 'combo_encode_speed'):
            self.ui.combo_encode_speed.currentTextChanged.connect(self.update_final_setup)
            self.ui.combo_encode_speed.currentTextChanged.connect(self._mark_output_preset_custom)
        # Connect the pause and cancel buttons (they are initially disabled)
        if hasattr(self.ui, 'btn_cancel'):
            self.ui.btn_cancel.setEnabled(False)
            self.ui.btn_cancel.clicked.connect(self.cancel_render)
            
        if hasattr(self.ui, 'btn_pause'):
            self.ui.btn_pause.setEnabled(False)
            self.ui.btn_pause.clicked.connect(self.toggle_pause)

        # Hide the size slider and its text when the program starts
        if hasattr(self.ui, 'size_slider'):
            self.ui.size_slider.setVisible(False)
            self.ui.size_slider.valueChanged.connect(self.on_slider_moved)

        self._setup_custom_target_size()
        
        if hasattr(self.ui, 'check_audio_only'):
            self.ui.check_audio_only.toggled.connect(self._refresh_pro_encoding_controls)
            self.ui.check_audio_only.toggled.connect(self.on_audio_only_toggled)
        if hasattr(self.ui, 'check_mute_audio'):
            self.ui.check_mute_audio.toggled.connect(self.on_mute_audio_toggled)
        self.ui.check_smart_renderer.toggled.connect(lambda _: self._schedule_update_final_setup())
        self.ui.check_smart_renderer.toggled.connect(self._refresh_pro_encoding_controls)
        self.ui.check_reencode.toggled.connect(self.on_reencode_toggled)
        if hasattr(self.ui, 'combo_audio_format'):
            self.ui.combo_audio_format.currentTextChanged.connect(self.update_final_setup)
            self.ui.combo_audio_format.currentTextChanged.connect(self._mark_output_preset_custom)
            self.ui.combo_audio_format.currentTextChanged.connect(self.refresh_output_format_availability)
            self.ui.combo_audio_format.currentTextChanged.connect(self.refresh_slider_if_needed)
        if hasattr(self.ui, 'combo_audio_bitrate'):
            self.ui.combo_audio_bitrate.currentTextChanged.connect(self.update_final_setup)
            self.ui.combo_audio_bitrate.currentTextChanged.connect(self.refresh_slider_if_needed)
        if hasattr(self.ui, 'combo_container'):
            self.ui.combo_container.currentTextChanged.connect(self.update_final_setup)
            self.ui.combo_container.currentTextChanged.connect(self._mark_output_preset_custom)
            self.ui.combo_container.currentTextChanged.connect(self.refresh_output_format_availability)
        if hasattr(self.ui, 'combo_output_preset'):
            self.ui.combo_output_preset.currentTextChanged.connect(self.on_output_preset_changed)
    
        # 5. AUTOMATIC DATA LOADING AT PROGRAM START
        _launch_splash_progress(78, "Detecting hardware…")
        self.detect_gpu_and_set_encoder()
        
        # 1. Load saved library folder roots (migrates legacy last_clips_folder)
        _launch_splash_progress(88, "Loading library roots…")
        self._load_clips_folders_from_settings()

        # First launch only: auto-discover every Steam userdata/*/gamerecordings/clips.
        # If the user later clears the list, we do not re-scan until they ask.
        if self._should_auto_discover_steam_folders():
            discovered = self.auto_discover_steam_folders(save=True)
            if discovered:
                logging.info(
                    "Steam auto-discovery on first launch: %s folder(s)",
                    len(discovered),
                )
                # Fresh unpack / empty library: first Steam roots need Full
                # (ffprobe + meta). Later launches keep On launch → Progressive.
                self._force_full_startup_scan = True

        # Recording folders on other drives (old Steam recording locations, newly
        # attached disks) are picked up quietly once the window is up.
        QTimer.singleShot(6000, self.start_steam_recording_roots_watch)
        # Clips saved while Steempeg runs → «New clip» popup (Express render).
        QTimer.singleShot(4000, self.start_new_clip_watch)

        # Keep the folder-picker (+ button / label) in sync with whatever roots we
        # ended up with. Auto-detected paths never went through choose_folder(), so
        # _update_folder_picker_label must run here too.
        self._update_folder_picker_label()

        # Defer startup scans until the window geometry and library UI state are
        # restored. Starting background scans here caused:
        # - the library tab bar to "snap" when Rendered videos was restored
        # - the footer dashboard to resize while clips were being inserted
        # - cross-panel status updates (clips vs rendered) fighting each other
        self._start_startup_scans_pending = True
        # Keep splash at high % for the rest of __init__ — do NOT switch to
        # «Preparing workspace…» yet (that is the post-constructor hold handoff).
        try:
            from steempeg.ui.launch_splash import (
                launch_splash_keepalive,
                update_launch_splash,
            )

            update_launch_splash(96, "Finishing setup…")
            self._launch_splash_keepalive = launch_splash_keepalive
        except Exception:
            self._launch_splash_keepalive = None
            _launch_splash_progress(94, "Finishing setup…")

        def _splash_spin() -> None:
            fn = getattr(self, "_launch_splash_keepalive", None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass

        _splash_spin()
        if hasattr(self.ui, 'main_splitter'):
            from steempeg.ui.layout_defaults import (
                DEFAULT_MAIN_SPLITTER_SIZES,
                DEFAULT_MAIN_SPLITTER_SIZES_COMPACT,
                STEAM_DECK_WIDTH,
                is_compact_layout,
                left_panel_min_width,
            )

            # Prefer comfort sizes on big screens; Deck-class / low-PPI use compact.
            avail_w = self.ui.width() or STEAM_DECK_WIDTH
            default_sizes = (
                DEFAULT_MAIN_SPLITTER_SIZES_COMPACT
                if is_compact_layout(avail_w, widget=self.ui)
                else DEFAULT_MAIN_SPLITTER_SIZES
            )
            self.ui.main_splitter.setSizes(
                self.get_layout_setting("main_splitter_sizes", default_sizes)
            )
            self.ui.left_panel.setMinimumWidth(left_panel_min_width(avail_w, widget=self.ui))
            self._apply_responsive_layout_mins()

        _splash_spin()
        self._apply_dark_shell()
        self._refresh_ui_theme_surfaces()
        _splash_spin()

        # --- CUSTOM INPUTS: wire the overlay edit fields built by render_panel ---
        from PySide6.QtGui import QDoubleValidator, QIntValidator

        from steempeg.ui.icon_assets import warning_pixmap

        def _wire_custom(input_attr, warn_attr, validator, slot):
            edit = getattr(self.ui, input_attr, None)
            if edit is None:
                return
            warn = getattr(self.ui, warn_attr, None)
            setattr(self, input_attr, edit)
            setattr(self, warn_attr, warn)
            edit.setValidator(validator)
            edit.textChanged.connect(slot)
            if warn is not None:
                pix = warning_pixmap(16)
                if not pix.isNull():
                    warn.setPixmap(pix)
                if hasattr(self, 'instant_tooltip'):
                    warn.installEventFilter(self.instant_tooltip)

        _wire_custom('input_custom_fps', 'warn_fps', QIntValidator(1, 120), self.validate_custom_fps)
        _wire_custom('input_custom_vbitrate', 'warn_vbitrate', QDoubleValidator(0.1, 200.0, 2), self.validate_custom_vbitrate)
        _wire_custom('input_custom_abitrate', 'warn_abitrate', QIntValidator(1, 500), self.validate_custom_abitrate)
        _splash_spin()
    
        if hasattr(self, 'custom_timeline'):
                self.custom_timeline.setEnabled(False) # Disable clicks into empty space
                self.custom_timeline.set_duration(0)   # Reset time
                self.custom_timeline.force_jump(0)     # Position the playhead at 0
                self.custom_timeline.canvas.markers.clear()
                if hasattr(self.custom_timeline.canvas, "notify_markers_changed"):
                    self.custom_timeline.canvas.notify_markers_changed(animate=True)
                else:
                    self.custom_timeline.canvas.update()
                
        if hasattr(self.ui, 'label_time'):
            self.ui.label_time.setText("00:00 / 00:00")
        
        _splash_spin()
        QApplication.instance().applicationStateChanged.connect(self.hide_hud_on_minimize)
        QApplication.instance().applicationStateChanged.connect(
            self._on_app_state_stop_card_preview
        )


def main():
    import sys
    import os
    import argparse
    import traceback

    # Toast / protocol click: restore the running window and exit (no widgets).
    if sys.platform == "win32" and any(
        a == "--raise-existing" or str(a).startswith("steempeg:")
        for a in sys.argv[1:]
    ):
        from PySide6.QtCore import QCoreApplication
        from steempeg.infra.instance_bridge import (
            ask_running_instance_to_open_clip,
            ask_running_instance_to_show,
        )
        from steempeg.infra.os_notify import clip_path_from_toast_launch
        from steempeg.infra.window_focus import raise_steempeg_window

        _bridge_core = QCoreApplication(sys.argv)
        # The bridge also reaches a window hidden in the tray; Win32 raise only sees visible ones.
        clip_path = clip_path_from_toast_launch(sys.argv[1:])
        if clip_path and ask_running_instance_to_open_clip(clip_path):
            raise SystemExit(0)
        if ask_running_instance_to_show():
            raise SystemExit(0)
        raise SystemExit(0 if raise_steempeg_window() else 1)

    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import QTimer
    
    if sys.platform == "win32":
        os.environ.setdefault("QT_MEDIA_BACKEND", "windows")
    

    parser = argparse.ArgumentParser()
    parser.add_argument('--updated-from', type=str, default="")
    parser.add_argument('--backup-folder', type=str, default="")
    parser.add_argument('--update-handler', action='store_true')
    parser.add_argument('--job', type=str, default="")
    parser.add_argument('--background', action='store_true')
    parser.add_argument(
        "--experimental-native-scale", action="store_true",
        help="Try whole-window live Qt DPI scaling on supported builds for this session",
    )
    args, _unknown = parser.parse_known_args()

    from steempeg.infra.tls_ca import ensure_tls_ca_bundle

    ensure_tls_ca_bundle()

    if args.update_handler:
        from steempeg.update_handler import run_update_handler
        sys.exit(run_update_handler(args.job))


    if sys.platform == "win32":
        try:
            import ctypes
            # MUST stay constant across versions. A version-specific AppUserModelID makes
            # Windows treat every update as a brand-new app with no cached icon, so the
            # taskbar falls back to the generic icon until the cache catches up — this was
            # the long-standing "icon disappears after update" bug.
            myappid = 'Steempeg.SteempegApp'
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        except Exception:
            pass
        # Start Menu .lnk with logo.ico + same AUMID — required for taskbar icon when
        # launched via python.exe / Code Runner (otherwise Explorer shows blank file).
        try:
            from steempeg.infra.os_notify import ensure_steempeg_aumid_shortcut

            ensure_steempeg_aumid_shortcut(force=True)
        except Exception:
            pass
        # Detach the black cmd.exe host when launched via python.exe / Code Runner.
        # Logs still go to files. Keep a console with STEEMPEG_KEEP_CONSOLE=1.
        if os.environ.get("STEEMPEG_KEEP_CONSOLE", "0") != "1":
            try:
                import ctypes

                if ctypes.windll.kernel32.FreeConsole():
                    # After FreeConsole, any print/logging to the old stdio can make
                    # the CRT AllocConsole a fresh black window (often two flashes
                    # around the first portable paint). Park stdio on the null device.
                    _devnull = open(os.devnull, "w", encoding="utf-8", errors="ignore")
                    sys.stdout = _devnull
                    sys.stderr = _devnull
            except Exception:
                pass

    # Linux: default to xcb (XWayland). libmpv wid= embed needs an X11 window;
    # plain Wayland often maps the shell then stalls (this packaged freeze).
    # Override: STEEMPEG_QT_PLATFORM=wayland|xcb
    #
    # Do NOT auto-enable STEEMPEG_SOFT_GL / llvmpipe — that software-renders the
    # whole 1440p shell on CPU and melts the machine. Optional escape hatch only:
    #   STEEMPEG_SOFT_GL=1
    # NVIDIA + XWayland: disable Qt's GLX integration so widgets stay on the
    # cheap raster path (avoids the hard-freeze without llvmpipe).
    if sys.platform != "win32":
        forced = (os.environ.get("STEEMPEG_QT_PLATFORM") or "").strip()
        if forced:
            os.environ["QT_QPA_PLATFORM"] = forced
        else:
            os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
        from steempeg.infra.linux_gpu import linux_has_nvidia_proprietary

        if (
            linux_has_nvidia_proprietary()
            and os.environ.get("QT_QPA_PLATFORM", "").startswith("xcb")
            and "QT_XCB_GL_INTEGRATION" not in os.environ
        ):
            os.environ["QT_XCB_GL_INTEGRATION"] = "none"
        if os.environ.get("STEEMPEG_SOFT_GL", "0") == "1":
            os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
            os.environ.setdefault("GALLIUM_DRIVER", "llvmpipe")
            os.environ.setdefault("QT_OPENGL", "software")
        from steempeg.infra.linux_desktop import prepare_linux_qt_environment

        prepare_linux_qt_environment()

    from PySide6.QtCore import Qt as _Qt

    if sys.platform != "win32" and os.environ.get("STEEMPEG_SOFT_GL", "0") == "1":
        try:
            QApplication.setAttribute(_Qt.ApplicationAttribute.AA_UseSoftwareOpenGL, True)
        except Exception:
            pass

    if sys.platform.startswith("linux") and os.environ.get("STEEMPEG_PACK_ROOT"):
        # The portable GLib can crash when Qt delegates file icons or dialogs to host GTK.
        os.environ["QT_QPA_PLATFORMTHEME"] = "generic"
        QApplication.setAttribute(_Qt.ApplicationAttribute.AA_DontUseNativeDialogs)

    from steempeg.infra.cache import read_json
    from steempeg.ui.settings_prefs import (
        INTERFACE_SCALE_LABELS, KEY_INTERFACE_SCALE,
        load_live_interface_scale,
        normalize_interface_scale, qt_interface_scale,
    )

    settings = read_json(os.path.join(get_save_directory(), "cache", "settings.json"))
    if not isinstance(settings, dict):
        settings = {}
    from steempeg.core.library_image_quality import KEY_LIBRARY_IMAGE_QUALITY, set_library_image_quality

    set_library_image_quality(settings.get(KEY_LIBRARY_IMAGE_QUALITY))
    startup_scale = normalize_interface_scale(settings.get(KEY_INTERFACE_SCALE))
    with qt_interface_scale(startup_scale):
        app = QApplication(sys.argv)
    app.startup_interface_scale_percent = startup_scale or 100
    scale_steps = tuple(value for value, _ in INTERFACE_SCALE_LABELS if value)
    if sys.platform == "linux":
        app.native_scale_for_session = args.experimental_native_scale
    if sys.platform in ("win32", "linux"):
        from steempeg.ui.windows_native_scale import install_native_scale

        app.native_interface_scale = install_native_scale(app, startup_scale, scale_steps)
    scale_controller = getattr(app, "native_interface_scale", None)
    if scale_controller is not None:
        # Null in older settings uses the default. Only an explicit false disables it.
        enabled = args.experimental_native_scale or load_live_interface_scale(settings)
        scale_controller.set_shortcuts_enabled(enabled)
    app.setApplicationName("Steempeg")
    app.setApplicationDisplayName("Steempeg")
    from steempeg.ui.popup_dismiss import install_popup_opener_dismiss

    install_popup_opener_dismiss(app)
    if sys.platform != "win32":
        from steempeg.infra.linux_desktop import apply_linux_qt_app, install_linux_desktop_entry

        apply_linux_qt_app(app)
        install_linux_desktop_entry()
    try:
        from steempeg.ui.design_tokens import apply_app_tooltip_style

        apply_app_tooltip_style(app)
    except Exception:
        pass
    if sys.platform != "win32" and os.environ.get("STEEMPEG_KEEP_CONSOLE", "0") == "1":
        print(f"[steempeg] Qt platform={app.platformName()!r}", flush=True)

    # Linux: UI + color-emoji stack (Auto/Selawik/System via apply_ui_font_preference).
    # Windows: classic Segoe-first only — ui_font preference is ignored.
    try:
        from steempeg.ui.design_tokens import apply_ui_font_preference

        apply_ui_font_preference(app=app)
    except Exception:
        pass

    from steempeg.infra.single_instance import try_acquire_instance_lock
    from steempeg.ui.already_running_dialog import AlreadyRunningDialog

    _instance_lock, _got_lock = try_acquire_instance_lock()
    if not _got_lock:
        from steempeg.infra.instance_bridge import ask_running_instance_to_show

        if args.background or ask_running_instance_to_show():
            sys.exit(0)
        dlg = AlreadyRunningDialog()
        dlg.exec()
        if not dlg.run_anyway:
            sys.exit(0)
        # Second instance: do not hold a lock (primary keeps it).
        _instance_lock = None

    # Listen right away: a second launch during the slow window build must reach
    # this instance instead of seeing "already running" with nobody answering.
    _instance_bridge = None
    if _got_lock:
        from steempeg.infra.instance_bridge import InstanceBridge

        _instance_bridge = InstanceBridge()
        _instance_bridge.listen()

    from steempeg.ui.icon_utils import app_window_icon
    from steempeg.ui.settings_prefs import resolve_steempeg_pro
    from steempeg.ui.settings_prefs import load_hide_kofi

    apply_pro_appearance(resolve_steempeg_pro(settings), settings)

    _app_icon = app_window_icon()
    icon_path = themed_asset_path("logo.ico" if sys.platform == "win32" else "logo.png")
    if not os.path.isfile(icon_path):
        icon_path = themed_asset_path("logo.png")
    if not _app_icon.isNull():
        app.setWindowIcon(_app_icon)

    from PySide6.QtWidgets import QDialog
    from steempeg.ui.shell_chooser import (
        ShellChooserDialog,
        UI_SHELL_PORTABLE,
        resolve_startup_ui_shell,
        save_ui_shell,
    )

    # Steam Deck: Portable by default (no chooser). Else ask unless "Don't ask again".
    ui_shell = resolve_startup_ui_shell()
    if ui_shell is None and args.background:
        from steempeg.ui.shell_chooser import UI_SHELL_DESKTOP, load_ui_shell

        ui_shell = load_ui_shell() or UI_SHELL_DESKTOP
    if ui_shell is None:
        chooser = ShellChooserDialog()
        if chooser.exec() != QDialog.DialogCode.Accepted or not chooser.chosen_shell:
            sys.exit(0)
        ui_shell = chooser.chosen_shell
        # Cards use PointingHand — without a resync the hand sticks on the
        # whole portable/desktop shell until the mouse moves (or About closes).
        from steempeg.ui.window_chrome import force_app_cursor_resync

        force_app_cursor_resync()
        QTimer.singleShot(0, force_app_cursor_resync)
    else:
        save_ui_shell(ui_shell)

    if not args.background:
        try:
            from steempeg.ui.launch_splash import show_launch_splash

            show_launch_splash(hide_kofi=load_hide_kofi(settings))
            _launch_splash_progress(4, "Starting Steempeg…")
        except Exception:
            logging.debug("Launch splash failed to open", exc_info=True)

    try:
        window = SteempegApp()
        if getattr(app, "native_interface_scale", None) is not None:
            controller = app.native_interface_scale
            controller.changed.connect(window._apply_native_scale_layout)
            if app.platformName() == "xcb":
                controller.hold_video_for_scale = lambda: window.mpv_wrapper.hold_frame_for_live_scale(
                    window.player
                )
        # Keep the lock alive for the process lifetime (prevent GC unlock).
        window._instance_lock = _instance_lock
        window._ui_shell = ui_shell
        window.install_tray(background_launch=args.background)
        if _instance_bridge is not None:
            window._instance_bridge = _instance_bridge
            _instance_bridge.show_requested.connect(window.bring_main_window_forward)
            _instance_bridge.open_clip_requested.connect(window.open_clip_from_os_toast)
            if _instance_bridge.show_was_requested:
                QTimer.singleShot(0, window.bring_main_window_forward)
            pending_clip = _instance_bridge.pending_open_clip
            if pending_clip:
                QTimer.singleShot(
                    0, lambda path=pending_clip: window.open_clip_from_os_toast(path)
                )
        _splash_keepalive()
        
        if getattr(window, 'ui', None) is None:
            QMessageBox.critical(None, "Interface Error", "Failed to build the main window!")
            sys.exit(1)
            
        from PySide6.QtCore import Qt
        if sys.platform == "win32":
            # Flags and the native HWND wait until the splash has closed.
            # Building them here, while the card still says Finishing setup,
            # maps empty bordered frames (Win11 draws the outline, the interior
            # is still unpainted) that appear and vanish beside the splash.
            # NonModal: QDialog defaults must not keep the shell above other apps.
            window.ui.setWindowModality(Qt.WindowModality.NonModal)
        else:
            # Frameless QWidget + SteempegTitleBar (drag via startSystemMove).
            # Skip setModal — MainWindow is QWidget on Linux, not QDialog.
            window.ui.setWindowModality(Qt.WindowModality.NonModal)
            window.ui.setWindowFlags(
                Qt.WindowType.Window
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowMinimizeButtonHint
                | Qt.WindowType.WindowMaximizeButtonHint
                | Qt.WindowType.WindowCloseButtonHint
            )

        # Pre-size to the screen work area BEFORE showing.
        window._apply_dark_shell()
        _splash_keepalive()
        from steempeg.ui.layout_defaults import desktop_shell_minimum_size

        _screen = app.primaryScreen()
        if _screen is not None:
            _avail = _screen.availableGeometry()
            # ≥1K / 2K desktop: floor at densify-start (1520×960). Sub-FHD /
            # portable: Deck floor (1280×800), clamped to the work area.
            _min_w, _min_h = desktop_shell_minimum_size(
                _avail,
                screen=_screen,
                portable=(ui_shell == UI_SHELL_PORTABLE),
            )
            window.ui.setMinimumSize(_min_w, _min_h)
            # Match the work area immediately so the first paint is never an
            # inset "half screen" that then jumps after showMaximized settles.
            window.ui.setGeometry(_avail)
            # __init__ applied Deck/compact density while the HWND was still
            # tiny. Restyle for the real width BEFORE the first show — otherwise
            # the first paint is a shrunk UI on a fullscreen window, and a brief
            # UI stall freezes that frame as "(Not Responding)".
            window._ui_density = None
            window._density_resize_defer_ms = 0
            window._apply_startup_splitter_sizes()
            logging.info(
                "Primary screen %r avail=%sx%s min=%sx%s",
                _screen.name(),
                _avail.width(),
                _avail.height(),
                _min_w,
                _min_h,
            )
            try:
                from steempeg.ui.screen_metrics import describe_screen

                logging.info("Display metrics: %s", describe_screen(screen=_screen))
            except Exception:
                logging.exception("Display metrics: failed to read PPI")
        else:
            from steempeg.ui.layout_defaults import (
                TARGET_MIN_WINDOW_HEIGHT,
                TARGET_MIN_WINDOW_WIDTH,
            )

            window.ui.setMinimumSize(TARGET_MIN_WINDOW_WIDTH, TARGET_MIN_WINDOW_HEIGHT)

        # Portable: enter theatre BEFORE the first paint so desktop chrome never flashes.
        if ui_shell == UI_SHELL_PORTABLE:
            window.apply_portable_theatre_shell()
        _splash_keepalive()

        # Handoff order (do not reshuffle — black HWND / Not Responding):
        # 1) settle veil on the still-HIDDEN shell
        # 2) density + library restore + Progressive kick WHILE HIDDEN, splash up
        # 3) splash 100% Preparing spin, then close splash
        # 4) showMaximized under the veil (never map during sync — that was the
        #    multi-second black "Steempeg is not responding" window)
        # Never show the main window under a still-open splash (gray Preparing
        # bleeding through the translucent card).
        from steempeg.ui.startup_settle import (
            begin_startup_settle,
            kick_startup_settle_after_show,
        )
        from steempeg.ui.startup_trace import startup_trace, startup_trace_reset

        # Never show the opaque «Preparing workspace…» veil — it stuck for
        # seconds whenever Progressive / Rendered / Screenshots kept the UI
        # busy, and covered tab switches. Settle pass still runs without a
        # cover (density / splitters only).
        startup_trace_reset()
        begin_startup_settle(window, use_veil=False)
        # Final splash stage BEFORE heavy restore so the spinner stays on
        # «Opening Steempeg…» at 100% (not stuck on Loading library / reverse %).
        try:
            from steempeg.ui.launch_splash import launch_splash_begin_preparing

            launch_splash_begin_preparing(status="Opening Steempeg…")
        except Exception:
            pass
        startup_trace("sync_startup_layout:begin")
        window._sync_startup_layout()
        startup_trace("sync_startup_layout:end")

        try:
            from steempeg.ui.launch_splash import finish_launch_splash

            finish_launch_splash(status="Ready")
        except Exception:
            logging.debug("Launch splash close failed", exc_info=True)

        def _reveal_main_window():
            """Maps the main window for the first time (startup, or first tray Open after --background)."""
            # Splash closed — map the shell under the already-installed settle veil.
            try:
                from PySide6.QtCore import QEventLoop

                QApplication.processEvents(
                    QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 50
                )
            except Exception:
                QApplication.processEvents()

            # Shell was sealed in __init__ so startup could not map a second
            # «Steempeg» window beside the splash. Windows flags and the native
            # frame are applied only now, still sealed, then the seal drops
            # for the first real ShowWindow. Doing that earlier flashed empty
            # bordered frames over «Finishing setup…».
            if sys.platform == "win32":
                from steempeg.ui.window_chrome import (
                    enable_frameless,
                    set_window_transitions,
                )

                window.ui.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                window.ui.hide()
                window.ui.setWindowFlags(
                    Qt.WindowType.Window
                    | Qt.WindowType.WindowSystemMenuHint
                    | Qt.WindowType.WindowMinimizeButtonHint
                    | Qt.WindowType.WindowMaximizeButtonHint
                    | Qt.WindowType.WindowCloseButtonHint
                )
                window.ui.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                window.ui.hide()
                _reveal_screen = app.primaryScreen()
                if _reveal_screen is not None:
                    window.ui.setGeometry(_reveal_screen.availableGeometry())
                enable_frameless(window.ui)
                set_window_transitions(window.ui, False)
                if _reveal_screen is not None:
                    from steempeg.ui.portable_splitter_reveal import (
                        seed_startup_main_split,
                    )

                    seed_startup_main_split(
                        window, int(_reveal_screen.availableGeometry().width())
                    )
                _force_native_window_icon(window.ui, icon_path)
                QTimer.singleShot(
                    700, lambda: set_window_transitions(window.ui, True)
                )
            if sys.platform == "win32":
                # Maximize on the *first* show. Showing the inset normal state first
                # and maximizing right after gives Windows no state change to record,
                # so the first green-button restore snaps with no DWM transition —
                # every later toggle animates because that first one seeded it.
                #
                # Pre-size above still fills the work area (density / first paint).
                # That would also become Qt/Windows normalGeometry — Restore would
                # stay ~fullscreen. Seed rcNormalPosition to the stock restore size
                # before showMaximized so the green button shrinks to ~1400×900.
                from steempeg.ui.layout_defaults import stock_restore_geometry
                from steempeg.ui.window_chrome import seed_windows_restore_geometry

                _screen = app.primaryScreen()
                if _screen is not None:
                    seed_windows_restore_geometry(
                        window.ui, stock_restore_geometry(_screen.availableGeometry())
                    )
                window.ui.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
                window.ui.showMaximized()
            else:
                # Linux/XWayland+NVIDIA: never call showMaximized (hard-freeze).
                # Seed a restore size so the first fake-unmaximize is not "still full".
                from steempeg.ui.layout_defaults import stock_restore_geometry

                _screen = app.primaryScreen()
                if _screen is not None:
                    window.ui._linux_restore_geometry = stock_restore_geometry(
                        _screen.availableGeometry()
                    )
                    from steempeg.ui.portable_splitter_reveal import (
                        seed_startup_main_split,
                    )

                    seed_startup_main_split(
                        window, int(_screen.availableGeometry().width())
                    )
                window.ui.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
                window.ui.show()
                logging.info("Linux: fake-maximize via work-area geometry (no showMaximized)")

            def _bring_main_to_front():
                # Qt alone is often ignored under Windows focus-stealing rules when
                # launched from another process. Win32 path is a no-op on Linux.
                window.ui.raise_()
                window.ui.activateWindow()
                try:
                    wh = window.ui.windowHandle()
                    if wh is not None:
                        wh.requestActivate()
                except Exception:
                    pass
                try:
                    from steempeg.infra.window_focus import force_widget_foreground

                    force_widget_foreground(window.ui)
                except Exception:
                    logging.debug("startup bring-to-front failed", exc_info=True)

            _bring_main_to_front()
            if sys.platform != "win32":
                try:
                    from steempeg.ui.disk_space_warning import (
                        schedule_linux_low_disk_startup_warning,
                    )

                    schedule_linux_low_disk_startup_warning(window)
                except Exception:
                    logging.exception("Linux disk-space warning failed to schedule")

            # One coherent post-maximize settle under the veil; reveal on timer
            # (or STARTUP_SETTLE_TIMEOUT_MS failsafe).
            kick_startup_settle_after_show(window)
            from steempeg.ui.portable_splitter_reveal import (
                schedule_hidden_handle_pane_restore,
            )

            schedule_hidden_handle_pane_restore(window)
            startup_trace("main_window_shown")
            window._startup_measurement.window_shown()

            try:
                from steempeg.ui.settings_dialog import schedule_settings_warmup

                schedule_settings_warmup(window, initial_delay_ms=100)
            except Exception:
                logging.exception("Settings startup warmup schedule failed")

            if not load_hide_kofi(settings):
                def _warm_kofi() -> None:
                    try:
                        from steempeg.ui.kofi_dialog import prepare_kofi_dialog

                        prepare_kofi_dialog(window.ui)
                    except Exception:
                        logging.exception("Ko-fi startup warmup failed")

                QTimer.singleShot(450, _warm_kofi)

            def _warm_about() -> None:
                try:
                    from steempeg.ui.lifecycle import warmup_about_assets

                    warmup_about_assets()
                except Exception:
                    logging.exception("About startup warmup failed")

            QTimer.singleShot(600, _warm_about)

            if not load_hide_kofi(settings):
                try:
                    from steempeg.services.kofi_remote import refresh_kofi_url_async

                    # Quiet Pages pull so Donate Me / PRO use the latest tip slug.
                    QTimer.singleShot(2500, refresh_kofi_url_async)
                except Exception:
                    logging.debug("Ko-fi meta refresh schedule failed", exc_info=True)
            try:
                from PySide6.QtCore import QEventLoop

                QApplication.processEvents(
                    QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 50
                )
            except Exception:
                QApplication.processEvents()
            # Long constructor / sync can leave Windows AppStarting cursor stuck.
            try:
                from steempeg.ui.window_chrome import force_app_cursor_resync

                force_app_cursor_resync()
                QTimer.singleShot(0, force_app_cursor_resync)
            except Exception:
                pass
            # Geometry after maximize can still settle one tick later — re-claim
            # foreground after first paint (launcher / terminal may still hold focus).
            _bring_main_to_front()
            QTimer.singleShot(0, _bring_main_to_front)
            # Belt-and-suspenders: strip any stuck WS_EX_TOPMOST after the startup
            # focus flashes settle (otherwise Explorer stays under Steempeg).
            if sys.platform == "win32":
                def _clear_startup_topmost():
                    try:
                        from steempeg.infra.window_focus import clear_widget_topmost

                        clear_widget_topmost(window.ui)
                    except Exception:
                        pass

                QTimer.singleShot(100, _clear_startup_topmost)
                QTimer.singleShot(500, _clear_startup_topmost)
            if ui_shell == UI_SHELL_PORTABLE:
                # Theatre under the veil; one late re-assert after settle reveal.
                window.apply_portable_theatre_shell()
                QTimer.singleShot(600, window.apply_portable_theatre_shell)
                # Prewarm Clips/Render sheets off the critical path (map-suppressed —
                # no translucent HWND flash). First open stays snappy.
                from steempeg.ui.portable.chrome import prewarm_portable_sheets
                from steempeg.ui.window_chrome import force_app_cursor_resync

                QTimer.singleShot(500, lambda: prewarm_portable_sheets(window))
                # Shell chooser (or any startup modal) can leave PointingHand stuck
                # over the empty theatre — resync after first paint.
                QTimer.singleShot(0, force_app_cursor_resync)
                QTimer.singleShot(50, force_app_cursor_resync)
            if hasattr(window, "schedule_silent_update_check"):
                # Quiet badge probe — never auto-installs; user still chooses backup/update.
                # Interval: Settings → Check for updates (Off / Every launch / Daily / Weekly).
                from steempeg.ui.settings_prefs import should_run_silent_update_check

                try:
                    _upd_settings = window.load_user_settings() or {}
                except Exception:
                    _upd_settings = {}
                if should_run_silent_update_check(_upd_settings):
                    window.schedule_silent_update_check(2800)

            # Small-screen tip after chrome settles — Desktop only (chooser already
            # warns inline; Portable is built for cramped screens).
            if ui_shell != UI_SHELL_PORTABLE:
                from steempeg.ui.settings_dialog import maybe_show_small_screen_warning

                QTimer.singleShot(
                    900,
                    lambda: maybe_show_small_screen_warning(window, ui_shell),
                )

            geo = window.ui.geometry()
            logging.info(
                "Main window shown (platform=%s shell=%s visible=%s geo=%sx%s+%s+%s soft_gl=%s)",
                app.platformName(),
                ui_shell,
                window.ui.isVisible(),
                geo.width(),
                geo.height(),
                geo.x(),
                geo.y(),
                os.environ.get("STEEMPEG_SOFT_GL", "0") == "1",
            )
            if app.platformName() == "xcb":
                logging.warning(
                    "UI is on xcb/XWayland — native maximize/minimize may hard-freeze on NVIDIA"
                )

            def _apply_custom_shell_native():
                from steempeg.ui.window_chrome import ensure_startup_maximized

                # Maximize / FRAMECHANGED can wipe WM_SETICON — re-stamp after.
                ensure_startup_maximized(window.ui)
                _force_native_window_icon(window.ui, icon_path)
                tb = getattr(window.ui, "title_bar", None)
                if tb is not None:
                    tb.sync_window_state()

            # Second pass after maximize settles (icon + NCCALCSIZE); caption already
            # stripped before the first show above.
            QTimer.singleShot(0, _apply_custom_shell_native)
            # Second pass: after the first paint / shell settle (post-update launches
            # sometimes need another poke before Windows shows the branded icon).
            QTimer.singleShot(400, lambda: _force_native_window_icon(window.ui, icon_path))
            from steempeg.ui.window_chrome import ensure_startup_maximized as _ensure_max

            QTimer.singleShot(450, lambda: _ensure_max(window.ui))
            QTimer.singleShot(500, lambda: _force_native_window_icon(window.ui, icon_path))
            if args.updated_from:
                QTimer.singleShot(800, lambda: _force_native_window_icon(window.ui, icon_path))

            QTimer.singleShot(
                1000, lambda: window.show_first_launch_release_notes(args.updated_from, args.backup_folder)
            )

        window.start_release_notices()
        if args.background and window._tray.keeps_running_on_close():
            window._tray.set_first_reveal(_reveal_main_window)
            window._startup_measurement.tray_started()
            logging.info("Background launch: main window stays hidden until opened from the tray")
        else:
            _reveal_main_window()

        sys.exit(app.exec())

    except Exception:
        # Now no mistake can hide =)))))))) =))))) dsfhnuijdfgbjiklgfvbjknlbfcvxjknml
        error_text = traceback.format_exc()
        print(error_text)
        try:
            # Do NOT "import logging" here — it shadows the module-level import and
            # breaks logging.info(...) earlier in main (UnboundLocalError).
            logging.critical("=" * 40)
            logging.critical("FATAL ERROR:")
            logging.critical(error_text)
            logging.critical("=" * 40)
        except Exception:
            pass

        QMessageBox.critical(None, "FATAL ERROR", f"APP ERROR:\n{error_text}")
sys.excepthook = global_exception_handler
if __name__ == "__main__":
    main()
