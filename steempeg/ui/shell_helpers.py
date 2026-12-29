"""Shared shell helpers and base QSS snippets extracted from ``steempeg.app``."""
from __future__ import annotations

from PySide6.QtCore import Qt

from steempeg.infra import paths


def get_resource_path(relative_path):
    """Return the resolved path for a bundled or workspace resource file."""
    return paths.get_resource_path(relative_path)


def _launch_splash_progress(percent: float, status: str | None = None) -> None:
    """Safe mid-constructor splash update (no-op if splash is off / closed)."""
    try:
        from steempeg.ui.launch_splash import update_launch_splash

        update_launch_splash(percent, status)
    except Exception:
        pass


def _splash_keepalive() -> None:
    """Keep Preparing spinner moving during blocking startup work."""
    try:
        from steempeg.ui.launch_splash import launch_splash_keepalive

        launch_splash_keepalive()
    except Exception:
        pass


def _seal_offscreen(widget) -> None:
    """Unparent without mapping a captioned «Steempeg» window.

    A parentless QWidget is a real window, and Windows titles it with the
    application name. The launch splash is already up while the shell is
    assembled, so that window appears beside the loading card. Hide and
    WA_DontShowOnScreen first. Clear the attribute with ``_unseal_offscreen``
    after the widget has a parent again, before anything calls show().
    """
    if widget is None:
        return
    try:
        widget.hide()
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        widget.setParent(None)
    except RuntimeError:
        return


def _unseal_offscreen(widget) -> None:
    """Let a sealed widget map once it sits inside a real parent."""
    if widget is None:
        return
    try:
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
    except RuntimeError:
        return


def _is_enabled_setting(value) -> bool:
    """Parse settings flag values that may arrive as bool/str/int."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return False


_PLAYBACK_BUTTONS_QSS = """
QPushButton#btn_play, QPushButton#btn_skip_back, QPushButton#btn_skip_forward {
    background-color: transparent;
    border: none;
    outline: none;
    padding: 0px;
    margin: 0px;
}
QPushButton#btn_play:hover, QPushButton#btn_skip_back:hover, QPushButton#btn_skip_forward:hover,
QPushButton#btn_play:pressed, QPushButton#btn_skip_back:pressed, QPushButton#btn_skip_forward:pressed,
QPushButton#btn_play:focus, QPushButton#btn_skip_back:focus, QPushButton#btn_skip_forward:focus {
    background-color: transparent;
    border: none;
    outline: none;
}
"""

_PLAYER_SLIDER_QSS = """
QSlider#slider_timeline::groove:horizontal {
    border-radius: 2px;
    height: 4px;
    background: rgba(255, 255, 255, 50);
}
QSlider#slider_timeline {
    margin-left: 15px;
    margin-right: 5px;
}
QSlider#slider_timeline::sub-page:horizontal {
    background: #1a9fff;
    border-radius: 2px;
}
QSlider#slider_timeline::handle:horizontal {
    background: #ffffff;
    width: 12px;
    height: 12px;
    margin: -4px 0;
    border-radius: 6px;
}
QSlider#slider_timeline::handle:horizontal:hover {
    background: #1a9fff;
}
"""
