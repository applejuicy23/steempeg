"""Unit, offscreen Qt, and real Win32 tests for fullscreen and theatre transitions."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest


class FullscreenTransitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_mpv_wrapper_transition_hold_frame_and_clear(self) -> None:
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QColor, QImage, QPixmap
        from PySide6.QtWidgets import QWidget

        from steempeg.ui.player.surface import MPVWrapper

        host = QWidget()
        host.resize(800, 450)
        wrapper = MPVWrapper(host)
        wrapper.setGeometry(0, 0, 800, 450)
        host.show()
        self._app.processEvents()

        # Verify little-endian bgr0 capture maps to Format_RGB32 with intact R/G/B.
        w, h = 16, 10
        stride = w * 4
        # B=10, G=120, R=240, X=0
        raw_bytes = bytes([10, 120, 240, 0]) * (w * h)

        class _FakePlayer:
            def __init__(self, wid: int) -> None:
                self._wid = wid

            def __getitem__(self, key: str):
                if key == "wid":
                    return self._wid
                raise KeyError(key)

            def command(self, name: str, mode: str):
                assert (name, mode) == ("screenshot-raw", "window")
                return {
                    "format": "bgr0",
                    "w": w,
                    "h": h,
                    "stride": stride,
                    "data": raw_bytes,
                }

        handle = wrapper.mpv_screen.windowHandle()
        fake_wid = int(handle.winId()) if handle is not None else 0
        if handle is None:
            wrapper.prepare_native_embed()
            handle = wrapper.mpv_screen.windowHandle()
            fake_wid = int(handle.winId()) if handle is not None else 0

        wrapper.force_geometry_refresh()
        wrapper.begin_transition(player=_FakePlayer(fake_wid), hide_surface=True)
        try:
            self.assertTrue(wrapper._transition_frozen)
            if handle is not None:
                self.assertIsNotNone(wrapper._live_scale_frame)
                c = wrapper._live_scale_frame.pixelColor(2, 2)
                self.assertEqual((c.red(), c.green(), c.blue()), (240, 120, 10))
                self.assertTrue(wrapper.mpv_screen.isHidden())

            wrapper.resize(640, 360)
            wrapper.sync_transition_geometry()
            self.assertEqual(wrapper._live_scale_frame_rect, QRect(0, 0, 640, 360))
            self.assertEqual(wrapper.mpv_screen.geometry(), QRect(0, 0, 640, 360))

            if handle is not None:
                # paintEvent must draw the held frame even when sys.platform == "win32".
                pix = QPixmap(640, 360)
                pix.fill(QColor(0, 0, 0))
                wrapper.render(pix)
                pc = pix.toImage().pixelColor(100, 100)
                self.assertEqual((pc.red(), pc.green(), pc.blue()), (240, 120, 10))
        finally:
            wrapper.end_transition()

        self.assertFalse(wrapper._transition_frozen)
        self.assertFalse(wrapper.mpv_screen.isHidden())
        host.close()

    def test_theater_mode_skips_repaint_when_hidden_and_freezes_when_visible(self) -> None:
        from PySide6.QtWidgets import QSplitter, QVBoxLayout, QWidget

        from steempeg.ui.player.controller import PlayerMixin

        events: list[str] = []

        class _CountingWin(QWidget):
            def repaint(self, *args):
                events.append("repaint")
                return super().repaint(*args)

        class _FakeHost(PlayerMixin):
            def __init__(self) -> None:
                self.ui = _CountingWin()
                self.ui.resize(1200, 700)
                lay = QVBoxLayout(self.ui)
                self.ui.main_splitter = QSplitter()
                self.right_h_splitter = QSplitter()
                self.main_v_splitter = QSplitter()
                self.top_v_wrap = QWidget()
                QVBoxLayout(self.top_v_wrap)
                self.bottom_v_wrap = QWidget()
                self.right_content_wrap = QWidget()
                QVBoxLayout(self.right_content_wrap)
                self.video_wrapper = QWidget()
                self.render_queue_panel = QWidget()
                self.ui.main_splitter.addWidget(QWidget())
                self.ui.main_splitter.addWidget(self.right_content_wrap)
                self.right_h_splitter.addWidget(self.top_v_wrap)
                self.right_h_splitter.addWidget(self.render_queue_panel)
                lay.addWidget(self.ui.main_splitter)
                lay.addWidget(self.right_h_splitter)
                self.is_theater = False
                self.is_fullscreen = False
                self._shell_paint_frozen = False

            def _set_left_library_panel_visible(self, visible: bool) -> None:
                events.append(f"left:{visible}")

            def _freeze_mpv_surface(self, frozen: bool, *, hold_frame: bool = False) -> None:
                events.append(f"mpv:{frozen}:{hold_frame}")

            def _sync_mpv_transition_geometry(self) -> None:
                events.append("sync_mpv")

        host = _FakeHost()
        # Hidden startup (portable shell before first show) must NOT repaint or freeze.
        host.toggle_theater_mode()
        self.assertTrue(host.is_theater)
        self.assertNotIn("repaint", events)
        self.assertFalse(host._shell_paint_frozen)

        # Visible toggle must freeze -> layout -> sync -> repaint -> thaw mpv.
        events.clear()
        host.ui.show()
        self._app.processEvents()
        host.toggle_theater_mode()
        self.assertFalse(host.is_theater)
        self.assertFalse(host._shell_paint_frozen)
        self.assertIn("mpv:True:True", events)
        self.assertIn("sync_mpv", events)
        self.assertIn("repaint", events)
        self.assertIn("mpv:False:False", events)
        self.assertLess(events.index("mpv:True:True"), events.index("sync_mpv"))
        self.assertLess(events.index("sync_mpv"), events.index("repaint"))
        self.assertLess(events.index("repaint"), events.index("mpv:False:False"))
        host.ui.close()

    def test_fullscreen_enter_exit_ordering_invariants(self) -> None:
        from unittest.mock import patch

        from PySide6.QtCore import QRect, QTimer
        from PySide6.QtWidgets import QSplitter, QVBoxLayout, QWidget

        from steempeg.ui.player.controller import PlayerMixin

        trace: list[str] = []

        class _TrackedFooter(QWidget):
            def hide(self):
                trace.append("footer.hide")
                return super().hide()

            def show(self):
                trace.append("footer.show")
                return super().show()

        class _FakeHost(PlayerMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.ui.resize(1280, 720)
                self.ui.title_bar = QWidget(self.ui)
                self.ui.title_bar.sync_window_state = lambda: None
                self.ui.right_panel = QWidget(self.ui)
                self.ui.right_panel.setLayout(QVBoxLayout())
                self.top_v_wrap = QWidget(self.ui.right_panel)
                top_lay = QVBoxLayout(self.top_v_wrap)
                self.player_footer_frame = _TrackedFooter(self.top_v_wrap)
                top_lay.addWidget(self.player_footer_frame)
                self.controls_layout_index = 0
                self.ui.right_panel.layout().addWidget(self.top_v_wrap)
                self.ui.main_splitter = QSplitter()
                self.main_v_splitter = QSplitter()
                self.right_h_splitter = QSplitter()
                self.right_content_wrap = QWidget()
                QVBoxLayout(self.right_content_wrap)
                self.video_wrapper = QWidget()
                self.bottom_v_wrap = QWidget()
                self.player_header_frame = QWidget()
                self.is_fullscreen = False
                self.is_theater = False
                self.fullscreen_lock = False
                self._shell_paint_frozen = False
                self.fs_timer = QTimer()

            def _is_player_idle_placeholder(self) -> bool:
                return False

            def _set_left_library_panel_visible(self, _visible: bool) -> None:
                pass

            def _immersive_screen_geometry(self) -> QRect:
                return QRect(0, 0, 1280, 720)

            def _enter_immersive_chrome(self) -> None:
                trace.append("enter_chrome")

            def _restore_windowed_chrome(self) -> None:
                trace.append("restore_chrome")

            def _hide_immersive_esc_hint(self) -> None:
                trace.append("hide_esc_hint")

            def _show_immersive_esc_hint(self) -> None:
                trace.append("show_esc_hint")

            def _activate_window_layouts(self) -> None:
                trace.append("activate_layouts")

            def _sync_mpv_transition_geometry(self) -> None:
                trace.append("sync_mpv")

            def _freeze_mpv_surface(self, frozen: bool, *, hold_frame: bool = False) -> None:
                trace.append(f"mpv:{frozen}:{hold_frame}")

            def align_fullscreen_hud(self) -> None:
                trace.append("align_hud")

            def _show_immersive_transition_cover(self) -> None:
                pass

            def _hide_immersive_transition_cover(self) -> None:
                pass

        host = _FakeHost()
        with (
            patch("steempeg.ui.player.controller.sys.platform", "win32"),
            patch("steempeg.ui.player.controller.set_window_transitions"),
            patch("steempeg.ui.player.controller.collapse_content_insets"),
            patch("steempeg.ui.player.controller.restore_content_insets"),
        ):
            host.toggle_fullscreen()
            self.assertTrue(host.is_fullscreen)
            self.assertFalse(host._shell_paint_frozen)
            self.assertLess(trace.index("footer.hide"), trace.index("activate_layouts"))
            self.assertIn("mpv:True:True", trace)
            self.assertIn("mpv:False:False", trace)

            trace.clear()
            host.fullscreen_lock = False
            host.toggle_fullscreen()
            self.assertFalse(host.is_fullscreen)
            self.assertFalse(host._shell_paint_frozen)
            self.assertLess(trace.index("hide_esc_hint"), trace.index("restore_chrome"))
            self.assertLess(trace.index("footer.hide"), trace.index("restore_chrome"))
            self.assertLess(trace.index("footer.show"), trace.index("activate_layouts"))
            self.assertIn("mpv:True:True", trace)
            self.assertIn("mpv:False:False", trace)
        host.ui.close()

    @unittest.skipUnless(sys.platform == "win32", "requires native Win32 window state")
    def test_win32_fullscreen_no_shrink_or_oversize_with_live_scale(self) -> None:
        from PySide6.QtCore import qVersion

        from steempeg.ui.windows_native_scale import _TESTED_QT_VERSIONS

        if qVersion() not in _TESTED_QT_VERSIONS["win32"]:
            self.skipTest("Qt Live is disabled on this Qt version")
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, __file__, "--win32-probe"],
            cwd=root,
            capture_output=True,
            timeout=30,
            env=dict(
                os.environ,
                PYTHONPATH=str(root),
                QT_QPA_PLATFORM="windows",
                QT_SCALE_FACTOR="1",
            ),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))


def _run_win32_probe() -> None:
    import ctypes
    from ctypes import POINTER, cast, wintypes

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from steempeg.ui.layout_defaults import stock_restore_geometry
    from steempeg.ui.main_window import MainWindow
    from steempeg.ui.player.immersive_chrome import (
        enter_immersive_chrome,
        exit_immersive_chrome,
        win32_get_placement,
    )
    from steempeg.ui.window_chrome import (
        _MSG,
        _native_event_type_bytes,
        enable_frameless,
        seed_windows_restore_geometry,
        set_window_transitions,
    )
    from steempeg.ui.windows_native_scale import install_native_scale

    class _ProbeWindow(MainWindow):
        def __init__(self) -> None:
            super().__init__()
            self.sizes: list[tuple[int, int, int]] = []
            self.recording = False

        def nativeEvent(self, event_type, message):
            if self.recording and _native_event_type_bytes(event_type) in (
                b"windows_generic_MSG",
                b"windows_dispatcher_MSG",
            ):
                m = _MSG.from_address(int(message.__int__()))
                if m.message == 0x0005:  # WM_SIZE
                    self.sizes.append(
                        (int(m.wParam), int(m.lParam & 0xFFFF), int((m.lParam >> 16) & 0xFFFF))
                    )
            return super().nativeEvent(event_type, message)

    app = QApplication([])
    ctrl = install_native_scale(app, 100, (100, 125, 140))
    w = _ProbeWindow()
    w.setWindowFlags(
        Qt.WindowType.Window
        | Qt.WindowType.WindowSystemMenuHint
        | Qt.WindowType.WindowMinimizeButtonHint
        | Qt.WindowType.WindowMaximizeButtonHint
        | Qt.WindowType.WindowCloseButtonHint
    )
    w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    w.setWindowOpacity(0.0)
    scr = app.primaryScreen()
    w.refresh_live_scale_minimum(scr)
    w.setGeometry(scr.availableGeometry())
    enable_frameless(w)
    w.show()
    QTest.qWait(50)
    seed_windows_restore_geometry(w, stock_restore_geometry(scr.availableGeometry()))
    w.showMaximized()
    QTest.qWait(120)

    # Move to 125% Qt Live DPI scale.
    ctrl.step(1)
    QTest.qWait(120)
    wp_before = win32_get_placement(w)
    assert wp_before is not None and wp_before.showCmd == 3
    norm_before = (
        wp_before.rcNormalPosition.left,
        wp_before.rcNormalPosition.top,
        wp_before.rcNormalPosition.right,
        wp_before.rcNormalPosition.bottom,
    )
    mon = scr.geometry()
    mon_phys = (round(mon.width() * w.devicePixelRatioF()), round(mon.height() * w.devicePixelRatioF()))

    # 1. Maximized -> Fullscreen -> Maximized
    w.sizes.clear()
    w.recording = True
    set_window_transitions(w, False)
    w.title_bar.hide()
    enter_immersive_chrome(w, scr.geometry())
    set_window_transitions(w, True)
    QTest.qWait(50)

    w.sizes.clear()
    set_window_transitions(w, False)
    w.title_bar.show()
    exit_immersive_chrome(w)
    set_window_transitions(w, True)
    w.recording = False
    QTest.qWait(50)

    assert w.isMaximized(), f"Lost maximized state: {w.windowState()}"
    for wp_param, sw, sh in w.sizes:
        assert sw >= mon_phys[0] - 4 and sh >= mon_phys[1] - 4, (
            f"Shrink during maximized FS exit: {(wp_param, sw, sh)} vs {mon_phys}"
        )
        assert sw <= mon_phys[0] + 4 and sh <= mon_phys[1] + 4, (
            f"Oversize WM_SIZE from NCCALCSIZE: {(wp_param, sw, sh)} vs {mon_phys}"
        )
    wp_after = win32_get_placement(w)
    norm_after = (
        wp_after.rcNormalPosition.left,
        wp_after.rcNormalPosition.top,
        wp_after.rcNormalPosition.right,
        wp_after.rcNormalPosition.bottom,
    )
    assert norm_after == norm_before, (norm_after, norm_before)
    cli = wintypes.RECT()
    assert ctypes.windll.user32.GetClientRect(int(w.winId()), ctypes.byref(cli))
    bs = w.backingStore().paintDevice()
    assert abs(cli.right - bs.width()) <= 1 and abs(cli.bottom - bs.height()) <= 1

    # 2. Windowed -> Fullscreen -> Windowed
    w.showNormal()
    QTest.qWait(80)
    win_geo_before = w.geometry()
    w.title_bar.hide()
    enter_immersive_chrome(w, scr.geometry())
    QTest.qWait(40)
    w.title_bar.show()
    exit_immersive_chrome(w)
    QTest.qWait(40)
    assert not w.isMaximized()
    for a, b in zip(w.geometry().getRect(), win_geo_before.getRect()):
        assert abs(a - b) <= 2, (w.geometry(), win_geo_before)

    # 3. Enter FS maximized at 125%, live-scale to 140% inside FS, then exit FS
    w.showMaximized()
    QTest.qWait(80)
    w.title_bar.hide()
    enter_immersive_chrome(w, scr.geometry())
    QTest.qWait(40)
    ctrl.step(1)  # 125 -> 140
    QTest.qWait(80)
    w.title_bar.show()
    exit_immersive_chrome(w)
    QTest.qWait(40)
    assert w.isMaximized(), f"Lost maximized state after FS live-scale: {w.windowState()}"
    assert w.minimumWidth() <= w.width()
    assert w.minimumHeight() <= w.height()

    w.close()


if __name__ == "__main__":
    if "--win32-probe" in sys.argv:
        _run_win32_probe()
    else:
        unittest.main()
