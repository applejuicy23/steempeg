"""Immersive chrome without Qt showFullScreen() or setWindowFlags ping-pong on Windows.

On Windows we strip the native caption via Win32 so Qt never hides/recreates the
top-level window. Other platforms fall back to FramelessWindowHint.
"""
import ctypes
import os

from PySide6.QtCore import Qt

GWL_STYLE = -16
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
SWP_FRAMECHANGED = 0x0020
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004

# Hide caption + system menu only — keep MIN/MAX box styles so Aero Snap & animations work.
_CAPTION_ONLY_MASK = WS_CAPTION | WS_SYSMENU
_BORDERLESS_MASK = WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX


def _hwnd(widget):
    return int(widget.winId())


_SW_SHOWNORMAL = 1
_SW_SHOWMAXIMIZED = 3
_MONITOR_DEFAULTTONEAREST = 2


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_uint),
        ("flags", ctypes.c_uint),
        ("showCmd", ctypes.c_uint),
        ("ptMinPosition", _POINT),
        ("ptMaxPosition", _POINT),
        ("rcNormalPosition", _RECT),
    ]


def win32_unmaximize_to_rect(widget, x, y, w, h, *, work_offset=(0, 0)):
    """Drop the maximize state while setting the *normal* geometry directly to the
    target rect — avoids the intermediate small-window paint that leaves a ghost."""
    hwnd = _hwnd(widget)
    ox, oy = int(work_offset[0]), int(work_offset[1])
    wp = _WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
    ctypes.windll.user32.GetWindowPlacement(hwnd, ctypes.byref(wp))
    wp.showCmd = _SW_SHOWNORMAL
    wp.rcNormalPosition = _RECT(
        int(x) - ox, int(y) - oy, int(x + w) - ox, int(y + h) - oy
    )
    ctypes.windll.user32.SetWindowPlacement(hwnd, ctypes.byref(wp))


def win32_maximize(widget) -> bool:
    """Maximize via ``ShowWindow(SW_MAXIMIZE)`` without shrinking to ``rcNormalPosition``."""
    try:
        ctypes.windll.user32.ShowWindow(_hwnd(widget), _SW_SHOWMAXIMIZED)
        return True
    except Exception:
        return False


def win32_get_placement(widget):
    """Snapshot WINDOWPLACEMENT: show state *and* restore rect in one struct."""
    try:
        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
        if not ctypes.windll.user32.GetWindowPlacement(_hwnd(widget), ctypes.byref(wp)):
            return None
        return wp
    except Exception:
        return None


def win32_set_placement(widget, placement) -> bool:
    """Apply a saved WINDOWPLACEMENT.

    Windows applies ``rcNormalPosition`` and ``showCmd`` together, so a window
    going back to maximized is never painted at its (small) restore size on the
    way — which is what ``setGeometry(restore_rect)`` + ``showMaximized()`` does.
    """
    if placement is None:
        return False
    try:
        placement.length = ctypes.sizeof(_WINDOWPLACEMENT)
        return bool(
            ctypes.windll.user32.SetWindowPlacement(_hwnd(widget), ctypes.byref(placement))
        )
    except Exception:
        return False


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_ulong),
    ]


def win32_monitor_info(widget):
    """Return physical-pixel ``(rcMonitor, rcWork)`` rects for the window's screen."""
    hwnd = _hwnd(widget)
    hmon = ctypes.windll.user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    if not ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        return None
    return info.rcMonitor, info.rcWork


def win32_monitor_bounds(widget):
    """Physical-pixel monitor rect for the window's screen (avoids Qt logical/DPI mismatch)."""
    info = win32_monitor_info(widget)
    if info is None:
        return None
    r, _work = info
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def win32_set_bounds(widget, x, y, w, h):
    ctypes.windll.user32.SetWindowPos(
        _hwnd(widget), 0, int(x), int(y), int(w), int(h),
        SWP_NOZORDER | SWP_FRAMECHANGED,
    )


def _restore_saved_min_size(window, saved_min, *, clamp_to_window: bool) -> None:
    """Restore saved minimumSize without shrinking a maximized HWND under Qt Live DPI."""
    if saved_min is None:
        return
    try:
        target = saved_min
        if clamp_to_window and window.width() > 0 and window.height() > 0:
            from PySide6.QtCore import QSize

            target = QSize(
                min(int(saved_min.width()), int(window.width())),
                min(int(saved_min.height()), int(window.height())),
            )
        if target != window.minimumSize():
            window.setMinimumSize(target)
    except Exception:
        pass


def enter_immersive_chrome(window, screen_geometry):
    """Hide the native title bar. State is stored on *window*."""
    window._immersive_chrome_mode = None
    if os.name == 'nt':
        window._immersive_was_maximized = bool(window.isMaximized()) or bool(
            ctypes.windll.user32.IsZoomed(_hwnd(window))
        )
    else:
        window._immersive_was_maximized = window.isMaximized()
    # Capture restore size BEFORE un-maximize + setGeometry(full monitor).
    # setGeometry while restored overwrites Qt's normalGeometry — without this
    # snapshot, exiting fullscreen leaves a monitor-sized "windowed" restore rect
    # (the old min-size bump hack). Prefer a gray cover over that.
    if window._immersive_was_maximized:
        window._immersive_saved_geometry = window.normalGeometry()
    else:
        window._immersive_saved_geometry = window.geometry()
    window._immersive_saved_min_size = window.minimumSize()

    if os.name == 'nt':
        # Do NOT strip Win32 styles here. The window already has its native caption
        # suppressed by the persistent WM_NCCALCSIZE handler
        # (window_chrome.handle_native_event), which stays active even while the
        # title bar is hidden. What matters is that the maximize state is really
        # dropped — a still-"maximized" window resized by raw SetWindowPos keeps Qt
        # laying out at the old work-area height, leaving a ghost of the windowed
        # bottom UI in the taskbar band.
        window._immersive_chrome_mode = 'nt_geom'
        window._immersive_saved_placement = win32_get_placement(window)
        mon_info = win32_monitor_info(window)
        if window._immersive_saved_placement is not None and mon_info is not None:
            rm, rw = mon_info
            ox, oy = rw.left - rm.left, rw.top - rm.top
            mw, mh = rm.right - rm.left, rm.bottom - rm.top
            # Leave maximized *directly* at the monitor rect (one atomic call), then
            # pin exact bounds since rcNormalPosition is in workspace coords.
            win32_unmaximize_to_rect(window, rm.left, rm.top, mw, mh, work_offset=(ox, oy))
            win32_set_bounds(window, rm.left, rm.top, mw, mh)
            return

        if window._immersive_was_maximized:
            window.setWindowState(
                window.windowState() & ~Qt.WindowState.WindowMaximized
            )
        window.setGeometry(screen_geometry)
        return

    window._immersive_saved_flags = window.windowFlags()
    # Linux/KDE: plain setGeometry(full monitor) is clamped to the work area
    # (panel/taskbar stays uncovered) unless the window is in true fullscreen
    # state. Frameless + showFullScreen asks the compositor for edge-to-edge.
    window.setWindowFlags(window.windowFlags() | Qt.WindowType.FramelessWindowHint)
    window.setGeometry(screen_geometry)
    window.showFullScreen()
    window._immersive_chrome_mode = 'qt'


def exit_immersive_chrome(window):
    """Restore title bar / window flags saved by enter_immersive_chrome."""
    mode = getattr(window, '_immersive_chrome_mode', None)
    was_maximized = getattr(window, '_immersive_was_maximized', False)
    saved_geometry = getattr(window, '_immersive_saved_geometry', None)
    saved_min = getattr(window, '_immersive_saved_min_size', None)

    if mode == 'nt_geom':
        from steempeg.ui.window_chrome import poke_frame, refresh_dwm_chrome

        placement = getattr(window, '_immersive_saved_placement', None)
        if was_maximized and placement is not None:
            # Maximize FIRST so Windows never shrinks through rcNormalPosition on the
            # way out, then restore rcNormalPosition in memory with zero resize.
            win32_maximize(window)
            placement.showCmd = _SW_SHOWMAXIMIZED
            win32_set_placement(window, placement)
            poke_frame(window)
            refresh_dwm_chrome(window)
            window._immersive_saved_placement = None
            window._immersive_chrome_mode = None
            _restore_saved_min_size(window, saved_min, clamp_to_window=True)
            return

        if placement is not None and win32_set_placement(window, placement):
            poke_frame(window)
            refresh_dwm_chrome(window)
            window._immersive_saved_placement = None
            window._immersive_chrome_mode = None
            _restore_saved_min_size(window, saved_min, clamp_to_window=False)
            return

        # No placement snapshot: fall back to the visible shrink-then-grow repair.
        if was_maximized:
            if saved_geometry is not None and saved_geometry.isValid():
                window.setGeometry(saved_geometry)
                # Intermediate restored size briefly re-adds Aero caption — suppress now.
                poke_frame(window)
                refresh_dwm_chrome(window)
            window.showMaximized()
            poke_frame(window)
            refresh_dwm_chrome(window)
        elif saved_geometry is not None:
            window.setGeometry(saved_geometry)
            poke_frame(window)
            refresh_dwm_chrome(window)
        window._immersive_chrome_mode = None
        _restore_saved_min_size(window, saved_min, clamp_to_window=bool(was_maximized))
        return

    _restore_saved_min_size(window, saved_min, clamp_to_window=bool(was_maximized))

    if mode == 'qt':
        saved_flags = getattr(window, '_immersive_saved_flags', None)
        # Leave Qt fullscreen before restoring flags/geometry, otherwise the WM
        # keeps the fullscreen layer and ignores the windowed restore rect.
        try:
            if window.windowState() & Qt.WindowState.WindowFullScreen:
                window.setWindowState(
                    window.windowState() & ~Qt.WindowState.WindowFullScreen
                )
        except Exception:
            pass
        if saved_flags is not None:
            window.setWindowFlags(saved_flags)
        if was_maximized:
            if saved_geometry is not None and saved_geometry.isValid():
                window.setGeometry(saved_geometry)
            # Linux skips showMaximized at startup (NVIDIA/XWayland freeze risk);
            # immersive exit still restores maximized when we entered from that state.
            window.showMaximized()
        else:
            window.show()
            if saved_geometry is not None:
                window.setGeometry(saved_geometry)
        window._immersive_chrome_mode = None
