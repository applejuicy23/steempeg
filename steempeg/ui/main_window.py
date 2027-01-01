"""The main application window, replacing the runtime-loaded smpegui13.ui.

Wraps the pyside6-uic-generated Ui_Dialog so the rest of the app keeps using
self.ui.<widget_name> exactly as it did under QUiLoader. setupUi() builds the
widgets and parents them to this window; we then mirror them as attributes so
existing references (self.ui.table_clips, self.ui.combo_quality, ...) resolve.

On Linux we use QWidget (not QDialog): Wayland/KDE often never maps a QDialog
toplevel to the screen even when Qt reports visible=True.
"""
import sys

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import QDialog, QWidget

from steempeg.ui.main_window_ui import Ui_Dialog
from steempeg.ui.window_chrome import (
    handle_native_event,
    install_title_bar,
    poke_frame,
    refresh_dwm_chrome,
    refresh_traffic_lights_under_cursor,
    soft_full_redraw,
)


def _restore_shell_splitter_cursors() -> None:
    """Re-apply ←‖→ on splitter handles after minimize/restore / DWM redraw."""
    try:
        from steempeg.ui.portable_splitter_reveal import restore_shell_splitter_cursors

        restore_shell_splitter_cursors()
    except Exception:
        pass


_WindowBase = QDialog if sys.platform == "win32" else QWidget


class MainWindow(_WindowBase):
    def __init__(self, parent=None, app_host=None):
        super().__init__(parent)
        if sys.platform == "win32":
            # Seal before setupUi/install_title_bar so nothing can map a premature
            # native frame while the launch splash is up (cleared at reveal time).
            self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self._app_host = app_host
        self._ui = Ui_Dialog()
        self._ui.setupUi(self)

        # Mirror every widget built by setupUi onto the window itself, matching
        # the old QUiLoader behaviour (self.ui.<objectName> attribute access).
        for name, obj in vars(self._ui).items():
            if name.startswith("_"):
                continue
            setattr(self, name, obj)

        install_title_bar(self)

        # Frameless + DWM: aggressive shrink-to-min can leave a translucent
        # "ghost" copy of the chrome over the player. Clear after resize settles.
        # Use soft redraw only — force_full_redraw's 1px SetWindowPos re-enters
        # resizeEvent and can spawn more ghosts (especially with Render Queue open).
        self._dwm_ghost_timer = QTimer(self)
        self._dwm_ghost_timer.setSingleShot(True)
        self._dwm_ghost_timer.setInterval(120)
        self._dwm_ghost_timer.timeout.connect(self._clear_dwm_resize_ghost)
        self._dwm_redrawing = False

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange:
            tb = getattr(self, "title_bar", None)
            if tb is not None:
                tb.sync_window_state()
                QTimer.singleShot(0, tb.reset_traffic_lights)
                QTimer.singleShot(0, lambda: refresh_traffic_lights_under_cursor(self))
            # Windows re-adds the native caption on maximize/restore — re-trigger
            # WM_NCCALCSIZE so our frameless client area stays caption-free.
            poke_frame(self)
            refresh_dwm_chrome(self)
            if sys.platform == "win32" and not getattr(
                self, "_suppress_dwm_ghost_timer", False
            ):
                self._dwm_ghost_timer.start()
            # Buffering / screenshot toast are separate Tool windows — they do not
            # minimize with us. Hide them whenever the shell is minimized.
            host = self._app_host
            if self.isMinimized() and host is not None and hasattr(
                host, "hide_floating_overlays"
            ):
                host.hide_floating_overlays()
            elif not self.isMinimized():
                # Minimize/restore often strips SplitHCursor from handles.
                QTimer.singleShot(0, _restore_shell_splitter_cursors)
                QTimer.singleShot(50, _restore_shell_splitter_cursors)
        elif event.type() == QEvent.Type.ActivationChange:
            # Inactive shell often skips enter/leave on the dots until click —
            # re-evaluate under the cursor when focus returns (or is lost).
            QTimer.singleShot(0, lambda: refresh_traffic_lights_under_cursor(self))
            if self.isActiveWindow() and not self.isMinimized():
                QTimer.singleShot(0, _restore_shell_splitter_cursors)
        super().changeEvent(event)

    def hideEvent(self, event):
        host = self._app_host
        if host is not None and hasattr(host, "hide_floating_overlays"):
            host.hide_floating_overlays()
        super().hideEvent(event)

    def showEvent(self, event):
        refresh_dwm_chrome(self)
        handle = self.windowHandle()
        if handle is not None and handle is not getattr(self, "_density_window", None):
            self._density_window = handle
            handle.screenChanged.connect(self._watch_density_screen)
            self._watch_density_screen(handle.screen())
        else:
            self._refresh_screen_density()
        QTimer.singleShot(0, lambda: refresh_traffic_lights_under_cursor(self))
        QTimer.singleShot(0, _restore_shell_splitter_cursors)
        super().showEvent(event)

    def _watch_density_screen(self, screen):
        previous = getattr(self, "_density_screen", None)
        if previous is not None and previous is not screen:
            try:
                previous.geometryChanged.disconnect(self._refresh_screen_density)
            except RuntimeError:
                pass  # Qt already destroyed a disconnected display.
        if screen is not None and screen is not previous:
            screen.geometryChanged.connect(self._refresh_screen_density)
        self._density_screen = screen
        self._refresh_screen_density()

    def _refresh_screen_density(self):
        host = self._app_host
        if host is not None and hasattr(host, "on_main_window_resized"):
            host.on_main_window_resized()

    def compute_live_scale_minimum(self, screen, *, max_bounds=None) -> tuple[int, int]:
        from steempeg.ui.layout_defaults import desktop_shell_minimum_size

        mw, mh = desktop_shell_minimum_size(
            screen.availableGeometry(),
            screen=screen,
            portable=getattr(self._app_host, "_portable_shell", False),
        )
        if max_bounds is not None:
            bw = int(max_bounds.width()) if hasattr(max_bounds, "width") else 0
            bh = int(max_bounds.height()) if hasattr(max_bounds, "height") else 0
            if bw > 0:
                mw = min(mw, bw)
            if bh > 0:
                mh = min(mh, bh)
        return int(mw), int(mh)

    def refresh_live_scale_minimum(self, screen, *, max_bounds=None) -> None:
        self.setMinimumSize(*self.compute_live_scale_minimum(screen, max_bounds=max_bounds))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "_dwm_redrawing", False):
            return
        host = self._app_host
        if host is not None and hasattr(host, "on_main_window_resized"):
            host.on_main_window_resized()
        if sys.platform == "win32" and not getattr(self, "_suppress_dwm_ghost_timer", False):
            self._dwm_ghost_timer.start()

    def _clear_dwm_resize_ghost(self) -> None:
        if sys.platform != "win32":
            return
        if not self.isVisible() or self.isMinimized():
            return
        if self._dwm_redrawing:
            return
        self._dwm_redrawing = True
        try:
            refresh_dwm_chrome(self)
            soft_full_redraw(self)
            tb = getattr(self, "title_bar", None)
            if tb is not None and hasattr(tb, "reset_traffic_lights"):
                tb.reset_traffic_lights()
            refresh_traffic_lights_under_cursor(self)
            _restore_shell_splitter_cursors()
        finally:
            # Clear on next tick so any late resize from RedrawWindow is ignored.
            QTimer.singleShot(0, self._end_dwm_redraw)

    def _end_dwm_redraw(self) -> None:
        self._dwm_redrawing = False

    def nativeEvent(self, eventType, message):
        result = handle_native_event(self, eventType, message)
        if result is not None:
            return result
        return super().nativeEvent(eventType, message)

    def closeEvent(self, event):
        host = self._app_host
        if host is not None and hasattr(host, "closeEvent"):
            host.closeEvent(event)
        else:
            super().closeEvent(event)
