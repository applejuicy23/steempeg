import os
import unittest

from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from steempeg.services.new_clip_watcher import NewClipInfo
from steempeg.ui.new_clip_popup import NewClipPopupStack, _slot_positions
from steempeg.ui.settings_prefs import KEY_NEW_CLIP_POPUP_CORNER, load_new_clip_popup_corner


class NewClipPopupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def test_stock_corner_and_saved_selection_in_notifications(self):
        from steempeg.ui.settings_dialog import SettingsDialog

        self.assertEqual(load_new_clip_popup_corner({}), "bottom_right")
        self.assertEqual(load_new_clip_popup_corner({KEY_NEW_CLIP_POPUP_CORNER: "invalid"}), "bottom_right")
        dialog = SettingsDialog(app=None, prepared_settings={KEY_NEW_CLIP_POPUP_CORNER: "top_left"})
        self.addCleanup(dialog.close)
        dialog.finish_preparation()
        page = next(page for name, page, _ in dialog._settings_pages if name == "Notifications")
        combo = dialog._combo_new_clip_corner
        self.assertTrue(page.isAncestorOf(combo))
        self.assertEqual(combo.currentData(), "top_left")
        self.assertEqual(
            [combo.itemData(i) for i in range(combo.count())],
            ["top_left", "top_right", "bottom_left", "bottom_right"],
        )

    def test_all_corners_inset_from_taskbar_and_offset_monitor_edges(self):
        # Logical coordinates for a screen to the left and above the primary,
        # with part of the work area already reserved by a dock.
        area = QRect(-1440, -200, 1400, 840)
        sizes = [QSize(308, 287), QSize(308, 249)]
        for corner, first, second in (
            ("top_left", (-1422, -182), (-1422, 115)),
            ("top_right", (-366, -182), (-366, 115)),
            ("bottom_left", (-1422, 335), (-1422, 76)),
            ("bottom_right", (-366, 335), (-366, 76)),
        ):
            with self.subTest(corner=corner):
                points = _slot_positions(area, corner, sizes)
                self.assertEqual(points, [QPoint(*first), QPoint(*second)])
                for point, size in zip(points, sizes):
                    self.assertTrue(area.contains(QRect(point, size)))

    def test_overflow_stays_out_of_view_on_a_small_scaled_work_area(self):
        area = QRect(1920, 32, 640, 512)
        sizes = [QSize(308, 282)] * 2
        first, second = _slot_positions(area, "bottom_right", sizes)
        self.assertEqual(first, QPoint(2234, 244))
        self.assertIsNone(second)
        self.assertTrue(area.contains(QRect(first, sizes[0])))

    def test_open_popup_moves_to_the_new_corner(self):
        stack = NewClipPopupStack(lambda path: None, lambda path: None)
        self.addCleanup(stack.deleteLater)
        stack.show_clip(NewClipInfo("test-clip", "", "Test game", "", "", 4.0))
        popup = stack._popups[0]
        self.addCleanup(popup.close)
        area = QGuiApplication.primaryScreen().availableGeometry()
        for corner in ("top_right", "bottom_left", "top_left", "bottom_right"):
            with self.subTest(corner=corner):
                stack.set_corner(corner)
                self.assertEqual(popup.pos(), _slot_positions(area, corner, [popup.size()])[0])
                self.assertTrue(area.contains(popup.geometry()))
                self.assertTrue(popup.isVisible())

    def test_stale_screen_rebinds_live_primary_before_placing(self):
        stack = NewClipPopupStack(lambda path: None, lambda path: None, corner="bottom_right")
        self.addCleanup(stack.deleteLater)
        stack._screen = None
        stack.show_clip(NewClipInfo("stale-screen-clip", "", "Test game", "", "", 4.0))
        popup = stack._popups[0]
        self.addCleanup(popup.close)
        live = QGuiApplication.primaryScreen()
        area = live.availableGeometry()
        if not area.isValid() or area.isEmpty():
            area = live.geometry()
        self.assertIs(stack._screen, live)
        stack._place_popups()
        self.assertEqual(popup.pos(), _slot_positions(area, "bottom_right", [popup.size()])[0])
