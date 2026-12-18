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

    def test_resolve_set_global_factor_supports_nuitka_root_layout(self):
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch

        from PySide6 import QtGui
        from PySide6.QtCore import QLibraryInfo

        from steempeg.ui import windows_native_scale as wns

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pyd = root / "PySide6" / "QtGui.pyd"
            pyd.parent.mkdir(parents=True, exist_ok=True)
            pyd.write_bytes(b"")
            root_dll = root / "Qt6Gui.dll"
            root_dll.write_bytes(b"")
            other_exe = root / "other" / "python.exe"
            other_exe.parent.mkdir(parents=True, exist_ok=True)
            other_exe.write_bytes(b"")
            loaded_dll = root / "loaded" / "Qt6Gui.dll"
            loaded_dll.parent.mkdir(parents=True, exist_ok=True)
            loaded_dll.write_bytes(b"")

            cdll_calls: list[str] = []

            def fake_cdll(path: str):
                cdll_calls.append(path)
                return SimpleNamespace(
                    **{wns._SET_GLOBAL_FACTOR_WINDOWS: lambda _factor: None}
                )

            with (
                patch.object(wns.sys, "platform", "win32"),
                patch.object(wns, "_loaded_windows_qt6_gui_path", return_value=None),
                patch.object(QtGui, "__file__", str(pyd)),
                patch.object(QLibraryInfo, "path", return_value=""),
                patch.object(wns.sys, "executable", str(other_exe)),
                patch.object(wns.ctypes, "CDLL", side_effect=fake_cdll),
            ):
                setter, loaded_from = wns._resolve_set_global_factor(
                    wns._SET_GLOBAL_FACTOR_WINDOWS
                )
            self.assertTrue(callable(setter))
            self.assertEqual(os.path.normcase(loaded_from), os.path.normcase(str(root_dll)))

            cdll_calls.clear()
            with (
                patch.object(wns.sys, "platform", "win32"),
                patch.object(wns, "_loaded_windows_qt6_gui_path", return_value=loaded_dll),
                patch.object(QtGui, "__file__", str(pyd)),
                patch.object(QLibraryInfo, "path", return_value=""),
                patch.object(wns.sys, "executable", str(other_exe)),
                patch.object(wns.ctypes, "CDLL", side_effect=fake_cdll),
            ):
                _, loaded_from_handle = wns._resolve_set_global_factor(
                    wns._SET_GLOBAL_FACTOR_WINDOWS
                )
            self.assertEqual(
                os.path.normcase(loaded_from_handle), os.path.normcase(str(loaded_dll))
            )
            self.assertEqual(
                os.path.normcase(cdll_calls[0]), os.path.normcase(str(loaded_dll))
            )

    def test_live_interface_scale_persists_and_flushes_to_settings(self):
        import json
        import tempfile

        from PySide6.QtCore import QObject
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        _app = QApplication.instance() or QApplication([])

        from steempeg.app import SteempegApp
        from steempeg.ui.interface_scale import InterfaceScale
        from steempeg.ui.settings.controller import SettingsMixin
        from steempeg.ui.settings_prefs import KEY_INTERFACE_SCALE, normalize_interface_scale

        class _ScaleSaveStub(QObject, SettingsMixin):
            _schedule_live_interface_scale_save = (
                SteempegApp._schedule_live_interface_scale_save
            )
            _flush_live_interface_scale_save = SteempegApp._flush_live_interface_scale_save

            def __init__(self, cache_dir: str) -> None:
                super().__init__()
                self.cache_dir = cache_dir
                self.ui = None

        with tempfile.TemporaryDirectory() as tmp:
            settings_path = os.path.join(tmp, "settings.json")
            stub = _ScaleSaveStub(tmp)

            stub._schedule_live_interface_scale_save(InterfaceScale(110, 100))
            stub._schedule_live_interface_scale_save(InterfaceScale(125, 100))
            stub._flush_live_interface_scale_save()
            with open(settings_path, "r", encoding="utf-8") as fh:
                saved = json.load(fh)
            self.assertEqual(saved[KEY_INTERFACE_SCALE], 125)
            self.assertEqual(normalize_interface_scale(saved[KEY_INTERFACE_SCALE]), 125)

            stub._schedule_live_interface_scale_save(InterfaceScale(100, 125))
            QTest.qWait(220)
            with open(settings_path, "r", encoding="utf-8") as fh:
                saved_after_timer = json.load(fh)
            self.assertEqual(saved_after_timer[KEY_INTERFACE_SCALE], 100)

    def test_pin_ui_font_uses_vertical_hinting_for_live_fractional_scale(self):
        from PySide6.QtGui import QFont

        from steempeg.ui.design_tokens import pin_ui_font, ui_qfont

        pinned = pin_ui_font(QFont())
        self.assertEqual(
            pinned.hintingPreference(),
            QFont.HintingPreference.PreferVerticalHinting,
        )
        self.assertEqual(
            ui_qfont(10).hintingPreference(),
            QFont.HintingPreference.PreferVerticalHinting,
        )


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
