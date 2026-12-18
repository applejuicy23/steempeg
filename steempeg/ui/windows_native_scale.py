"""Opt-in live Qt DPI scaling for the tested Windows and Linux builds."""
from __future__ import annotations

import ctypes
import logging
import math
import os
import platform
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from PySide6 import QtGui
from PySide6.QtCore import QEvent, QLibraryInfo, QRect, QSize, Qt, qVersion
from shiboken6 import isValid

from steempeg.ui.app_events import install_app_filter, remove_app_filter
from steempeg.ui.interface_scale import InterfaceScale, InterfaceScaleController

_LOG = logging.getLogger(__name__)
_TESTED_QT_VERSIONS = {
    "win32": {"6.11.2"},
    "linux": {"6.11.1", "6.11.2", "6.12.0", "6.12.1"},
}
_SET_GLOBAL_FACTOR_WINDOWS = "?setGlobalFactor@QHighDpiScaling@@SAXN@Z"
_SET_GLOBAL_FACTOR_LINUX = "_ZN15QHighDpiScaling15setGlobalFactorEd"


def install_native_scale(app, startup_percent, steps):
    """Resolve Qt's private global-factor setter before installing live-scale keys."""
    if (platform.machine().lower() not in ("amd64", "x86_64")
            or qVersion() not in _TESTED_QT_VERSIONS.get(sys.platform, ())):
        _LOG.warning("Native live DPI disabled: unsupported Qt %s / %s / %s",
                     qVersion(), app.platformName(), platform.machine())
        return None

    if sys.platform == "win32":
        if app.platformName() != "windows":
            _LOG.warning("Native live DPI disabled: unsupported Qt platform %s", app.platformName())
            return None
        library_path = Path(QtGui.__file__).with_name("Qt6Gui.dll")
        symbol = _SET_GLOBAL_FACTOR_WINDOWS
    else:
        if app.platformName() not in ("xcb", "wayland", "offscreen"):
            _LOG.warning("Native live DPI disabled: unsupported Qt platform %s", app.platformName())
            return None
        library_path = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.LibrariesPath))
        library_path /= "libQt6Gui.so.6"
        symbol = _SET_GLOBAL_FACTOR_LINUX

    try:
        library = ctypes.CDLL(str(library_path))
        setter = getattr(library, symbol)
        setter.argtypes = [ctypes.c_double]
        setter.restype = None
    except (OSError, AttributeError) as exc:
        _LOG.warning("Native live DPI disabled: Qt export unavailable from %s (%s)",
                     library_path, exc)
        return None

    baseline = 1.0
    if not startup_percent:
        try:
            baseline = float(os.environ.get("QT_SCALE_FACTOR", "1"))
        except ValueError:
            baseline = 1.0
        if not math.isfinite(baseline) or baseline <= 0:
            baseline = 1.0
    return WindowsNativeScale(app, startup_percent, steps, setter, baseline)


class WindowsNativeScale(InterfaceScaleController):
    def __init__(self, app, startup_percent, steps, set_global_factor, baseline):
        super().__init__(startup_percent, steps, app)
        self._app = app
        self._set_global_factor = set_global_factor
        self._baseline = baseline
        self._enabled = True
        self.is_applying = False
        self.hold_video_for_scale = nullcontext
        install_app_filter(app, self, QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
        _LOG.info("Native live DPI experiment active at %d%% (Qt %s)", self.scale.percent, qVersion())

    def eventFilter(self, obj, event):
        if (not self._enabled or not self.shortcuts_enabled
                or event.type() not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)):
            return False
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if sys.platform == "linux":
            mods &= ~Qt.KeyboardModifier.GroupSwitchModifier
        ctrl = Qt.KeyboardModifier.ControlModifier
        if mods not in (ctrl, ctrl | Qt.KeyboardModifier.ShiftModifier):
            return False
        key = event.key()
        plus_keys = (Qt.Key.Key_Plus, Qt.Key.Key_Equal)
        minus_keys = (Qt.Key.Key_Minus,)
        if sys.platform == "linux":
            minus_keys += (Qt.Key.Key_Underscore,)
        if key not in plus_keys + minus_keys:
            return False
        if event.type() == QEvent.Type.KeyPress:
            self.step(-1 if key in minus_keys else 1)
        event.accept()
        return True

    def _apply(self):
        previous, target = self.scale.percent, self._target
        if not self._enabled or target == previous:
            return
        started = time.perf_counter()
        windows, visible = self._snapshot_windows()
        # Keep the old frame on screen until Qt geometry and shell layout agree.
        paused = [
            widget for _, widget, _, _, _, _ in visible
            if widget is not None and widget.updatesEnabled()
        ]
        with self.hold_video_for_scale():
            self.is_applying = True
            try:
                for widget in paused:
                    widget.setUpdatesEnabled(False)
                self._change_scale(previous, target, windows, visible)
            finally:
                self.is_applying = False
                for widget in paused:
                    if isValid(widget):
                        widget.setUpdatesEnabled(True)
        if self.scale.percent == target:
            _LOG.info("Native live DPI applied: %d%% in %.1f ms",
                      target, (time.perf_counter() - started) * 1000)

    def _change_scale(self, previous, target, windows, visible):
        try:
            self._apply_native_factor(previous, target, windows, visible)
        except Exception:
            self._enabled = False
            remove_app_filter(self._app, self)
            _LOG.exception("Native live DPI failed at %d%%; disabling the experiment", target)
            try:
                self._apply_native_factor(previous, previous, windows, visible, verify=False)
                if self.is_applying:
                    self.changed.emit(self.scale)
            except Exception:
                _LOG.exception("Native live DPI rollback failed; restart in regular mode")
            return
        self.scale = InterfaceScale(target, target)
        self.changed.emit(self.scale)

    def _snapshot_windows(self):
        windows = self._app.allWindows()
        widgets = {
            widget.windowHandle(): widget for widget in self._app.topLevelWidgets()
            if widget.windowHandle() is not None
        }
        visible = []
        for window in windows:
            screen = window.screen()
            if screen is None or not window.isVisible():
                continue
            preserve_frame = (
                window.isTopLevel() and window.windowState() == Qt.WindowState.WindowNoState
                and window.type() in (Qt.WindowType.Window, Qt.WindowType.Dialog, Qt.WindowType.Tool)
            )
            frame = None
            fills_work_area = False
            if preserve_frame:
                frame = QRect(window.geometry())
                if sys.platform == "linux":
                    # The frameless Linux shell fills the work area without a maximized state.
                    area = screen.availableGeometry()
                    fills_work_area = all(
                        abs(edge - bound) <= 1
                        for edge, bound in zip(frame.getRect(), area.getRect())
                    )
                frame.translate(-screen.geometry().topLeft())
            visible.append((
                window, widgets.get(window), screen, window.devicePixelRatio(),
                frame, fills_work_area,
            ))
        return windows, visible

    def _apply_native_factor(self, previous, target, windows, visible, *, verify=True):
        from PySide6.QtWidgets import QDialog

        from steempeg.ui.main_window import MainWindow
        from steempeg.ui.widgets.dialog_chrome import center_dialog_on_host

        main_window_type = MainWindow

        factor = target / previous
        self._set_global_factor(self._baseline * target / 100)
        for window in windows:
            if isValid(window) and window.screen() is not None:
                # The private setter refreshes QScreen. Existing QWindows still
                # cache their DPR until Qt's screen-change handler refreshes it.
                window.screenChanged.emit(window.screen())

        for window, widget, screen, _, frame, fills_work_area in visible:
            if not isValid(window) or not window.isVisible():
                continue
            if widget is not None and not isValid(widget):
                widget = None
            immersive = getattr(widget, "_immersive_chrome_mode", None) == "nt_geom"
            is_max_or_fs = bool(
                window.windowState()
                & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen)
            )
            if immersive or (widget is not None and is_max_or_fs):
                # Never raise minimumSize above stale widget.size() before the
                # post-DPI logical resize settles: QWidget::setMinimumSize calls
                # resize() -> SetWindowPos() and shrinks maximized Win32 HWNDs.
                live_screen = window.screen() or screen
                new_min = (
                    widget.compute_live_scale_minimum(live_screen, max_bounds=window.size())
                    if widget is not None and isinstance(widget, main_window_type)
                    else None
                )
                if widget is not None and new_min is not None:
                    cur = widget.minimumSize()
                    shrunk = QSize(min(cur.width(), new_min[0]), min(cur.height(), new_min[1]))
                    if shrunk != cur:
                        widget.setMinimumSize(shrunk)
                if widget is not None:
                    if sys.platform == "win32":
                        # The OS owns physical bounds; deliver logical resize without SetWindowPos.
                        if widget.size() != window.size():
                            self._app.sendEvent(
                                window, QtGui.QResizeEvent(window.size(), widget.size())
                            )
                    else:
                        widget.resize(window.size())
                    if new_min is not None:
                        widget.refresh_live_scale_minimum(live_screen, max_bounds=widget.size())
                    if immersive:
                        widget._immersive_saved_min_size = widget.minimumSize()
            else:
                if isinstance(widget, main_window_type):
                    widget.refresh_live_scale_minimum(window.screen() or screen)
                if frame is not None and window.screen() == screen:
                    origin = screen.geometry().topLeft()
                    avail = screen.availableGeometry()
                    host = widget if widget is not None else window
                    if fills_work_area:
                        geometry = avail
                    else:
                        min_w = max(0, host.minimumWidth())
                        min_h = max(0, host.minimumHeight())
                        if isinstance(widget, QDialog):
                            max_w = max(min_w, host.maximumWidth())
                            max_h = max(min_h, host.maximumHeight())
                            w = min(
                                avail.width(),
                                max(min_w, min(max_w, round(frame.width() / factor))),
                            )
                            h = min(
                                avail.height(),
                                max(min_h, min(max_h, round(frame.height() / factor))),
                            )
                            cx = frame.x() + frame.width() / 2.0
                            cy = frame.y() + frame.height() / 2.0
                            gx = origin.x() + round(cx / factor - w / 2.0)
                            gy = origin.y() + round(cy / factor - h / 2.0)
                        else:
                            w = min(avail.width(), max(min_w, round(frame.width() / factor)))
                            h = min(avail.height(), max(min_h, round(frame.height() / factor)))
                            gx = origin.x() + round(frame.x() / factor)
                            gy = origin.y() + round(frame.y() / factor)
                        gx = max(avail.left(), min(gx, avail.right() - w + 1))
                        gy = max(avail.top(), min(gy, avail.bottom() - h + 1))
                        geometry = QRect(gx, gy, w, h)
                    host.setGeometry(geometry)
                    # At the logical minimum QWidget can skip the resize entirely.
                    # The HWND then still clips the new backing store at the old DPI.
                    if (sys.platform == "win32" and widget is not None
                            and window.geometry() != widget.geometry()):
                        window.setGeometry(widget.geometry())
            window.requestUpdate()

        # Re-center unmovable modal dialogs after the main window finishes resizing.
        for window, widget, _, _, _, _ in visible:
            if (
                widget is None
                or not isValid(widget)
                or not isValid(window)
                or not window.isVisible()
                or not getattr(widget, "_live_scale_keep_centered", False)
            ):
                continue
            center_dialog_on_host(widget)
            if sys.platform == "win32" and window.geometry() != widget.geometry():
                window.setGeometry(widget.geometry())
            window.requestUpdate()

        for window, _, screen, dpr, _, _ in visible:
            if not isValid(window) or not window.isVisible():
                continue
            if sys.platform == "win32" and not window.isTopLevel():
                self._sync_native_child(window)
            if (verify and window.screen() == screen
                    and not math.isclose(window.devicePixelRatio(), dpr * factor, abs_tol=0.01)):
                raise RuntimeError(
                    f"{window.objectName() or window.title()!r}: window DPR "
                    f"{window.devicePixelRatio():.3f}, expected {dpr * factor:.3f}"
                )

    @staticmethod
    def _sync_native_child(window):
        """Reposition native children such as mpv after their parent has settled."""
        from PySide6.QtWidgets import QWidget

        child = QWidget.find(int(window.winId()))
        if child is None or child.windowHandle() != window:
            return
        parent = child.nativeParentWidget()
        if parent is None:
            return
        # Non-native containers between the video and the HWND contribute
        # offsets even when the video's widget-local rectangle hasn't changed.
        rect = QRect(child.mapTo(parent, child.rect().topLeft()), child.size())
        if window.geometry() != rect:
            window.setGeometry(rect)
