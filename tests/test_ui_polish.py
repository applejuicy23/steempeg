"""Focused offscreen Qt tests for timeline seek-hold, TA table style, and hover drawer."""
from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace


class UiPolishTests(unittest.TestCase):
    """Verify seek-hold anti-bounce, TA/MS table styling, and non-looping hover drawer."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_timeline_seek_hold_prevents_forward_back_forward_bounce(self) -> None:
        from steempeg.ui.player.controls.timeline import TimelineCanvas

        canvas = TimelineCanvas()
        try:
            canvas.set_duration(60_000)
            canvas.is_playing = True
            canvas.force_jump(12_000, seek=True)
            self.assertEqual(canvas.visual_ms, 12_000.0)
            self.assertTrue(canvas._seek_hold_active)

            # Expire short 150ms lock while libmpv still reports seeking=True.
            canvas.user_seek_lock_time = 0.0
            canvas.notify_player_seeking()
            canvas.last_frame_time = time.perf_counter() - 0.08
            canvas.process_60fps_frame()
            self.assertEqual(canvas.visual_ms, 12_000.0)

            # Pre-seek stale sample should be ignored.
            canvas.set_vlc_time(2_000.0, True)
            self.assertEqual(canvas.visual_ms, 12_000.0)

            # Landed frame slightly behind target stays parked until frames advance.
            canvas.set_vlc_time(11_920.0, True)
            self.assertTrue(canvas._seek_hold_active)
            self.assertEqual(canvas.visual_ms, 12_000.0)

            # Repeated identical frame still stays parked.
            canvas.set_vlc_time(11_920.0, True)
            self.assertTrue(canvas._seek_hold_active)
            self.assertEqual(canvas.visual_ms, 12_000.0)

            # Playback advances: hold clears without stepping backward.
            canvas.set_vlc_time(11_960.0, True)
            self.assertFalse(canvas._seek_hold_active)
            self.assertEqual(canvas.visual_ms, 12_000.0)

            # force_jump(..., seek=False) must clear seek hold immediately (e.g. Play from EOF).
            canvas.force_jump(10_000, seek=True)
            self.assertTrue(canvas._seek_hold_active)
            canvas.force_jump(0.0, seek=False)
            self.assertFalse(canvas._seek_hold_active)
        finally:
            canvas.close()

    def test_trim_advanced_table_uses_marker_settings_host_qss(self) -> None:
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.player.controls.timeline import TimelineCanvas
        from steempeg.ui.trim_advanced_dialog import TrimAdvancedDialog

        qss = ut.marker_settings_list_host_stylesheet()
        self.assertIn("QTableWidget#markerOnClipTable", qss)
        self.assertIn("QTableWidget#trimSegmentTable", qss)

        canvas = TimelineCanvas()
        canvas.set_duration(20_000)
        dlg = TrimAdvancedDialog(canvas.trim_controller)
        try:
            self.assertGreaterEqual(dlg.minimumWidth(), 740)
            self.assertGreaterEqual(dlg.width(), 880)
            self.assertGreaterEqual(dlg._table.minimumWidth(), 420)
            self.assertEqual(dlg._table.objectName(), "trimSegmentTable")
            self.assertIn("QTableWidget#trimSegmentTable", dlg._table.styleSheet())
            self.assertEqual(dlg._table.verticalHeader().defaultSectionSize(), 36)
            self.assertFalse(dlg._table.alternatingRowColors())
            self.assertFalse(dlg._table.wordWrap())

            from PySide6.QtCore import Qt

            canvas.trim_controller.add_segment(1_000, 4_000)
            self.assertEqual(
                dlg._table.horizontalHeaderItem(0).textAlignment(),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            for col in (1, 2, 3):
                self.assertEqual(
                    dlg._table.horizontalHeaderItem(col).textAlignment(),
                    Qt.AlignmentFlag.AlignCenter,
                )
            self.assertEqual(
                dlg._table.item(0, 0).textAlignment(),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            for col in (1, 2, 3):
                self.assertEqual(
                    dlg._table.item(0, col).textAlignment(),
                    Qt.AlignmentFlag.AlignCenter,
                )
        finally:
            dlg.close()
            canvas.close()

    def test_smart_renderer_resolve_executable_supports_path_commands(self) -> None:
        import sys
        from unittest.mock import patch

        from steempeg.render.smart_renderer import _resolve_executable

        with patch("steempeg.render.smart_renderer.shutil.which", return_value=sys.executable):
            resolved = _resolve_executable("ffmpeg")
            self.assertTrue(os.path.isabs(resolved))
            self.assertTrue(os.path.exists(resolved))

    def test_queue_hover_concealing_overlay_does_not_loop_reveal(self) -> None:
        from PySide6.QtCore import QEvent, QPointF
        from PySide6.QtGui import QEnterEvent, QHoverEvent
        from PySide6.QtWidgets import QWidget
        from steempeg.ui.queue_hover import QueueHoverController

        win = QWidget()
        win.resize(900, 600)
        win.show()
        fake_app = SimpleNamespace(
            ui=win,
            _portable_shell=False,
            is_fullscreen=False,
            is_theater=False,
            render_queue_panel=None,
            _queue_on_left=lambda: False,
        )
        ctrl = QueueHoverController(fake_app)
        try:
            self.assertFalse(
                ctrl._overlay.testAttribute(
                    __import__("PySide6.QtCore", fromlist=["Qt"]).Qt.WidgetAttribute.WA_StaticContents
                )
            )
            ctrl._enabled = True
            ctrl._place_hotspot()
            ctrl._edge_contains_cursor = lambda: False

            # Simulate concealing overlay still visible under cursor while revealed is False.
            ctrl._revealed = False
            ctrl._overlay.show()
            ctrl._overlay._slide = 0.5
            ctrl._pointer_over_chrome = lambda: True

            self.assertFalse(ctrl._should_trigger_open())
            self.assertTrue(ctrl._should_stay_open())

            # Synthetic overlay Enter / HoverMove while closing must NOT re-trigger reveal().
            hover_ev = QHoverEvent(
                QEvent.Type.HoverMove,
                QPointF(10.0, 10.0),
                QPointF(10.0, 10.0),
                QPointF(10.0, 10.0),
            )
            ctrl.eventFilter(ctrl._overlay, hover_ev)
            self.assertFalse(ctrl.is_revealed())

            ctrl._overlay.enterEvent(
                QEnterEvent(QPointF(10.0, 10.0), QPointF(10.0, 10.0), QPointF(10.0, 10.0))
            )
            self.assertFalse(ctrl.is_revealed())
        finally:
            ctrl._watch.stop()
            ctrl._hide_timer.stop()
            ctrl._overlay.close()
            win.close()


if __name__ == "__main__":
    unittest.main()
