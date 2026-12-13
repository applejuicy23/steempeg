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

    def test_marker_jump_vs_new_trim_lead_in_and_marker_menu(self) -> None:
        from unittest.mock import patch

        from PySide6.QtCore import QPoint
        from steempeg.ui import settings_prefs as sp
        from steempeg.ui.player.controls.timeline import TimelineCanvas

        canvas = TimelineCanvas()
        try:
            canvas.set_duration(60_000)

            # Defaults: marker click jump = 2000ms lead-in, new trim lead-in = 0 (Exact).
            sp.configure_runtime_prefs({})
            self.assertEqual(sp.current_marker_jump_offset_ms(), 2000)
            self.assertEqual(sp.current_trim_start_offset_ms(), 0)
            self.assertEqual(canvas._marker_jump_offset_ms(), 2000)
            self.assertEqual(canvas._trim_lead_in_ms(), 0)

            canvas.visual_ms = 12_000.0
            canvas.enable_trim_mode()
            segs = canvas.trim_controller.segments
            self.assertEqual(len(segs), 1)
            self.assertEqual(segs[0].start_ms, 12_000)
            canvas.disable_trim_mode(record_undo=False, clear_history=True)

            # Configure 1s trim lead-in, 2s trim button lead-in, and Exact (0ms) marker jump.
            sp.configure_runtime_prefs(
                {
                    sp.KEY_MARKER_JUMP_OFFSET_MS: sp.MARKER_TRIM_EXACT,
                    sp.KEY_MARKER_TRIM_OFFSET_MS: sp.MARKER_TRIM_1S,
                    sp.KEY_TRIM_BUTTON_OFFSET_MS: sp.MARKER_TRIM_2S,
                }
            )
            self.assertEqual(canvas._marker_jump_offset_ms(), 0)
            self.assertEqual(canvas._trim_lead_in_ms(), 1000)
            self.assertEqual(canvas._trim_button_lead_in_ms(), 2000)

            canvas.visual_ms = 12_000.0
            canvas.enable_trim_mode()
            self.assertEqual(canvas.trim_controller.segments[0].start_ms, 10_000)

            s2 = canvas.add_trim_at(35_000.0)
            assert s2 is not None
            self.assertEqual(s2.start_ms, 34_000)
            self.assertEqual(s2.end_ms, 44_000)

            # Marker context menu offers Start new trim / New trim and creates trim at marker.
            canvas.disable_trim_mode(record_undo=False, clear_history=True)
            seen_labels: list[str] = []

            def _pick_new_trim(menu_self, _pos):
                for act in menu_self.actions():
                    seen_labels.append(act.text())
                    if act.text() in ("Start new trim", "New trim"):
                        return act
                return None

            with patch("steempeg.ui.asset_menu.AssetMenu.exec", _pick_new_trim):
                canvas.show_marker_context_menu(QPoint(0, 0), {"time_ms": 25_000})
                self.assertIn("Start new trim", seen_labels)
                self.assertEqual(len(canvas.trim_controller.segments), 1)
                self.assertEqual(canvas.trim_controller.segments[0].start_ms, 24_000)

                seen_labels.clear()
                canvas.show_marker_context_menu(QPoint(0, 0), {"time_ms": 5_000})
                self.assertIn("New trim", seen_labels)
                self.assertEqual(len(canvas.trim_controller.segments), 2)
        finally:
            sp.configure_runtime_prefs({})
            canvas.close()

    def test_always_repeat_clamps_skip_jumps_within_multi_trim(self) -> None:
        from steempeg.ui.player.controls.timeline import TimelineCanvas

        canvas = TimelineCanvas()
        try:
            canvas.set_duration(60_000)
            canvas.trim_controller.add_segment(10_000, 15_000, clamp=False)
            canvas.trim_controller.add_segment(30_000, 35_000, clamp=False)
            canvas.set_repeat_enabled(True)

            # +15s from 12s lands in the 15s..30s gap -> snaps forward to Trim #2 start.
            canvas.visual_ms = 12_000.0
            canvas.force_jump(canvas.visual_ms + 15_000)
            self.assertEqual(canvas.visual_ms, 30_000.0)

            # +15s from 32s cannot escape past the last Trim end.
            canvas.visual_ms = 32_000.0
            canvas.force_jump(canvas.visual_ms + 15_000)
            self.assertEqual(canvas.visual_ms, 35_000.0)

            # -15s from 32s lands in the 15s..30s gap -> snaps backward to Trim #1 end.
            canvas.visual_ms = 32_000.0
            canvas.force_jump(canvas.visual_ms - 15_000)
            self.assertEqual(canvas.visual_ms, 15_000.0)

            # -15s from 12s cannot escape before the first Trim start.
            canvas.visual_ms = 12_000.0
            canvas.force_jump(canvas.visual_ms - 15_000)
            self.assertEqual(canvas.visual_ms, 10_000.0)
        finally:
            canvas.close()

    def test_set_trim_start_from_marker_teleports_over_obstacles(self) -> None:
        from steempeg.ui import settings_prefs as sp
        from steempeg.ui.player.controls.timeline import TimelineCanvas

        canvas = TimelineCanvas()
        try:
            sp.configure_runtime_prefs({sp.KEY_MARKER_TRIM_OFFSET_MS: sp.MARKER_TRIM_EXACT})
            canvas.set_duration(60_000)
            s1 = canvas.trim_controller.add_segment(5_000, 10_000, clamp=False)
            s2 = canvas.trim_controller.add_segment(20_000, 30_000, clamp=False)
            assert s1 is not None and s2 is not None
            canvas.trim_controller.set_active_segment(s1.id)

            # Marker after Trim #2 teleports Trim #1 across Trim #2 without squishing.
            canvas.set_trim_start_from_marker({"time_ms": 40_000})
            moved = canvas.trim_controller.get_segment(s1.id)
            assert moved is not None
            self.assertEqual((moved.start_ms, moved.end_ms), (40_000, 45_000))

            # Marker strictly inside Trim #2 refuses to squish active Trim #1.
            canvas.set_trim_start_from_marker({"time_ms": 25_000})
            kept = canvas.trim_controller.get_segment(s1.id)
            assert kept is not None
            self.assertEqual((kept.start_ms, kept.end_ms), (40_000, 45_000))
        finally:
            sp.configure_runtime_prefs({})
            canvas.close()

    def test_zoomed_overview_scrollbar_full_hitbox_dragging(self) -> None:
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget

        widget = CustomTimelineWidget()
        try:
            widget.resize(600, 120)
            widget.show()
            widget.set_duration(60_000)
            widget.set_zoom_state(4.0)
            bar = widget.horizontalScrollBar()
            bar.resize(580, 28)
            bar.show()
            self._app.processEvents()

            groove = bar._groove_rect()
            thumb = bar._thumb_rect(groove)
            # Press near the top-right edge inside the extended thumb hitbox -> begins drag.
            press_pt = QPointF(float(thumb.right()) + 3.0, 1.0)
            bar.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    press_pt,
                    press_pt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertTrue(bar.isSliderDown())

            drag_pt = QPointF(float(groove.center().x()), 2.0)
            bar.mouseMoveEvent(
                QMouseEvent(
                    QEvent.Type.MouseMove,
                    drag_pt,
                    drag_pt,
                    Qt.MouseButton.NoButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertGreater(bar.value(), bar.minimum())

            bar.mouseReleaseEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    drag_pt,
                    drag_pt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            self.assertFalse(bar.isSliderDown())
        finally:
            widget.close()


if __name__ == "__main__":
    unittest.main()
