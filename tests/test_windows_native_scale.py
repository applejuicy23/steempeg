"""Exercise Qt Live in a separate process with real, invisible Win32 windows."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


class WindowsLiveScaleTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "requires native Win32 geometry")
    def test_scale_at_minimum_size_and_in_fullscreen(self):
        from PySide6.QtCore import qVersion
        from steempeg.ui.windows_native_scale import _TESTED_QT_VERSIONS

        if qVersion() not in _TESTED_QT_VERSIONS["win32"]:
            self.skipTest("Qt Live is disabled on this Qt version")
        # The rest of the suite uses offscreen Qt. Changing the global DPR of
        # that QApplication would also affect unrelated tests.
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, __file__], cwd=root, capture_output=True, timeout=30,
            env=dict(os.environ, PYTHONPATH=str(root), QT_QPA_PLATFORM="windows",
                     QT_SCALE_FACTOR="1.2"),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    @unittest.skipUnless(sys.platform == "win32", "requires native Win32 geometry")
    def test_maximized_main_window_preserves_size_across_live_scale(self):
        from PySide6.QtCore import qVersion
        from steempeg.ui.windows_native_scale import _TESTED_QT_VERSIONS

        if qVersion() not in _TESTED_QT_VERSIONS["win32"]:
            self.skipTest("Qt Live is disabled on this Qt version")
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, __file__, "--maximized"], cwd=root, capture_output=True, timeout=30,
            env=dict(os.environ, PYTHONPATH=str(root), QT_QPA_PLATFORM="windows",
                     QT_SCALE_FACTOR="1"),
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_compute_live_scale_minimum_clamps_to_max_bounds(self):
        from PySide6.QtCore import QRect, QSize
        from PySide6.QtWidgets import QApplication

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QApplication.instance() or QApplication([])
        from steempeg.ui.main_window import MainWindow

        class _FakeScreen:
            def geometry(self):
                return QRect(0, 0, 1920, 1080)

            def size(self):
                return QSize(1920, 1080)

            def availableGeometry(self):
                return QRect(0, 0, 1920, 1040)

        mw = MainWindow()
        try:
            unclamped = mw.compute_live_scale_minimum(_FakeScreen())
            self.assertEqual(unclamped, (1520, 960))
            clamped = mw.compute_live_scale_minimum(_FakeScreen(), max_bounds=QSize(1371, 743))
            self.assertEqual(clamped, (1371, 743))
        finally:
            mw.close()


def _check_native_windows():
    import ctypes
    from ctypes import wintypes

    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QWidget

    from steempeg.ui.player.surface import MPVWrapper
    from steempeg.ui.windows_native_scale import install_native_scale

    app = QApplication([])
    controller = install_native_scale(app, 120, (120, 125, 130, 140))
    window = QWidget(None, Qt.Window | Qt.FramelessWindowHint)
    window.setAttribute(Qt.WA_ShowWithoutActivating)
    window.setAttribute(Qt.WA_TransparentForMouseEvents)
    window.setWindowOpacity(0)
    window.setMinimumSize(400, 280)
    window.setGeometry(0, 0, 400, 280)
    wrapper = MPVWrapper(window)
    wrapper.setGeometry(60, 40, 320, 200)
    window.show()
    QTest.qWait(100)

    def step(key, target):
        QTest.keyClick(window, key, Qt.ControlModifier)
        QTest.qWait(150)
        assert controller.scale.percent == target
        assert window.updatesEnabled()
        assert window.size() == window.windowHandle().size()
        client = wintypes.RECT()
        assert ctypes.windll.user32.GetClientRect(window.winId(), ctypes.byref(client))
        paint = window.backingStore().paintDevice()
        assert abs(client.right - paint.width()) <= 1
        assert abs(client.bottom - paint.height()) <= 1
        surface = wrapper.mpv_screen
        expected = QRect(surface.mapTo(window, QPoint()), surface.size())
        actual = surface.windowHandle().geometry()
        for a, b in zip(actual.getRect(), expected.getRect()):
            assert abs(a - b) <= 1, (actual, expected)

    try:
        for percent in (125, 130, 140):
            step(Qt.Key_Plus, percent)
        window.showFullScreen()
        QTest.qWait(100)
        for percent in (130, 125, 120):
            step(Qt.Key_Minus, percent)
            assert window.isFullScreen()
    finally:
        window.hide()


def _check_maximized_main_window():
    import ctypes
    from ctypes import wintypes

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from steempeg.ui.main_window import MainWindow
    from steempeg.ui.window_chrome import enable_frameless
    from steempeg.ui.windows_native_scale import install_native_scale

    app = QApplication([])
    steps = (100, 125, 130, 140, 150)
    controller = install_native_scale(app, 100, steps)
    window = MainWindow()
    window.setWindowFlags(
        Qt.WindowType.Window
        | Qt.WindowType.WindowSystemMenuHint
        | Qt.WindowType.WindowMinimizeButtonHint
        | Qt.WindowType.WindowMaximizeButtonHint
        | Qt.WindowType.WindowCloseButtonHint
    )
    window.setAttribute(Qt.WA_ShowWithoutActivating)
    window.setAttribute(Qt.WA_TransparentForMouseEvents)
    window.setWindowOpacity(0)
    window.refresh_live_scale_minimum(app.primaryScreen())
    enable_frameless(window)
    window.show()
    QTest.qWait(50)
    window.showMaximized()
    QTest.qWait(100)

    baseline = wintypes.RECT()
    assert ctypes.windll.user32.GetClientRect(int(window.winId()), ctypes.byref(baseline))
    assert window.isMaximized()

    def _step(key, target):
        QTest.keyClick(window, key, Qt.ControlModifier)
        QTest.qWait(120)
        assert controller.scale.percent == target, (controller.scale.percent, target)
        assert window.isMaximized()
        client = wintypes.RECT()
        assert ctypes.windll.user32.GetClientRect(int(window.winId()), ctypes.byref(client))
        assert abs(client.right - baseline.right) <= 1, (client.right, baseline.right)
        assert abs(client.bottom - baseline.bottom) <= 1, (client.bottom, baseline.bottom)
        assert window.minimumWidth() <= window.width(), (window.minimumWidth(), window.width())
        assert window.minimumHeight() <= window.height(), (window.minimumHeight(), window.height())

    try:
        for percent in (125, 130, 140, 150):
            _step(Qt.Key_Plus, percent)
        for percent in (140, 130, 125, 100):
            _step(Qt.Key_Minus, percent)

        from PySide6.QtWidgets import QDialog
        from steempeg.ui.widgets.dialog_chrome import center_dialog_on_host

        modal = QDialog(window)
        modal.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        modal.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        modal.setWindowOpacity(0)
        modal.setFixedSize(420, 300)
        modal._live_scale_keep_centered = True
        center_dialog_on_host(modal, window)
        modal.show()
        QTest.qWait(60)
        try:
            for key, percent in (
                (Qt.Key_Plus, 125),
                (Qt.Key_Plus, 130),
                (Qt.Key_Plus, 140),
                (Qt.Key_Minus, 130),
                (Qt.Key_Minus, 125),
                (Qt.Key_Minus, 100),
            ):
                _step(key, percent)
                host_geo = window.windowHandle().geometry()
                dlg_geo = modal.windowHandle().geometry()
                left_m = dlg_geo.left() - host_geo.left()
                right_m = host_geo.right() - dlg_geo.right()
                top_m = dlg_geo.top() - host_geo.top()
                bottom_m = host_geo.bottom() - dlg_geo.bottom()
                assert abs(left_m - right_m) <= 2, (percent, left_m, right_m, host_geo, dlg_geo)
                assert abs(top_m - bottom_m) <= 2, (percent, top_m, bottom_m, host_geo, dlg_geo)
        finally:
            modal.hide()
    finally:
        window.hide()


if __name__ == "__main__":
    if "--maximized" in sys.argv:
        _check_maximized_main_window()
    else:
        _check_native_windows()
