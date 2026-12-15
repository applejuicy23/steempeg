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


if __name__ == "__main__":
    _check_native_windows()
