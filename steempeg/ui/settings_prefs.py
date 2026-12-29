"""Shared Main Settings keys and apply helpers (render tab, export folder, updates)."""
from __future__ import annotations

import logging
import os
import time
from contextlib import contextmanager

# ----- Interface scale -----

KEY_INTERFACE_SCALE = "interface_scale"
KEY_LIVE_INTERFACE_SCALE = "live_interface_scale"
KEY_EXPERIMENTAL_NATIVE_SCALE = "experimental_native_scale"
_INTERFACE_SCALE_PERCENTAGES = (*range(50, 130, 10), 125, 130, 140, 150)
INTERFACE_SCALE_LABELS = (
    (0, "Auto (system)"),
    *((percent, f"{percent}%") for percent in _INTERFACE_SCALE_PERCENTAGES),
)


def load_live_interface_scale(settings: dict) -> bool:
    """True when Qt Live Interface Scale (Ctrl + / Ctrl −) is enabled."""
    return (
        settings.get(KEY_LIVE_INTERFACE_SCALE) is not False
        and settings.get(KEY_EXPERIMENTAL_NATIVE_SCALE) is not False
    )


def load_experimental_native_scale(settings: dict) -> bool:
    return load_live_interface_scale(settings)


def normalize_interface_scale(value: object) -> int:
    if type(value) is int and value in _INTERFACE_SCALE_PERCENTAGES:
        return value
    return 0


@contextmanager
def qt_interface_scale(percent: int):
    """Apply the saved scale while Qt initializes without leaking it to child processes."""
    if not percent:
        yield
        return

    key = "QT_SCALE_FACTOR"
    previous = os.environ.get(key)
    os.environ[key] = str(percent / 100)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous

# ----- Default Render panel tab -----

KEY_DEFAULT_RENDER_TAB = "default_render_tab"

RENDER_TAB_SOURCE_INFO = "source_info"
RENDER_TAB_VIDEO = "video_settings"
RENDER_TAB_AUDIO = "audio_settings"
RENDER_TAB_EXPORT = "export_settings"
RENDER_TAB_PRESETS = "presets"

# New installs land on Video Settings (desktop used to hard-open Source Info).
DEFAULT_RENDER_TAB = RENDER_TAB_VIDEO

RENDER_TAB_LABELS: tuple[tuple[str, str], ...] = (
    (RENDER_TAB_SOURCE_INFO, "Source Info"),
    (RENDER_TAB_VIDEO, "Video Settings"),
    (RENDER_TAB_AUDIO, "Audio Settings"),
    (RENDER_TAB_EXPORT, "Export Settings"),
    (RENDER_TAB_PRESETS, "Presets"),
)

_RENDER_TAB_TO_INDEX: dict[str, int] = {
    RENDER_TAB_SOURCE_INFO: 0,
    RENDER_TAB_VIDEO: 1,
    RENDER_TAB_AUDIO: 2,
    RENDER_TAB_EXPORT: 3,
    RENDER_TAB_PRESETS: 4,
}

# ----- Desktop render chrome (docked neo vs Portable-like settings window) -----

KEY_DESKTOP_RENDER_LAYOUT = "desktop_render_layout"

DESKTOP_RENDER_ITS_A_DESKTOP = "its_a_desktop"
DESKTOP_RENDER_LIKE_A_PORTABLE = "like_a_portable"
# Stock Desktop chrome: floating Render Settings (classic dock still in Settings).
DEFAULT_DESKTOP_RENDER_LAYOUT = DESKTOP_RENDER_LIKE_A_PORTABLE

DESKTOP_RENDER_LAYOUT_LABELS: tuple[tuple[str, str], ...] = (
    (DESKTOP_RENDER_LIKE_A_PORTABLE, "Like a Portable"),
    (DESKTOP_RENDER_ITS_A_DESKTOP, "It's a Desktop"),
)

KEY_PORTABLE_LIKE_MIDDLE_SPLITTER = "portable_like_middle_splitter"
DEFAULT_PORTABLE_LIKE_MIDDLE_SPLITTER = False

# ----- Desktop shell: library chrome ↔ Render Queue sides -----

KEY_SHELL_SIDE_LAYOUT = "shell_side_layout"

SHELL_SIDE_LIBRARY_LEFT = "library_left"
SHELL_SIDE_QUEUE_LEFT = "queue_left"
DEFAULT_SHELL_SIDE_LAYOUT = SHELL_SIDE_LIBRARY_LEFT

SHELL_SIDE_LAYOUT_LABELS: tuple[tuple[str, str], ...] = (
    (SHELL_SIDE_LIBRARY_LEFT, "Library left | Queue right"),
    (SHELL_SIDE_QUEUE_LEFT, "Queue left | Library right"),
)

_current_shell_side_layout: str = DEFAULT_SHELL_SIDE_LAYOUT


def normalize_shell_side_layout(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "library_left": SHELL_SIDE_LIBRARY_LEFT,
        "library": SHELL_SIDE_LIBRARY_LEFT,
        "clips_left": SHELL_SIDE_LIBRARY_LEFT,
        "clips": SHELL_SIDE_LIBRARY_LEFT,
        "default": SHELL_SIDE_LIBRARY_LEFT,
        "right": SHELL_SIDE_LIBRARY_LEFT,
        "queue_right": SHELL_SIDE_LIBRARY_LEFT,
        "queue_left": SHELL_SIDE_QUEUE_LEFT,
        "queue": SHELL_SIDE_QUEUE_LEFT,
        "swapped": SHELL_SIDE_QUEUE_LEFT,
        "queue_on_left": SHELL_SIDE_QUEUE_LEFT,
        "left": SHELL_SIDE_QUEUE_LEFT,
    }
    if text in (SHELL_SIDE_LIBRARY_LEFT, SHELL_SIDE_QUEUE_LEFT):
        return text
    return aliases.get(text, DEFAULT_SHELL_SIDE_LAYOUT)


def get_shell_side_layout() -> str:
    return _current_shell_side_layout


def set_shell_side_layout(value: object | None) -> str:
    global _current_shell_side_layout
    _current_shell_side_layout = normalize_shell_side_layout(value)
    return _current_shell_side_layout


def load_shell_side_layout(settings: dict | None = None) -> str:
    raw = (settings or {}).get(KEY_SHELL_SIDE_LAYOUT, DEFAULT_SHELL_SIDE_LAYOUT)
    return set_shell_side_layout(raw)


# ----- Desktop shell: hover slide-out for Render Queue -----

KEY_QUEUE_HOVER = "queue_hover"
DEFAULT_QUEUE_HOVER = True

_current_queue_hover: bool = DEFAULT_QUEUE_HOVER


def normalize_queue_hover(value: object | None) -> bool:
    """Stock ON. Only an explicit off value disables the slide-out."""
    if value is None:
        return DEFAULT_QUEUE_HOVER
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("0", "false", "no", "off"):
        return False
    if text in ("1", "true", "yes", "on"):
        return True
    return DEFAULT_QUEUE_HOVER


def get_queue_hover() -> bool:
    return bool(_current_queue_hover)


def set_queue_hover(value: object | None) -> bool:
    global _current_queue_hover
    _current_queue_hover = normalize_queue_hover(value)
    return _current_queue_hover


def load_queue_hover(settings: dict | None = None) -> bool:
    if settings is not None and load_hide_splitter_handles(settings):
        return set_queue_hover(True)
    raw = DEFAULT_QUEUE_HOVER
    if settings is not None and KEY_QUEUE_HOVER in settings:
        raw = settings.get(KEY_QUEUE_HOVER)
    return set_queue_hover(raw)


# ----- Library cards: hover-to-play video preview -----

KEY_CLIP_CARD_HOVER_PREVIEW = "clip_card_hover_preview"
DEFAULT_CLIP_CARD_HOVER_PREVIEW = True
KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC = "clip_card_hover_preview_delay_sec"
DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC = 1
CLIP_CARD_HOVER_PREVIEW_DELAY_LABELS: tuple[tuple[int, str], ...] = (
    (0, "Off"),
    *((sec, f"{sec}s") for sec in range(1, 11)),
)

_current_clip_card_hover_preview: bool = DEFAULT_CLIP_CARD_HOVER_PREVIEW
_current_clip_card_hover_preview_delay_sec: int = DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC


def normalize_clip_card_hover_preview_delay_sec(value: object | None) -> int:
    """Normalize hover video preview delay to ``0`` (Off) or ``1..10`` seconds."""
    if value is None:
        return DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC
    if isinstance(value, bool):
        return DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC if value else 0
    if isinstance(value, (int, float)):
        return max(0, min(10, int(round(value))))
    text = str(value).strip().lower()
    if text in ("0", "false", "no", "off", "disabled"):
        return 0
    if text in ("true", "yes", "on", "enabled"):
        return DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC
    for suffix in ("seconds", "second", "sec", "s"):
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
            break
    try:
        return max(0, min(10, int(round(float(text)))))
    except ValueError:
        return DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC


def get_clip_card_hover_preview_delay_sec() -> int:
    return int(_current_clip_card_hover_preview_delay_sec)


def get_clip_card_hover_preview_delay_ms() -> int:
    return max(0, int(_current_clip_card_hover_preview_delay_sec) * 1000)


def set_clip_card_hover_preview_delay_sec(value: object | None) -> int:
    global _current_clip_card_hover_preview_delay_sec, _current_clip_card_hover_preview
    sec = normalize_clip_card_hover_preview_delay_sec(value)
    _current_clip_card_hover_preview_delay_sec = sec
    _current_clip_card_hover_preview = sec > 0
    return sec


def load_clip_card_hover_preview_delay_sec(settings: dict | None = None) -> int:
    if settings is not None:
        if KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC in settings:
            return set_clip_card_hover_preview_delay_sec(
                settings.get(KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC)
            )
        if KEY_CLIP_CARD_HOVER_PREVIEW in settings:
            raw = settings.get(KEY_CLIP_CARD_HOVER_PREVIEW)
            enabled = normalize_clip_card_hover_preview(raw)
            return set_clip_card_hover_preview_delay_sec(
                DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC if enabled else 0
            )
    return set_clip_card_hover_preview_delay_sec(DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC)


def normalize_clip_card_hover_preview(value: object | None) -> bool:
    """Stock ON. Explicit false disables ClipCard hover video playback."""
    if value is None:
        return DEFAULT_CLIP_CARD_HOVER_PREVIEW
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("0", "false", "no", "off"):
        return False
    if text in ("1", "true", "yes", "on"):
        return True
    return DEFAULT_CLIP_CARD_HOVER_PREVIEW


def get_clip_card_hover_preview() -> bool:
    return bool(_current_clip_card_hover_preview)


def set_clip_card_hover_preview(value: object | None) -> bool:
    global _current_clip_card_hover_preview, _current_clip_card_hover_preview_delay_sec
    enabled = normalize_clip_card_hover_preview(value)
    _current_clip_card_hover_preview = enabled
    if not enabled:
        _current_clip_card_hover_preview_delay_sec = 0
    elif _current_clip_card_hover_preview_delay_sec <= 0:
        _current_clip_card_hover_preview_delay_sec = DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC
    return _current_clip_card_hover_preview


def load_clip_card_hover_preview(settings: dict | None = None) -> bool:
    return load_clip_card_hover_preview_delay_sec(settings) > 0


# ----- Desktop shell: About / Updates / Settings in title bar -----

KEY_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR = "desktop_shell_tools_in_title_bar"
# Stock ON — About / Updates / Settings / Dev in the title bar (Portable language).
DEFAULT_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR = True

_current_desktop_shell_tools_in_title_bar: bool = DEFAULT_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR


def normalize_desktop_shell_tools_in_title_bar(value: object | None) -> bool:
    """Stock ON (title bar). Explicit false keeps tools in the footer mega-pill."""
    if value is None:
        return DEFAULT_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return DEFAULT_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR


def get_desktop_shell_tools_in_title_bar() -> bool:
    return bool(_current_desktop_shell_tools_in_title_bar)


def set_desktop_shell_tools_in_title_bar(value: object | None) -> bool:
    global _current_desktop_shell_tools_in_title_bar
    _current_desktop_shell_tools_in_title_bar = normalize_desktop_shell_tools_in_title_bar(
        value
    )
    return _current_desktop_shell_tools_in_title_bar


def load_desktop_shell_tools_in_title_bar(settings: dict | None = None) -> bool:
    raw = DEFAULT_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR
    if settings is not None and KEY_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR in settings:
        raw = settings.get(KEY_DESKTOP_SHELL_TOOLS_IN_TITLE_BAR)
    return set_desktop_shell_tools_in_title_bar(raw)


# ----- Permanent export folder -----

KEY_PERMANENT_EXPORT_FOLDER = "permanent_export_folder"

# ----- Update check interval -----

KEY_UPDATE_CHECK_INTERVAL = "update_check_interval"
KEY_LAST_UPDATE_CHECK_TS = "last_update_check_ts"
# Legacy boolean — migrated once into KEY_UPDATE_CHECK_INTERVAL.
KEY_CHECK_UPDATES_ON_STARTUP = "check_updates_on_startup"
# Title-bar «Update Available» plaque — silent badge only; Update Center stays.
KEY_HIDE_UPDATE_AVAILABLE_BADGE = "hide_update_available_badge"
DEFAULT_HIDE_UPDATE_AVAILABLE_BADGE = False

UPDATE_INTERVAL_OFF = "off"
UPDATE_INTERVAL_EVERY_LAUNCH = "every_launch"
UPDATE_INTERVAL_DAILY = "daily"
UPDATE_INTERVAL_WEEKLY = "weekly"

DEFAULT_UPDATE_CHECK_INTERVAL = UPDATE_INTERVAL_DAILY

UPDATE_INTERVAL_LABELS: tuple[tuple[str, str], ...] = (
    (UPDATE_INTERVAL_OFF, "Off"),
    (UPDATE_INTERVAL_EVERY_LAUNCH, "Every launch"),
    (UPDATE_INTERVAL_DAILY, "Daily"),
    (UPDATE_INTERVAL_WEEKLY, "Weekly"),
)

_DAY_SEC = 24 * 60 * 60
_UPDATE_INTERVAL_SECONDS: dict[str, float] = {
    UPDATE_INTERVAL_DAILY: _DAY_SEC,
    UPDATE_INTERVAL_WEEKLY: 7 * _DAY_SEC,
}


def normalize_render_tab(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "source": RENDER_TAB_SOURCE_INFO,
        "sourceinfo": RENDER_TAB_SOURCE_INFO,
        "info": RENDER_TAB_SOURCE_INFO,
        "0": RENDER_TAB_SOURCE_INFO,
        "video": RENDER_TAB_VIDEO,
        "videosettings": RENDER_TAB_VIDEO,
        "1": RENDER_TAB_VIDEO,
        "audio": RENDER_TAB_AUDIO,
        "audiosettings": RENDER_TAB_AUDIO,
        "2": RENDER_TAB_AUDIO,
        "export": RENDER_TAB_EXPORT,
        "exportsettings": RENDER_TAB_EXPORT,
        "3": RENDER_TAB_EXPORT,
        "preset": RENDER_TAB_PRESETS,
        "4": RENDER_TAB_PRESETS,
    }
    if text in _RENDER_TAB_TO_INDEX:
        return text
    return aliases.get(text, DEFAULT_RENDER_TAB)


def render_tab_index(value: object | None) -> int:
    return _RENDER_TAB_TO_INDEX.get(normalize_render_tab(value), 1)


def load_default_render_tab(settings: dict | None) -> str:
    raw = (settings or {}).get(KEY_DEFAULT_RENDER_TAB, DEFAULT_RENDER_TAB)
    return normalize_render_tab(raw)


def normalize_desktop_render_layout(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "its_a_desktop": DESKTOP_RENDER_ITS_A_DESKTOP,
        "desktop": DESKTOP_RENDER_ITS_A_DESKTOP,
        "classic": DESKTOP_RENDER_ITS_A_DESKTOP,
        "like_a_portable": DESKTOP_RENDER_LIKE_A_PORTABLE,
        "portable": DESKTOP_RENDER_LIKE_A_PORTABLE,
        "portable_like": DESKTOP_RENDER_LIKE_A_PORTABLE,
    }
    return aliases.get(text, DEFAULT_DESKTOP_RENDER_LAYOUT)


def load_desktop_render_layout(settings: dict | None = None) -> str:
    return normalize_desktop_render_layout(
        (settings or {}).get(KEY_DESKTOP_RENDER_LAYOUT, DEFAULT_DESKTOP_RENDER_LAYOUT)
    )


def load_portable_like_middle_splitter(settings: dict | None) -> bool:
    """Always air-gap — Settings opt-in to restore the drag handle was removed."""
    return False


def apply_default_render_tab(app, tab: object | None = None) -> int:
    """Set neo-nav / settings_tabs to the preferred landing tab. Returns index."""
    tabs = getattr(getattr(app, "ui", None), "settings_tabs", None)
    if tabs is None:
        return -1
    if tab is None:
        settings = {}
        if hasattr(app, "load_user_settings"):
            try:
                settings = app.load_user_settings() or {}
            except Exception:
                settings = {}
        tab = load_default_render_tab(settings)
    idx = render_tab_index(tab)
    count = tabs.count()
    if count <= 0:
        return -1
    idx = max(0, min(idx, count - 1))
    # Skip no-op tab switches — setCurrentIndex still forces a layout pass.
    if tabs.currentIndex() == idx:
        buttons = getattr(app, "neo_nav_buttons", None) or []
        if idx < len(buttons) and not buttons[idx].isChecked():
            buttons[idx].setChecked(True)
        return idx
    tabs.setCurrentIndex(idx)
    buttons = getattr(app, "neo_nav_buttons", None) or []
    if idx < len(buttons):
        buttons[idx].setChecked(True)
    return idx


def default_export_dir() -> str:
    """Default ``{install}/rendered_videos`` — create parents if missing."""
    from steempeg.infra.paths import (
        default_rendered_videos_dir,
        ensure_linux_btrfs_nocow,
        format_display_path,
    )

    path = format_display_path(default_rendered_videos_dir())
    if not os.path.isdir(path):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            logging.exception("Could not create default export dir %s", path)
    if os.path.isdir(path):
        ensure_linux_btrfs_nocow(path)
    return path


def normalize_export_folder(value: object | None) -> str:
    from steempeg.infra.paths import format_display_path

    return format_display_path(str(value or ""))


def _norm_export_path(folder: str) -> str:
    return os.path.normcase(os.path.normpath(folder.replace("/", os.sep)))


def _dir_is_writable(folder: str) -> bool:
    """Probe-write a tiny temp file (more reliable than ``os.access`` on Windows)."""
    probe = os.path.join(folder, ".steempeg_write_test")
    try:
        with open(probe, "wb") as fh:
            fh.write(b"0")
        try:
            os.remove(probe)
        except OSError:
            pass
        return True
    except OSError:
        return False


def export_folder_is_usable(folder: str | None) -> bool:
    """True when path exists as a directory and is writable."""
    folder = normalize_export_folder(folder)
    if not folder or not os.path.isdir(folder):
        return False
    return _dir_is_writable(folder)


def ensure_usable_export_folder(preferred: str | None = None) -> tuple[str, bool]:
    """Return ``(usable_folder, fell_back)``.

    Tries ``preferred`` (creates it when the parent allows). If still missing,
    invalid, or not writable → default ``rendered_videos`` (created if needed).
    Empty preferred uses the default without counting as a fallback.
    """
    preferred = normalize_export_folder(preferred)
    if preferred:
        if not os.path.isdir(preferred):
            try:
                os.makedirs(preferred, exist_ok=True)
            except OSError:
                logging.warning("Could not create export folder %s", preferred)
        if export_folder_is_usable(preferred):
            return preferred, False

    safe = default_export_dir()
    if not export_folder_is_usable(safe):
        # Last resort: still return the default path; caller continues with it.
        logging.error("Default export folder is not writable: %s", safe)

    if not preferred:
        return safe, False

    if _norm_export_path(preferred) == _norm_export_path(safe) and export_folder_is_usable(
        safe
    ):
        return safe, False

    logging.warning(
        "Export folder unavailable (%s); falling back to %s",
        preferred,
        safe,
    )
    return safe, True


def is_outside_default_rendered(folder: str) -> bool:
    from steempeg.infra.paths import default_rendered_videos_dir

    if not folder:
        return False
    root = os.path.normcase(os.path.normpath(default_rendered_videos_dir()))
    path = os.path.normcase(os.path.normpath(folder))
    try:
        return os.path.commonpath([root, path]) != root
    except ValueError:
        return True


def export_folder_to_store(folder: str | None) -> str:
    """Return ``""`` for the default ``rendered_videos`` dir so installs stay portable."""
    from steempeg.infra.paths import default_rendered_videos_dir

    norm = normalize_export_folder(folder)
    if not norm:
        return ""
    if _norm_export_path(norm) == _norm_export_path(default_rendered_videos_dir()):
        return ""
    return norm


def resolve_permanent_export_folder(settings: dict | None) -> str:
    """Return a usable export dir from Main Settings (or migrate portable snapshot)."""
    settings = settings or {}
    if KEY_PERMANENT_EXPORT_FOLDER in settings:
        folder = normalize_export_folder(settings.get(KEY_PERMANENT_EXPORT_FOLDER))
        if not folder:
            safe, _fell = ensure_usable_export_folder(None)
            return safe
        if export_folder_is_usable(folder):
            return folder
    else:
        blob = settings.get("render_export_settings")
        if isinstance(blob, dict):
            legacy = normalize_export_folder(blob.get("save_dir"))
            if legacy and export_folder_is_usable(legacy):
                return legacy
    safe, _fell = ensure_usable_export_folder(None)
    return safe


def sync_export_folder_to_settings(app, folder: str) -> None:
    """Write permanent folder and keep render_export_settings.save_dir in sync."""
    stored = export_folder_to_store(folder)
    if not hasattr(app, "save_user_settings"):
        return
    app.save_user_settings(KEY_PERMANENT_EXPORT_FOLDER, stored)
    try:
        settings = app.load_user_settings() or {}
        blob = settings.get("render_export_settings")
        if isinstance(blob, dict):
            blob = dict(blob)
            blob["save_dir"] = stored
            app.save_user_settings("render_export_settings", blob)
    except Exception:
        logging.exception("Failed syncing render_export_settings.save_dir")


def notify_export_folder_fallback(
    app,
    requested: str,
    safe: str,
    *,
    use_dialog: bool = False,
) -> None:
    """Log + status (or dialog) when export path was reset to the default."""
    logging.warning(
        "Export folder fallback: %r → %r",
        requested,
        safe,
    )
    if use_dialog:
        try:
            from steempeg.ui.message_dialog import steempeg_information

            parent = getattr(app, "ui", None) or app
            steempeg_information(
                parent,
                "Export folder reset",
                "That export path is missing, invalid, or not writable.\n\n"
                f"Requested:\n{requested}\n\n"
                f"Using the default folder instead:\n{safe}",
            )
            return
        except Exception:
            logging.exception("Export-folder fallback dialog failed")
    if hasattr(app, "set_status"):
        try:
            app.set_status("Export folder unavailable, using default rendered_videos")
        except Exception:
            pass


def apply_export_folder(
    app,
    folder: str | None = None,
    *,
    persist: bool = False,
    notify: bool = False,
    notify_dialog: bool = False,
) -> str:
    """Set ``custom_destination`` to a usable folder and refresh the Export label.

    Invalid / unwritable paths fall back to default ``rendered_videos``.
    """
    if folder is None:
        settings = {}
        if hasattr(app, "load_user_settings"):
            try:
                settings = app.load_user_settings() or {}
            except Exception:
                settings = {}
        folder = resolve_permanent_export_folder(settings)
    requested = normalize_export_folder(folder) or default_export_dir()
    safe, fell_back = ensure_usable_export_folder(requested)
    if fell_back and (notify or notify_dialog):
        notify_export_folder_fallback(
            app, requested, safe, use_dialog=notify_dialog
        )
    app.custom_destination = safe
    if persist:
        sync_export_folder_to_settings(app, safe)
    if hasattr(app, "update_final_setup"):
        try:
            app.update_final_setup()
        except Exception:
            logging.exception("update_final_setup after export folder apply failed")
    return safe


def resolve_app_export_folder(
    app,
    preferred: str | None = None,
    *,
    notify: bool = True,
) -> str:
    """Resolve a writable export dir for the live app (render / UI path labels)."""
    if preferred is None:
        preferred = getattr(app, "custom_destination", "") or ""
    requested = normalize_export_folder(preferred)
    safe, fell_back = ensure_usable_export_folder(requested or None)
    if fell_back and notify:
        notify_export_folder_fallback(app, requested or "(empty)", safe)
    app.custom_destination = safe
    return safe


def normalize_update_check_interval(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if text in (UPDATE_INTERVAL_OFF, "never", "disabled", "false", "0"):
        return UPDATE_INTERVAL_OFF
    if text in (
        UPDATE_INTERVAL_EVERY_LAUNCH,
        "always",
        "launch",
        "startup",
        "on_startup",
        "every_run",
        "every_session",
    ):
        return UPDATE_INTERVAL_EVERY_LAUNCH
    if text in (UPDATE_INTERVAL_DAILY, "day", "true", "1", "on"):
        return UPDATE_INTERVAL_DAILY
    if text in (UPDATE_INTERVAL_WEEKLY, "week"):
        return UPDATE_INTERVAL_WEEKLY
    return DEFAULT_UPDATE_CHECK_INTERVAL


def resolve_update_check_interval(settings: dict | None) -> str:
    """Prefer new interval key; migrate legacy ``check_updates_on_startup`` boolean.

    Legacy checkbox meant check on every startup — ``true`` maps to ``every_launch``.
    """
    settings = settings or {}
    if KEY_UPDATE_CHECK_INTERVAL in settings:
        return normalize_update_check_interval(settings.get(KEY_UPDATE_CHECK_INTERVAL))
    if KEY_CHECK_UPDATES_ON_STARTUP in settings:
        return (
            UPDATE_INTERVAL_EVERY_LAUNCH
            if bool(settings.get(KEY_CHECK_UPDATES_ON_STARTUP))
            else UPDATE_INTERVAL_OFF
        )
    return DEFAULT_UPDATE_CHECK_INTERVAL


def should_run_silent_update_check(settings: dict | None, *, now: float | None = None) -> bool:
    settings = settings or {}
    interval = resolve_update_check_interval(settings)
    if interval == UPDATE_INTERVAL_OFF:
        return False
    if interval == UPDATE_INTERVAL_EVERY_LAUNCH:
        return True
    period = _UPDATE_INTERVAL_SECONDS.get(interval)
    if period is None:
        return False
    try:
        last = float(settings.get(KEY_LAST_UPDATE_CHECK_TS) or 0)
    except (TypeError, ValueError):
        last = 0.0
    stamp = time.time() if now is None else now
    if last <= 0:
        return True
    return (stamp - last) >= period


def stamp_last_update_check(app, *, ts: float | None = None) -> None:
    if not hasattr(app, "save_user_settings"):
        return
    app.save_user_settings(KEY_LAST_UPDATE_CHECK_TS, float(time.time() if ts is None else ts))


def normalize_hide_update_available_badge(value: object | None) -> bool:
    if value is None:
        return DEFAULT_HIDE_UPDATE_AVAILABLE_BADGE
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return DEFAULT_HIDE_UPDATE_AVAILABLE_BADGE


def load_hide_update_available_badge(settings: dict | None) -> bool:
    return normalize_hide_update_available_badge(
        (settings or {}).get(
            KEY_HIDE_UPDATE_AVAILABLE_BADGE, DEFAULT_HIDE_UPDATE_AVAILABLE_BADGE
        )
    )


def save_hide_update_available_badge(app, hide: bool) -> None:
    if not hasattr(app, "save_user_settings"):
        return
    app.save_user_settings(
        KEY_HIDE_UPDATE_AVAILABLE_BADGE,
        normalize_hide_update_available_badge(hide),
    )


# ----- Settings dialog helper lines -----

KEY_HIDE_SETTINGS_HINTS = "hide_settings_hints"
DEFAULT_HIDE_SETTINGS_HINTS = False


def normalize_hide_settings_hints(value: object | None) -> bool:
    """Stock off: helper lines stay. Explicit true hides every optional hint."""
    if value is None:
        return DEFAULT_HIDE_SETTINGS_HINTS
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return DEFAULT_HIDE_SETTINGS_HINTS


def load_hide_settings_hints(settings: dict | None) -> bool:
    """Read whether Settings should hide its helper lines."""
    if settings is None or KEY_HIDE_SETTINGS_HINTS not in settings:
        return DEFAULT_HIDE_SETTINGS_HINTS
    return normalize_hide_settings_hints(settings.get(KEY_HIDE_SETTINGS_HINTS))


KEY_HIDE_KOFI = "hide_kofi"


def load_hide_kofi(settings: dict | None) -> bool:
    """Hide Ko-fi links and promotions throughout the client."""
    return (settings or {}).get(KEY_HIDE_KOFI) is True


KEY_HIDE_RELEASE_NOTICE_BELL = "hide_release_notice_bell"
KEY_NEW_CLIP_POPUP_CORNER = "new_clip_popup_corner"
DEFAULT_NEW_CLIP_POPUP_CORNER = "bottom_right"
NEW_CLIP_POPUP_CORNERS = (
    ("top_left", "Top left"),
    ("top_right", "Top right"),
    ("bottom_left", "Bottom left"),
    ("bottom_right", "Bottom right"),
)


def normalize_new_clip_popup_corner(value: object) -> str:
    return next(
        (corner for corner, _ in NEW_CLIP_POPUP_CORNERS if corner == value),
        DEFAULT_NEW_CLIP_POPUP_CORNER,
    )


def load_new_clip_popup_corner(settings: dict | None) -> str:
    return normalize_new_clip_popup_corner((settings or {}).get(KEY_NEW_CLIP_POPUP_CORNER))


def load_hide_release_notice_bell(settings: dict | None) -> bool:
    return (settings or {}).get(KEY_HIDE_RELEASE_NOTICE_BELL) is True


# ----- Tray / background mode -----

# Red close button hides the main window to the tray instead of quitting.
KEY_KEEP_RUNNING_IN_TRAY = "keep_running_in_tray"
KEY_FRIENDLY_REPEAT_RENDER_TITLES = "friendly_repeat_render_titles"
DEFAULT_FRIENDLY_REPEAT_RENDER_TITLES = False
DEFAULT_KEEP_RUNNING_IN_TRAY = False


def normalize_keep_running_in_tray(value: object | None) -> bool:
    """Turns a stored value (bool / number / text) into the tray on/off flag."""
    if value is None:
        return DEFAULT_KEEP_RUNNING_IN_TRAY
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return DEFAULT_KEEP_RUNNING_IN_TRAY


def load_friendly_repeat_render_titles(settings: dict | None) -> bool:
    """True when a repeat export shows the game and the clip date in the player."""
    raw = (settings or {}).get(
        KEY_FRIENDLY_REPEAT_RENDER_TITLES,
        DEFAULT_FRIENDLY_REPEAT_RENDER_TITLES,
    )
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw or "").strip().lower()
    return text in ("1", "true", "yes", "on")


def load_keep_running_in_tray(settings: dict | None) -> bool:
    """Reads whether closing the main window should hide Steempeg in the tray."""
    return normalize_keep_running_in_tray(
        (settings or {}).get(KEY_KEEP_RUNNING_IN_TRAY, DEFAULT_KEEP_RUNNING_IN_TRAY)
    )


# ----- Desktop shell: hide Clips | player | queue handles -----

KEY_HIDE_SPLITTER_HANDLES = "hide_splitter_handles"
KEY_SHELL_PANE_PERCENTS = "shell_pane_percents"
DEFAULT_HIDE_SPLITTER_HANDLES = True
DEFAULT_SHELL_PANE_PERCENTS = (34, 42, 24)


def normalize_hide_splitter_handles(value: object | None) -> bool:
    """Turns a stored value into the hide-splitter-handles flag."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return DEFAULT_HIDE_SPLITTER_HANDLES


def load_hide_splitter_handles(settings: dict | None) -> bool:
    """Reads whether the desktop shell should hide its splitter handles."""
    return normalize_hide_splitter_handles(
        (settings or {}).get(KEY_HIDE_SPLITTER_HANDLES, DEFAULT_HIDE_SPLITTER_HANDLES)
    )


def normalize_shell_pane_percents(value: object | None) -> tuple[int, int, int]:
    """Scales three pane weights so they add up to 100."""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return DEFAULT_SHELL_PANE_PERCENTS
    nums: list[int] = []
    for part in value:
        try:
            nums.append(max(0, int(part)))
        except (TypeError, ValueError):
            return DEFAULT_SHELL_PANE_PERCENTS
    total = sum(nums)
    if total <= 0:
        return DEFAULT_SHELL_PANE_PERCENTS
    scaled = [part * 100 // total for part in nums]
    drift = 100 - sum(scaled)
    scaled[max(range(3), key=lambda index: scaled[index])] += drift
    return (scaled[0], scaled[1], scaled[2])


def load_shell_pane_percents(settings: dict | None) -> tuple[int, int, int]:
    """Reads Clips / player / queue widths as percentages, or the default split."""
    blob = (settings or {}).get(KEY_SHELL_PANE_PERCENTS)
    if blob is None:
        return DEFAULT_SHELL_PANE_PERCENTS
    return normalize_shell_pane_percents(blob)


def saved_shell_pane_percents(settings: dict | None) -> tuple[int, int, int] | None:
    """Returns stored pane percentages, or None when the user has never set them."""
    data = settings or {}
    if KEY_SHELL_PANE_PERCENTS not in data:
        return None
    return normalize_shell_pane_percents(data.get(KEY_SHELL_PANE_PERCENTS))


def read_shell_pane_percents(settings: dict | None) -> tuple[int, int, int] | None:
    """Return the stored triple without scaling it back to 100.

    Hover mode keeps the queue number as an overlay percent of the window.
    Rescaling the three together would steal that width from Clips and the player.
    """
    data = settings or {}
    if KEY_SHELL_PANE_PERCENTS not in data:
        return None
    value = data.get(KEY_SHELL_PANE_PERCENTS)
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    nums: list[int] = []
    for part in value:
        try:
            nums.append(max(0, min(100, int(part))))
        except (TypeError, ValueError):
            return None
    return (nums[0], nums[1], nums[2])


# ----- Update Center: Keep when updating -----

KEY_UPDATE_KEEP_WHEN = "update_keep_when_updating"

UPDATE_KEEP_VIDEOS = "videos"
UPDATE_KEEP_SETTINGS = "settings"
UPDATE_KEEP_RENDER_HISTORY = "render_history"
UPDATE_KEEP_PRESETS = "presets"

DEFAULT_UPDATE_KEEP_WHEN: dict[str, bool] = {
    UPDATE_KEEP_VIDEOS: True,
    UPDATE_KEEP_SETTINGS: True,
    UPDATE_KEEP_RENDER_HISTORY: True,
    UPDATE_KEEP_PRESETS: True,
}


def normalize_update_keep_when(value: object | None) -> dict[str, bool]:
    """Normalize Keep when updating checkbox prefs (defaults all on)."""
    out = dict(DEFAULT_UPDATE_KEEP_WHEN)
    if not isinstance(value, dict):
        return out
    for key in DEFAULT_UPDATE_KEEP_WHEN:
        if key in value:
            out[key] = bool(value.get(key))
    return out


def load_update_keep_when(settings: dict | None) -> dict[str, bool]:
    return normalize_update_keep_when(
        (settings or {}).get(KEY_UPDATE_KEEP_WHEN)
    )


def save_update_keep_when(app, prefs: dict[str, bool] | None) -> None:
    if not hasattr(app, "save_user_settings"):
        return
    app.save_user_settings(
        KEY_UPDATE_KEEP_WHEN,
        normalize_update_keep_when(prefs),
    )


# ----- Date / time / timezone display -----

KEY_DATE_FORMAT = "date_format"
KEY_CLOCK_FORMAT = "clock_format"
KEY_DISPLAY_TIMEZONE = "display_timezone"

DATE_FMT_SYSTEM = "system"
DATE_FMT_US = "us"
DATE_FMT_EU = "eu"
DATE_FMT_ISO = "iso"
DEFAULT_DATE_FORMAT = DATE_FMT_SYSTEM

DATE_FORMAT_LABELS: tuple[tuple[str, str], ...] = (
    (DATE_FMT_SYSTEM, "System locale (e.g. 11 May 2026)"),
    (DATE_FMT_US, "US, 12/03/01"),
    (DATE_FMT_EU, "EU, 29.12.2001"),
    (DATE_FMT_ISO, "ISO, 2000/12/22"),
)

CLOCK_AUTO = "auto"
CLOCK_12 = "12"
CLOCK_24 = "24"
DEFAULT_CLOCK_FORMAT = CLOCK_AUTO

CLOCK_FORMAT_LABELS: tuple[tuple[str, str], ...] = (
    (CLOCK_AUTO, "Auto (follow date / OS)"),
    (CLOCK_12, "12-hour (AM/PM)"),
    (CLOCK_24, "24-hour"),
)

TZ_SYSTEM = "system"
DEFAULT_DISPLAY_TIMEZONE = TZ_SYSTEM

# Common IANA zones for the Settings combo (System always first).
DISPLAY_TIMEZONE_LABELS: tuple[tuple[str, str], ...] = (
    (TZ_SYSTEM, "System local"),
    ("UTC", "UTC"),
    ("America/New_York", "America/New_York"),
    ("America/Chicago", "America/Chicago"),
    ("America/Denver", "America/Denver"),
    ("America/Los_Angeles", "America/Los_Angeles"),
    ("America/Sao_Paulo", "America/Sao_Paulo"),
    ("Europe/London", "Europe/London"),
    ("Europe/Berlin", "Europe/Berlin"),
    ("Europe/Moscow", "Europe/Moscow"),
    ("Asia/Tokyo", "Asia/Tokyo"),
    ("Asia/Shanghai", "Asia/Shanghai"),
    ("Asia/Seoul", "Asia/Seoul"),
    ("Australia/Sydney", "Australia/Sydney"),
)


def normalize_date_format(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_")
    aliases = {
        "locale": DATE_FMT_SYSTEM,
        "default": DATE_FMT_SYSTEM,
        "os": DATE_FMT_SYSTEM,
        "usa": DATE_FMT_US,
        "us_ish": DATE_FMT_US,
        "eu_day_first": DATE_FMT_EU,
        "european": DATE_FMT_EU,
        "server": DATE_FMT_ISO,
        "iso_ish": DATE_FMT_ISO,
        "ymd": DATE_FMT_ISO,
    }
    if text in (DATE_FMT_SYSTEM, DATE_FMT_US, DATE_FMT_EU, DATE_FMT_ISO):
        return text
    return aliases.get(text, DEFAULT_DATE_FORMAT)


def normalize_clock_format(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_")
    if text in (CLOCK_AUTO, "os", "locale", "system", ""):
        return CLOCK_AUTO
    if text in (CLOCK_12, "12h", "12_hour", "ampm", "am_pm"):
        return CLOCK_12
    if text in (CLOCK_24, "24h", "24_hour"):
        return CLOCK_24
    return DEFAULT_CLOCK_FORMAT


def normalize_display_timezone(value: object | None) -> str:
    text = str(value or "").strip()
    if not text or text.lower() in ("local", "system", "os"):
        return TZ_SYSTEM
    return text


def load_date_format(settings: dict | None) -> str:
    return normalize_date_format((settings or {}).get(KEY_DATE_FORMAT))


def load_clock_format(settings: dict | None) -> str:
    return normalize_clock_format((settings or {}).get(KEY_CLOCK_FORMAT))


def load_display_timezone(settings: dict | None) -> str:
    return normalize_display_timezone((settings or {}).get(KEY_DISPLAY_TIMEZONE))


# ----- Marker trim offset -----

KEY_MARKER_TRIM_OFFSET_MS = "marker_trim_offset_ms"
KEY_MARKER_JUMP_OFFSET_MS = "marker_jump_offset_ms"
KEY_TRIM_BUTTON_OFFSET_MS = "trim_button_offset_ms"

MARKER_TRIM_EXACT = 0
MARKER_TRIM_1S = 1000
MARKER_TRIM_2S = 2000
DEFAULT_MARKER_TRIM_OFFSET_MS = MARKER_TRIM_EXACT
DEFAULT_MARKER_JUMP_OFFSET_MS = MARKER_TRIM_2S
DEFAULT_TRIM_BUTTON_OFFSET_MS = MARKER_TRIM_EXACT

MARKER_TRIM_LABELS: tuple[tuple[int, str], ...] = (
    (MARKER_TRIM_EXACT, "Exact (at point)"),
    (MARKER_TRIM_1S, "Lead-in 1 second"),
    (MARKER_TRIM_2S, "Lead-in 2 seconds"),
)
MARKER_JUMP_LABELS: tuple[tuple[int, str], ...] = (
    (MARKER_TRIM_EXACT, "Exact (at marker)"),
    (MARKER_TRIM_1S, "Lead-in 1 second"),
    (MARKER_TRIM_2S, "Lead-in 2 seconds"),
)
TRIM_BUTTON_LABELS: tuple[tuple[int, str], ...] = (
    (MARKER_TRIM_EXACT, "Exact (at playhead)"),
    (MARKER_TRIM_1S, "Lead-in 1 second"),
    (MARKER_TRIM_2S, "Lead-in 2 seconds"),
)


def _normalize_marker_offset_ms(value: object | None, default_ms: int) -> int:
    try:
        ms = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default_ms
    if ms in (MARKER_TRIM_EXACT, MARKER_TRIM_1S, MARKER_TRIM_2S):
        return ms
    # Tolerate seconds typed as 1 / 2.
    if ms in (1, 2):
        return ms * 1000
    return default_ms


def normalize_marker_trim_offset_ms(value: object | None) -> int:
    return _normalize_marker_offset_ms(value, DEFAULT_MARKER_TRIM_OFFSET_MS)


def normalize_marker_jump_offset_ms(value: object | None) -> int:
    return _normalize_marker_offset_ms(value, DEFAULT_MARKER_JUMP_OFFSET_MS)


def normalize_trim_button_offset_ms(value: object | None) -> int:
    return _normalize_marker_offset_ms(value, DEFAULT_TRIM_BUTTON_OFFSET_MS)


def load_marker_trim_offset_ms(settings: dict | None) -> int:
    return normalize_marker_trim_offset_ms(
        (settings or {}).get(KEY_MARKER_TRIM_OFFSET_MS, DEFAULT_MARKER_TRIM_OFFSET_MS)
    )


def load_marker_jump_offset_ms(settings: dict | None) -> int:
    return normalize_marker_jump_offset_ms(
        (settings or {}).get(KEY_MARKER_JUMP_OFFSET_MS, DEFAULT_MARKER_JUMP_OFFSET_MS)
    )


def load_trim_button_offset_ms(settings: dict | None) -> int:
    return normalize_trim_button_offset_ms(
        (settings or {}).get(KEY_TRIM_BUTTON_OFFSET_MS, DEFAULT_TRIM_BUTTON_OFFSET_MS)
    )


# ----- Markers on the strip (optional v20-style overlay) -----

KEY_MARKERS_ON_STRIP = "markers_on_strip"
DEFAULT_MARKERS_ON_STRIP = False


def normalize_markers_on_strip(value: object | None) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return DEFAULT_MARKERS_ON_STRIP


def load_markers_on_strip(settings: dict | None) -> bool:
    return normalize_markers_on_strip(
        (settings or {}).get(KEY_MARKERS_ON_STRIP, DEFAULT_MARKERS_ON_STRIP)
    )


# ----- Startup library scan -----

KEY_STARTUP_LIBRARY_SCAN = "startup_library_scan"

SCAN_PROGRESSIVE = "progressive"
SCAN_SMART = "smart"
SCAN_FULL = "full"
SCAN_QUICK = "quick"
SCAN_CACHE = "cache"
DEFAULT_STARTUP_LIBRARY_SCAN = SCAN_PROGRESSIVE

STARTUP_SCAN_LABELS: tuple[tuple[str, str], ...] = (
    (SCAN_PROGRESSIVE, "Progressive"),
    (SCAN_QUICK, "Quick"),
    (SCAN_FULL, "Full"),
    (SCAN_CACHE, "Skip"),
)


def normalize_startup_library_scan(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        # Smart Launch tested slow (= Skip path); migrate to Progressive.
        "smart": SCAN_PROGRESSIVE,
        "smart_launch": SCAN_PROGRESSIVE,
        "auto": SCAN_PROGRESSIVE,
        "fast": SCAN_QUICK,
        "incremental": SCAN_QUICK,
        "cached_health": SCAN_QUICK,
        "ffprobe": SCAN_FULL,
        "complete": SCAN_FULL,
        "first_launch": SCAN_FULL,
        "off": SCAN_CACHE,
        "skip": SCAN_CACHE,
        "none": SCAN_CACHE,
        "open_from_cache": SCAN_CACHE,
        "from_cache": SCAN_CACHE,
        "no_scan": SCAN_CACHE,
        "stupid_launch": SCAN_PROGRESSIVE,
        "viewport": SCAN_PROGRESSIVE,
        "lazy": SCAN_PROGRESSIVE,
        "as_you_scroll": SCAN_PROGRESSIVE,
    }
    if text in (SCAN_PROGRESSIVE, SCAN_FULL, SCAN_QUICK, SCAN_CACHE):
        return text
    # Legacy key still in old settings.json — do not keep users on Smart.
    if text == SCAN_SMART:
        return SCAN_PROGRESSIVE
    return aliases.get(text, DEFAULT_STARTUP_LIBRARY_SCAN)


def load_startup_library_scan(settings: dict | None) -> str:
    return normalize_startup_library_scan(
        (settings or {}).get(KEY_STARTUP_LIBRARY_SCAN, DEFAULT_STARTUP_LIBRARY_SCAN)
    )


# ----- Media / PyAV-style disk cache -----

KEY_MEDIA_CACHE_LIMIT_GB = "media_cache_limit_gb"
# 0 = unlimited. Default 4 GiB covers posters + remux leftovers.
DEFAULT_MEDIA_CACHE_LIMIT_GB = 4

MEDIA_CACHE_LIMIT_LABELS: tuple[tuple[int, str], ...] = (
    (0, "Unlimited"),
    (1, "1 GB"),
    (2, "2 GB"),
    (4, "4 GB"),
    (8, "8 GB"),
)


def normalize_media_cache_limit_gb(value: object | None) -> int:
    try:
        gb = int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return DEFAULT_MEDIA_CACHE_LIMIT_GB
    if gb < 0:
        return 0
    allowed = {v for v, _ in MEDIA_CACHE_LIMIT_LABELS}
    if gb in allowed:
        return gb
    # Snap to nearest allowed bucket.
    return min(allowed, key=lambda x: abs(x - gb))


def load_media_cache_limit_gb(settings: dict | None) -> int:
    return normalize_media_cache_limit_gb(
        (settings or {}).get(KEY_MEDIA_CACHE_LIMIT_GB, DEFAULT_MEDIA_CACHE_LIMIT_GB)
    )


# ----- Log levels -----

KEY_APP_LOG_LEVEL = "app_log_level"
KEY_FFMPEG_LOG_LEVEL = "ffmpeg_log_level"
KEY_MPV_LOG_LEVEL = "mpv_log_level"

LOG_LEVEL_DEBUG = "debug"
LOG_LEVEL_INFO = "info"
LOG_LEVEL_WARNING = "warning"
LOG_LEVEL_ERROR = "error"

DEFAULT_APP_LOG_LEVEL = LOG_LEVEL_DEBUG
DEFAULT_FFMPEG_LOG_LEVEL = LOG_LEVEL_ERROR
DEFAULT_MPV_LOG_LEVEL = LOG_LEVEL_INFO

LOG_LEVEL_LABELS: tuple[tuple[str, str], ...] = (
    (LOG_LEVEL_DEBUG, "Debug"),
    (LOG_LEVEL_INFO, "Info"),
    (LOG_LEVEL_WARNING, "Warning"),
    (LOG_LEVEL_ERROR, "Error"),
)

_FFMPEG_LEVEL_MAP = {
    LOG_LEVEL_DEBUG: "debug",
    LOG_LEVEL_INFO: "info",
    LOG_LEVEL_WARNING: "warning",
    LOG_LEVEL_ERROR: "error",
}


def normalize_log_level(value: object | None, *, default: str) -> str:
    text = str(value or "").strip().lower()
    aliases = {
        "warn": LOG_LEVEL_WARNING,
        "err": LOG_LEVEL_ERROR,
        "critical": LOG_LEVEL_ERROR,
        "fatal": LOG_LEVEL_ERROR,
        "verbose": LOG_LEVEL_DEBUG,
        "trace": LOG_LEVEL_DEBUG,
    }
    if text in (
        LOG_LEVEL_DEBUG,
        LOG_LEVEL_INFO,
        LOG_LEVEL_WARNING,
        LOG_LEVEL_ERROR,
    ):
        return text
    return aliases.get(text, default)


def load_app_log_level(settings: dict | None) -> str:
    return normalize_log_level(
        (settings or {}).get(KEY_APP_LOG_LEVEL), default=DEFAULT_APP_LOG_LEVEL
    )


def load_ffmpeg_log_level(settings: dict | None) -> str:
    return normalize_log_level(
        (settings or {}).get(KEY_FFMPEG_LOG_LEVEL), default=DEFAULT_FFMPEG_LOG_LEVEL
    )


def load_mpv_log_level(settings: dict | None) -> str:
    return normalize_log_level(
        (settings or {}).get(KEY_MPV_LOG_LEVEL), default=DEFAULT_MPV_LOG_LEVEL
    )


def ffmpeg_cli_loglevel(settings: dict | None = None) -> str:
    """Value for FFmpeg ``-loglevel``."""
    level = load_ffmpeg_log_level(settings)
    return _FFMPEG_LEVEL_MAP.get(level, "error")


def apply_app_log_level(level: object | None) -> None:
    """Reconfigure root logger level (immediate)."""
    import logging as _logging

    name = normalize_log_level(level, default=DEFAULT_APP_LOG_LEVEL)
    py_level = {
        LOG_LEVEL_DEBUG: _logging.DEBUG,
        LOG_LEVEL_INFO: _logging.INFO,
        LOG_LEVEL_WARNING: _logging.WARNING,
        LOG_LEVEL_ERROR: _logging.ERROR,
    }.get(name, _logging.DEBUG)
    root = _logging.getLogger()
    root.setLevel(py_level)
    for handler in root.handlers:
        try:
            handler.setLevel(py_level)
        except Exception:
            pass


# ----- Advanced -----

KEY_CONFIRM_BEFORE_DELETE = "confirm_before_delete"
DEFAULT_CONFIRM_BEFORE_DELETE = True

KEY_REMEMBER_LIBRARY_TAB = "remember_library_tab"
DEFAULT_REMEMBER_LIBRARY_TAB = True

# Classic List tables for Clips/Rendered — off by default (Kill List / Size picker).
KEY_LIBRARY_ALLOW_LIST_VIEW = "library_allow_list_view"
DEFAULT_LIBRARY_ALLOW_LIST_VIEW = False

KEY_SCREENSHOTS_FOLDER = "screenshots_folder"

# Legacy no-op key (Screenshots now always loads the full shelf lazily on tab open).
KEY_SCREENSHOTS_SHELF_LOAD = "screenshots_shelf_load"
SHOTS_SHELF_SCROLL = "scroll"
SHOTS_SHELF_FULL = "full"
DEFAULT_SCREENSHOTS_SHELF_LOAD = SHOTS_SHELF_SCROLL

SCREENSHOTS_SHELF_LOAD_LABELS: tuple[tuple[str, str], ...] = (
    (SHOTS_SHELF_SCROLL, "As you scroll (no lag on open)"),
    (SHOTS_SHELF_FULL, "Full shelf after launch (like v50)"),
)


def normalize_screenshots_shelf_load(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "lazy": SHOTS_SHELF_SCROLL,
        "viewport": SHOTS_SHELF_SCROLL,
        "progressive": SHOTS_SHELF_SCROLL,
        "on_scroll": SHOTS_SHELF_SCROLL,
        "as_you_scroll": SHOTS_SHELF_SCROLL,
        "v50": SHOTS_SHELF_FULL,
        "preload": SHOTS_SHELF_FULL,
        "background": SHOTS_SHELF_FULL,
        "complete": SHOTS_SHELF_FULL,
        "all": SHOTS_SHELF_FULL,
    }
    if text in (SHOTS_SHELF_SCROLL, SHOTS_SHELF_FULL):
        return text
    return aliases.get(text, DEFAULT_SCREENSHOTS_SHELF_LOAD)


def load_screenshots_shelf_load(settings: dict | None) -> str:
    return normalize_screenshots_shelf_load(
        (settings or {}).get(KEY_SCREENSHOTS_SHELF_LOAD, DEFAULT_SCREENSHOTS_SHELF_LOAD)
    )

KEY_HWDEC_PREVIEW = "hwdec_preview"
HWDEC_OFF = "no"
HWDEC_AUTO = "auto"
HWDEC_YES = "yes"
DEFAULT_HWDEC_PREVIEW = HWDEC_AUTO

HWDEC_LABELS: tuple[tuple[str, str], ...] = (
    (HWDEC_AUTO, "Auto"),
    (HWDEC_YES, "Force on"),
    (HWDEC_OFF, "Off (software)"),
)


def normalize_hwdec_preview(value: object | None) -> str:
    text = str(value or "").strip().lower().replace("-", "_")
    aliases = {
        "off": HWDEC_OFF,
        "software": HWDEC_OFF,
        "sw": HWDEC_OFF,
        "false": HWDEC_OFF,
        "0": HWDEC_OFF,
        "on": HWDEC_YES,
        "force": HWDEC_YES,
        "true": HWDEC_YES,
        "1": HWDEC_YES,
        "hw": HWDEC_YES,
        "hardware": HWDEC_YES,
    }
    if text in (HWDEC_OFF, HWDEC_AUTO, HWDEC_YES):
        return text
    return aliases.get(text, DEFAULT_HWDEC_PREVIEW)


def load_hwdec_preview(settings: dict | None) -> str:
    return normalize_hwdec_preview(
        (settings or {}).get(KEY_HWDEC_PREVIEW, DEFAULT_HWDEC_PREVIEW)
    )


def load_confirm_before_delete(settings: dict | None) -> bool:
    if KEY_CONFIRM_BEFORE_DELETE not in (settings or {}):
        return DEFAULT_CONFIRM_BEFORE_DELETE
    return bool((settings or {}).get(KEY_CONFIRM_BEFORE_DELETE))


def load_remember_library_tab(settings: dict | None) -> bool:
    if KEY_REMEMBER_LIBRARY_TAB not in (settings or {}):
        return DEFAULT_REMEMBER_LIBRARY_TAB
    return bool((settings or {}).get(KEY_REMEMBER_LIBRARY_TAB))


def load_library_allow_list_view(settings: dict | None) -> bool:
    if KEY_LIBRARY_ALLOW_LIST_VIEW not in (settings or {}):
        return DEFAULT_LIBRARY_ALLOW_LIST_VIEW
    return bool((settings or {}).get(KEY_LIBRARY_ALLOW_LIST_VIEW))


# Skip the grey #1e1e1e flash cover on immersive fullscreen enter/exit
# (same as STEEMPEG_FS_COVER=0). Stock default: on (Desktop + Portable).
# Settings key kept as test_new_fullscreen for existing settings.json.
KEY_TEST_NEW_FULLSCREEN = "test_new_fullscreen"
DEFAULT_TEST_NEW_FULLSCREEN = True


def load_test_new_fullscreen(settings: dict | None) -> bool:  # noqa: ARG001
    """Grey fullscreen cover workaround is retired; always skip it by default."""
    return DEFAULT_TEST_NEW_FULLSCREEN


# ----- Console mode / Deck gamepad (General → Shell) -----
# Stored as deck_controls for older settings.json. Default: on for steamdeck
# builds, off for Windows / Linux desktop.
# deck_controls_style: "simple" (D-pad highlight) or "actions" (shortcut map).

KEY_DEV_MODE = "dev_mode"
KEY_DEV_SNIPER_SENSOR = "dev_sniper_sensor"
KEY_STEEMPEG_PRO = "steempeg_pro"
KEY_DECK_CONTROLS = "deck_controls"
KEY_DECK_CONTROLS_STYLE = "deck_controls_style"
DECK_STYLE_SIMPLE = "simple"
DECK_STYLE_ACTIONS = "actions"
DEFAULT_DEV_MODE = False
DEFAULT_DEV_SNIPER_SENSOR = False
DEFAULT_STEEMPEG_PRO = False


def default_deck_controls() -> bool:
    """Steam Deck builds → Console on; Windows / Linux → off."""
    try:
        from steempeg.ui.shell_chooser import is_steamdeck_build

        return bool(is_steamdeck_build())
    except Exception:
        return False


DEFAULT_DECK_CONTROLS = False  # used only when platform probe fails mid-normalize


def normalize_dev_mode(value: object | None) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return DEFAULT_DEV_MODE


def load_dev_mode(settings: dict | None) -> bool:
    return normalize_dev_mode((settings or {}).get(KEY_DEV_MODE, DEFAULT_DEV_MODE))


def normalize_steempeg_pro(value: object | None) -> bool:
    """Steempeg PRO brand / seed gate (v50 draft — free unlock later)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on", "pro"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return DEFAULT_STEEMPEG_PRO


def load_steempeg_pro(settings: dict | None) -> bool:
    return normalize_steempeg_pro(
        (settings or {}).get(KEY_STEEMPEG_PRO, DEFAULT_STEEMPEG_PRO)
    )


def resolve_steempeg_pro(settings: dict | None = None) -> bool:
    """Env ``STEEMPEG_PRO=1`` wins; else settings / on-disk cache prefs."""
    import os

    env = os.environ.get("STEEMPEG_PRO", "").strip().lower()
    if env in ("1", "true", "yes", "on", "pro"):
        return True
    if env in ("0", "false", "no", "off"):
        return False
    if settings is not None:
        return load_steempeg_pro(settings)
    try:
        from steempeg.infra.paths import get_save_directory
        from steempeg.infra import cache as _cache

        path = os.path.join(get_save_directory(), "cache", "settings.json")
        if os.path.isfile(path):
            return load_steempeg_pro(_cache.read_json(path) or {})
    except Exception:
        pass
    return DEFAULT_STEEMPEG_PRO


def normalize_dev_sniper_sensor(value: object | None) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off", ""):
        return False
    return DEFAULT_DEV_SNIPER_SENSOR


def load_dev_sniper_sensor(settings: dict | None) -> bool:
    """Hover tip PyAV/DISK sensor — stock off; Dev Tools opt-in."""
    return normalize_dev_sniper_sensor(
        (settings or {}).get(KEY_DEV_SNIPER_SENSOR, DEFAULT_DEV_SNIPER_SENSOR)
    )


def normalize_deck_controls(value: object | None) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    if text == "":
        return default_deck_controls()
    return default_deck_controls()


def load_deck_controls(settings: dict | None) -> bool:
    """Console mode — missing key uses platform default (Deck on / desktop off)."""
    settings = settings or {}
    if KEY_DECK_CONTROLS not in settings:
        return default_deck_controls()
    return normalize_deck_controls(settings.get(KEY_DECK_CONTROLS))


def normalize_deck_controls_style(value: object | None) -> str:
    """``simple`` walks a highlight. ``actions`` is the shortcut map."""
    text = str(value or "").strip().lower()
    if text in ("actions", "action", "full", "advanced", "map"):
        return DECK_STYLE_ACTIONS
    return DECK_STYLE_SIMPLE


def load_deck_controls_style(settings: dict | None) -> str:
    """Missing key is Simple. The shortcut map is the explicit choice."""
    settings = settings or {}
    if KEY_DECK_CONTROLS_STYLE not in settings:
        return DECK_STYLE_SIMPLE
    return normalize_deck_controls_style(settings.get(KEY_DECK_CONTROLS_STYLE))


def _settings_for_deck(app=None) -> dict:
    """Live app settings, or the cache file when the caller has no app."""
    if app is not None and hasattr(app, "load_user_settings"):
        try:
            data = app.load_user_settings() or {}
            if isinstance(data, dict):
                return data
        except Exception:
            return {}
    try:
        from steempeg.infra.paths import get_save_directory
        from steempeg.infra import cache as _cache

        path = os.path.join(get_save_directory(), "cache", "settings.json")
        if os.path.isfile(path):
            data = _cache.read_json(path) or {}
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def deck_style_is_simple(settings: dict | None = None, *, app=None) -> bool:
    """True when Console mode should move a highlight instead of firing shortcuts."""
    if settings is None:
        settings = _settings_for_deck(app)
    return load_deck_controls_style(settings) == DECK_STYLE_SIMPLE


def deck_controls_enabled(settings: dict | None = None, *, app=None) -> bool:
    """Console / Dev-pad actions — Console mode opt-in or Developer mode (QA)."""
    if settings is None:
        settings = {}
        if app is not None and hasattr(app, "load_user_settings"):
            try:
                settings = app.load_user_settings() or {}
            except Exception:
                settings = {}
    if load_deck_controls(settings):
        return True
    if load_dev_mode(settings):
        return True
    return False


def normalize_screenshots_folder(value: object | None) -> str:
    from steempeg.infra.paths import format_display_path

    return format_display_path(str(value or ""))


def default_screenshots_dir() -> str:
    from steempeg.infra.paths import format_display_path, get_save_directory

    path = format_display_path(os.path.join(get_save_directory(), "Screenshots"))
    if not os.path.isdir(path):
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            logging.exception("Could not create screenshots dir %s", path)
    return path


def resolve_screenshots_folder(settings: dict | None) -> str:
    folder = normalize_screenshots_folder((settings or {}).get(KEY_SCREENSHOTS_FOLDER))
    if folder and os.path.isdir(folder):
        return folder
    if folder:
        try:
            os.makedirs(folder, exist_ok=True)
            if os.path.isdir(folder):
                return folder
        except OSError:
            logging.warning("Could not create screenshots folder %s", folder)
    return default_screenshots_dir()


# Live values used by FFmpeg CLI / MPV create (updated at startup + Settings Save).
_runtime_ffmpeg_loglevel = "error"
_runtime_mpv_loglevel = DEFAULT_MPV_LOG_LEVEL
_runtime_hwdec = DEFAULT_HWDEC_PREVIEW
_runtime_marker_trim_ms = DEFAULT_MARKER_TRIM_OFFSET_MS
_runtime_marker_jump_ms = DEFAULT_MARKER_JUMP_OFFSET_MS
_runtime_trim_button_ms = DEFAULT_TRIM_BUTTON_OFFSET_MS
_runtime_markers_on_strip = DEFAULT_MARKERS_ON_STRIP
_runtime_test_new_fullscreen = DEFAULT_TEST_NEW_FULLSCREEN


def configure_runtime_prefs(settings: dict | None = None) -> None:
    """Apply log / hwdec / marker-trim / date prefs for the live process."""
    global _runtime_ffmpeg_loglevel, _runtime_mpv_loglevel
    global _runtime_hwdec, _runtime_marker_trim_ms
    global _runtime_marker_jump_ms, _runtime_trim_button_ms
    global _runtime_markers_on_strip
    global _runtime_test_new_fullscreen
    settings = settings or {}
    apply_app_log_level(load_app_log_level(settings))
    _runtime_ffmpeg_loglevel = ffmpeg_cli_loglevel(settings)
    try:
        from steempeg.infra.logging import set_ffmpeg_cli_loglevel

        set_ffmpeg_cli_loglevel(_runtime_ffmpeg_loglevel)
    except Exception:
        pass
    _runtime_mpv_loglevel = load_mpv_log_level(settings)
    try:
        from steempeg.infra.logging import set_media_log_level

        set_media_log_level(_runtime_mpv_loglevel)
    except Exception:
        pass
    _runtime_hwdec = load_hwdec_preview(settings)
    _runtime_marker_trim_ms = load_marker_trim_offset_ms(settings)
    _runtime_marker_jump_ms = load_marker_jump_offset_ms(settings)
    _runtime_trim_button_ms = load_trim_button_offset_ms(settings)
    _runtime_markers_on_strip = load_markers_on_strip(settings)
    _runtime_test_new_fullscreen = load_test_new_fullscreen(settings)
    try:
        from steempeg.infra.locale_time import configure_display_time

        configure_display_time(settings)
    except Exception:
        logging.exception("configure_display_time failed")


def immersive_transition_cover_enabled() -> bool:
    """Whether the grey fullscreen enter/exit cover should show.

    Env STEEMPEG_FS_COVER overrides the Settings toggle (0=off, 1=on).
    """
    raw = (os.environ.get("STEEMPEG_FS_COVER") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return not bool(_runtime_test_new_fullscreen)


def current_mpv_loglevel() -> str:
    return _runtime_mpv_loglevel or DEFAULT_MPV_LOG_LEVEL


def current_hwdec_preview() -> str:
    return _runtime_hwdec or DEFAULT_HWDEC_PREVIEW


def current_marker_trim_offset_ms() -> int:
    return int(_runtime_marker_trim_ms or 0)


def current_trim_start_offset_ms() -> int:
    """Return configured lead-in (ms) applied when creating a new Trim."""
    return current_marker_trim_offset_ms()


def current_marker_jump_offset_ms() -> int:
    """Return configured lead-in (ms) applied when clicking a timeline marker."""
    return int(_runtime_marker_jump_ms)


def current_trim_button_offset_ms() -> int:
    """Return configured lead-in (ms) applied when clicking the Trim button."""
    return int(_runtime_trim_button_ms)


def current_markers_on_strip() -> bool:
    return bool(_runtime_markers_on_strip)


def set_markers_on_strip(enabled: object | None) -> bool:
    """Update the live overlay flag (Settings preview / Save)."""
    global _runtime_markers_on_strip
    _runtime_markers_on_strip = normalize_markers_on_strip(enabled)
    return _runtime_markers_on_strip
