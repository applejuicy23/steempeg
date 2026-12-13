"""Automated tests for Steempeg v62 Phase 2 (Multi-Trim timeline UX & MPV preview)."""
from __future__ import annotations

import os
import unittest

from steempeg.core.trim_model import (
    PRIMARY_SEGMENT_COLOR,
    TrimModel,
    TrimSegment,
)
from steempeg.core.trim_preview import MultiTrimPreviewController, PreviewAction


class MultiTrimPreviewControllerTests(unittest.TestCase):
    """Deterministic tests for the pure-Python Multi-Trim MPV preview coordinator."""

    @staticmethod
    def _segments() -> tuple[TrimSegment, ...]:
        return (
            TrimSegment(id="s1", start_ms=2_000, end_ms=5_000, color=PRIMARY_SEGMENT_COLOR),
            TrimSegment(id="s2", start_ms=10_000, end_ms=14_000, color="#2dd4bf"),
            TrimSegment(id="s3", start_ms=20_000, end_ms=25_000, color="#fb7185"),
        )

    def test_single_tm_remains_noop_and_sequence_order_is_ignored(self) -> None:
        ctrl = MultiTrimPreviewController()
        single = (self._segments()[0],)
        act = ctrl.evaluate(
            pos_ms=4_995,
            segments=single,
            is_playing=True,
            at_eof=False,
            repeat_enabled=True,
            user_scrubbing=False,
            now=1.0,
        )
        self.assertEqual(act, PreviewAction("none"))

        # Phase 2 must always preview in chronological timeline order (not v63 sequence).
        segs = self._segments()
        act = ctrl.evaluate(
            pos_ms=3_000,
            segments=segs,
            is_playing=True,
            at_eof=False,
            repeat_enabled=False,
            user_scrubbing=False,
            now=2.0,
        )
        self.assertEqual(act, PreviewAction("none"))
        self.assertEqual(ctrl.current_segment_index, 0)

        act2 = ctrl.evaluate(
            pos_ms=4_990,
            segments=segs,
            is_playing=True,
            at_eof=False,
            repeat_enabled=False,
            user_scrubbing=False,
            now=2.1,
        )
        self.assertEqual(act2, PreviewAction("seek", 10_000.0))

    def test_chronological_gap_skipping_pending_guard_and_finish(self) -> None:
        ctrl = MultiTrimPreviewController()
        segs = self._segments()

        # Playing inside segment 0.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=2_500,
                segments=segs,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=10.0,
            ),
            PreviewAction("none"),
        )

        # Reaching end of segment 0 seeks across gap to segment 1 start.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=4_990,
                segments=segs,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=10.2,
            ),
            PreviewAction("seek", 10_000.0),
        )

        # While async MPV seek is still settling, stale positions must NOT emit extra seeks.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=5_010,
                segments=segs,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=10.25,
            ),
            PreviewAction("none"),
        )

        # MPV arrives at segment 1 -> clears pending seek, plays smoothly.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=10_020,
                segments=segs,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=10.30,
            ),
            PreviewAction("none"),
        )
        self.assertEqual(ctrl.current_segment_index, 1)

        # Reaching end of segment 1 seeks to segment 2.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=13_990,
                segments=segs,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=11.0,
            ),
            PreviewAction("seek", 20_000.0),
        )

        # MPV arrives at segment 2 and plays to its end -> finishes cleanly.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=20_050,
                segments=segs,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=11.05,
            ),
            PreviewAction("none"),
        )
        finish = ctrl.evaluate(
            pos_ms=24_990,
            segments=segs,
            is_playing=True,
            at_eof=False,
            repeat_enabled=False,
            user_scrubbing=False,
            now=12.0,
        )
        self.assertEqual(finish, PreviewAction("finish", 25_000.0))
        self.assertTrue(ctrl.is_finished)

    def test_touching_segments_play_seamlessly_and_repeat_wraps_to_first(self) -> None:
        ctrl = MultiTrimPreviewController()
        touching = (
            TrimSegment(id="a", start_ms=1_000, end_ms=5_000, color=PRIMARY_SEGMENT_COLOR),
            TrimSegment(id="b", start_ms=5_000, end_ms=9_000, color="#2dd4bf"),
        )

        self.assertEqual(
            ctrl.evaluate(
                pos_ms=3_000,
                segments=touching,
                is_playing=True,
                at_eof=False,
                repeat_enabled=True,
                user_scrubbing=False,
                now=1.0,
            ),
            PreviewAction("none"),
        )
        # Seam boundary end_0 == start_1 -> no redundant seek.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=4_990,
                segments=touching,
                is_playing=True,
                at_eof=False,
                repeat_enabled=True,
                user_scrubbing=False,
                now=1.5,
            ),
            PreviewAction("none"),
        )
        self.assertEqual(ctrl.current_segment_index, 1)

        # End of last segment with Always Repeat -> wraps to first segment start.
        wrap = ctrl.evaluate(
            pos_ms=8_990,
            segments=touching,
            is_playing=True,
            at_eof=False,
            repeat_enabled=True,
            user_scrubbing=False,
            now=2.0,
        )
        self.assertEqual(wrap, PreviewAction("seek", 1_000.0))

        # Wait while EOF/old position is still in flight; then wrap again at EOF.
        ctrl2 = MultiTrimPreviewController()
        self.assertEqual(
            ctrl2.evaluate(
                pos_ms=9_000,
                segments=touching,
                is_playing=False,
                at_eof=True,
                repeat_enabled=True,
                user_scrubbing=False,
                now=3.0,
            ),
            PreviewAction("seek", 1_000.0),
        )

    def test_manual_seek_into_gap_does_not_bounce_back(self) -> None:
        ctrl = MultiTrimPreviewController()
        segs = self._segments()

        # User seeks into the gap (7_000ms) while paused -> stays put.
        ctrl.notify_manual_seek(7_000.0, segs)
        self.assertTrue(ctrl.in_manual_gap_mode)
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=7_000,
                segments=segs,
                is_playing=False,
                at_eof=False,
                repeat_enabled=True,
                user_scrubbing=False,
                now=1.0,
            ),
            PreviewAction("none"),
        )

        # User presses Play inside the gap -> plays forward cleanly instead of jumping away.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=7_500,
                segments=segs,
                is_playing=True,
                at_eof=False,
                repeat_enabled=True,
                user_scrubbing=False,
                now=1.5,
            ),
            PreviewAction("none"),
        )

        # Once playback reaches segment 1, gap-skipping resumes normally.
        self.assertEqual(
            ctrl.evaluate(
                pos_ms=10_100,
                segments=segs,
                is_playing=True,
                at_eof=False,
                repeat_enabled=True,
                user_scrubbing=False,
                now=2.0,
            ),
            PreviewAction("none"),
        )
        self.assertFalse(ctrl.in_manual_gap_mode)
        self.assertEqual(ctrl.current_segment_index, 1)

        # Close gap (>40ms) pending seek tolerance must NOT treat pre-seek pos as arrived.
        narrow_gap = (
            TrimSegment(id="g1", start_ms=1_000, end_ms=3_000, color=PRIMARY_SEGMENT_COLOR),
            TrimSegment(id="g2", start_ms=3_100, end_ms=5_000, color="#2dd4bf"),
        )
        ctrl3 = MultiTrimPreviewController()
        ctrl3.evaluate(
            pos_ms=2_000,
            segments=narrow_gap,
            is_playing=True,
            at_eof=False,
            repeat_enabled=False,
            user_scrubbing=False,
            now=5.0,
        )
        self.assertEqual(
            ctrl3.evaluate(
                pos_ms=2_990,
                segments=narrow_gap,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=5.1,
            ),
            PreviewAction("seek", 3_100.0),
        )
        # Pre-seek position 2_995 must stay pending and NOT falsely resolve + double-seek.
        self.assertEqual(
            ctrl3.evaluate(
                pos_ms=2_995,
                segments=narrow_gap,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=5.12,
            ),
            PreviewAction("none"),
        )
        self.assertEqual(
            ctrl3.evaluate(
                pos_ms=3_020,
                segments=narrow_gap,
                is_playing=True,
                at_eof=False,
                repeat_enabled=False,
                user_scrubbing=False,
                now=5.14,
            ),
            PreviewAction("none"),
        )


class QtTimelinePhase2Tests(unittest.TestCase):
    """Offscreen Qt tests for Multi-Trim timeline interactions, menus, zoom, and Undo/Redo."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def _make_timeline(self, duration_ms: int = 60_000, width: int = 640):
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget

        widget = CustomTimelineWidget()
        widget.set_duration(duration_ms)
        widget.resize(width, widget.height())
        widget.canvas.resize(width, widget.canvas.scaled_height)
        return widget

    def _cleanup_timeline(self, widget) -> None:
        widget.canvas.fps_timer.stop()
        if hasattr(widget.canvas, "preview_widget"):
            widget.canvas.preview_widget.close()
        if hasattr(widget.canvas, "text_tooltip"):
            widget.canvas.text_tooltip.close()
        widget.close()
        widget.deleteLater()

    def test_context_menu_new_trim_split_remove_and_availability(self) -> None:
        widget = self._make_timeline(60_000)
        canvas = widget.canvas
        try:
            # 1) Empty track offers "Start new trim" enabled -> starts at clicked ms (Exact).
            menu1, actions1 = canvas.build_track_context_menu(20_000)
            self.assertIn("new_trim", actions1)
            self.assertTrue(actions1["new_trim"].isEnabled())
            self.assertEqual(actions1["new_trim"].text(), "Start new trim")
            menu1.close()

            s1 = canvas.add_trim_at(20_000)
            assert s1 is not None
            self.assertEqual(s1.start_ms, 20_000)
            self.assertEqual(s1.end_ms, 30_000)
            self.assertEqual(s1.color, PRIMARY_SEGMENT_COLOR)

            # With an existing trim, empty track label becomes "New trim".
            menu_next, actions_next = canvas.build_track_context_menu(5_000)
            self.assertEqual(actions_next["new_trim"].text(), "New trim")
            menu_next.close()

            # 2) Inside segment offers "Split here" (valid vs edge) and "Remove Trim".
            menu_edge, act_edge = canvas.build_track_context_menu(20_200)
            self.assertIn("split_trim", act_edge)
            self.assertFalse(act_edge["split_trim"][0].isEnabled())
            self.assertIn("remove_trim", act_edge)
            menu_edge.close()

            menu_mid, act_mid = canvas.build_track_context_menu(25_000)
            self.assertTrue(act_mid["split_trim"][0].isEnabled())
            menu_mid.close()

            # Split leaves neighbors unaffected and creates two valid segments.
            parts = canvas.split_trim_at(s1.id, 25_000)
            self.assertIsNotNone(parts)
            assert parts is not None
            left, right = parts
            self.assertEqual((left.start_ms, left.end_ms), (20_000, 25_000))
            self.assertEqual((right.start_ms, right.end_ms), (25_000, 30_000))
            self.assertTrue(canvas.trim_controller.is_multi_trim)

            # 3) Tiny gap (<500ms) disables "New trim".
            canvas.trim_controller.add_segment(0, 19_700, clamp=False)
            menu_tiny, act_tiny = canvas.build_track_context_menu(19_850)
            self.assertIn("new_trim", act_tiny)
            self.assertFalse(act_tiny["new_trim"].isEnabled())
            self.assertEqual(act_tiny["new_trim"].text(), "New trim (Not enough space)")
            menu_tiny.close()

            # 4) Remove all segments cleanly disables Trim Mode.
            for seg_id in [s.id for s in canvas.trim_controller.segments]:
                self.assertTrue(canvas.remove_trim_segment(seg_id))
            self.assertFalse(canvas.is_trim_mode)
        finally:
            self._cleanup_timeline(widget)

    def test_mouse_selection_drag_undo_and_zoom_scale_hit_testing(self) -> None:
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from steempeg.ui.interface_scale import InterfaceScale

        widget = self._make_timeline(60_000, width=800)
        canvas = widget.canvas
        try:
            s1 = canvas.trim_controller.add_segment(5_000, 15_000)
            s2 = canvas.trim_controller.add_segment(30_000, 42_000)
            assert s1 and s2
            self.assertEqual(canvas.trim_controller.active_segment_id, s2.id)

            seeks: list[int] = []
            canvas.seek_requested.connect(seeks.append)

            def _send_mouse(kind, x: float, y: float) -> None:
                ev = QMouseEvent(
                    kind,
                    QPointF(x, y),
                    QPointF(x, y),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                if kind == QMouseEvent.Type.MouseButtonPress:
                    canvas.mousePressEvent(ev)
                elif kind == QMouseEvent.Type.MouseMove:
                    canvas.mouseMoveEvent(ev)
                else:
                    canvas.mouseReleaseEvent(ev)

            # Hit-testing across zoom levels and InterfaceScale (100%, 125%, 150%).
            for pct in (100, 125, 150):
                canvas.set_interface_scale(InterfaceScale(pct, 100))
                for zoom in (1.0, 5.0, 20.0):
                    widget.set_zoom_state(zoom, 0)
                    y_mid = (
                        (canvas._TRACK_Y + canvas._TRACK_H * 0.5)
                        * canvas.interface_scale.factor
                    )
                    x_s1 = canvas.ms_to_x(10_000)
                    x_s2 = canvas.ms_to_x(36_000)
                    x_gap = canvas.ms_to_x(22_000)
                    self.assertEqual(canvas.segment_at_pos(x_s1, y_mid).id, s1.id)
                    self.assertEqual(canvas.segment_at_pos(x_s2, y_mid).id, s2.id)
                    self.assertIsNone(canvas.segment_at_pos(x_gap, y_mid))
                    self.assertEqual(
                        canvas._trim_handle_hit(canvas.ms_to_x(s1.end_ms), y_mid),
                        (s1.id, "trim_r"),
                    )

            widget.set_zoom_state(1.0, 0)
            canvas.set_interface_scale(InterfaceScale(100, 100))
            y_mid = canvas._TRACK_Y + canvas._TRACK_H * 0.5

            # Clicking gap seeks playhead without changing active segment (still s2).
            seeks.clear()
            _send_mouse(QMouseEvent.Type.MouseButtonPress, canvas.ms_to_x(22_000), y_mid)
            _send_mouse(QMouseEvent.Type.MouseButtonRelease, canvas.ms_to_x(22_000), y_mid)
            self.assertTrue(len(seeks) >= 1)
            self.assertEqual(canvas.trim_controller.active_segment_id, s2.id)

            # Clicking body of s1 activates s1 AND still seeks playhead there.
            seeks.clear()
            _send_mouse(QMouseEvent.Type.MouseButtonPress, canvas.ms_to_x(10_000), y_mid)
            _send_mouse(QMouseEvent.Type.MouseButtonRelease, canvas.ms_to_x(10_000), y_mid)
            self.assertEqual(canvas.trim_controller.active_segment_id, s1.id)
            self.assertTrue(len(seeks) >= 1)

            # Active controls (trim_start_ms / set_active_end_to) operate on s1 now!
            canvas.trim_controller.set_active_end_to(18_000, uno_reverse=False)
            self.assertEqual(canvas.trim_model.get_segment(s1.id).end_ms, 18_000)
            self.assertEqual(canvas.trim_model.get_segment(s2.id).end_ms, 42_000)

            # Dragging s1's right handle past s2 clamps at touching seam (end_1 == start_2)
            # and records ONE undo step!
            undo_before = len(canvas.trim_model._undo_stack)
            _send_mouse(QMouseEvent.Type.MouseButtonPress, canvas.ms_to_x(18_000), y_mid)
            _send_mouse(QMouseEvent.Type.MouseMove, canvas.ms_to_x(24_000), y_mid)
            _send_mouse(QMouseEvent.Type.MouseMove, canvas.ms_to_x(35_000), y_mid)
            _send_mouse(QMouseEvent.Type.MouseButtonRelease, canvas.ms_to_x(35_000), y_mid)
            self.assertEqual(len(canvas.trim_model._undo_stack), undo_before + 1)
            self.assertEqual(canvas.trim_controller.model.get_segment(s1.id).end_ms, 30_000)

            # Touching seam hit-test: left of 30_000 -> s1 trim_r; right -> s2 trim_l.
            seam_x = canvas.ms_to_x(30_000)
            self.assertEqual(
                canvas._trim_handle_hit(seam_x - 2.0, y_mid),
                (s1.id, "trim_r"),
            )
            self.assertEqual(
                canvas._trim_handle_hit(seam_x + 2.0, y_mid),
                (s2.id, "trim_l"),
            )

            # Undo restores s1 end to 18_000; Redo brings it back to 30_000.
            self.assertTrue(canvas.trim_controller.undo())
            self.assertEqual(canvas.trim_controller.model.get_segment(s1.id).end_ms, 18_000)
            self.assertTrue(canvas.trim_controller.redo())
            self.assertEqual(canvas.trim_controller.model.get_segment(s1.id).end_ms, 30_000)

            # Paint smoke render with Multi-Trim segments does not raise.
            canvas.grab()
        finally:
            self._cleanup_timeline(widget)

    def test_fullscreen_event_filter_undo_redo_and_lineedit_protection(self) -> None:
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QLineEdit, QWidget
        from steempeg.ui.player.fullscreen import FullscreenEventFilter

        class _Host:
            def __init__(self, ui_win):
                self.ui = ui_win
                self.player_footer_frame = None
                self.is_fullscreen = False
                self._is_closing = False
                self.calls: list[str] = []

            def undo_trim(self) -> bool:
                self.calls.append("undo")
                return True

            def redo_trim(self) -> bool:
                self.calls.append("redo")
                return True

        win = QWidget()
        edit = QLineEdit(win)
        host = _Host(win)
        filt = FullscreenEventFilter(host)
        try:
            win.show()
            self._app.processEvents()

            z_ev = QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier
            )
            y_ev = QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier
            )
            sz_ev = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Z,
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
            )

            # Focus NOT on text box -> filter handles Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z.
            edit.clearFocus()
            win.setFocus()
            self._app.processEvents()
            self.assertTrue(filt.eventFilter(win, z_ev))
            self.assertTrue(filt.eventFilter(win, y_ev))
            self.assertTrue(filt.eventFilter(win, sz_ev))
            self.assertEqual(host.calls, ["undo", "redo", "redo"])

            # Focus inside QLineEdit -> filter MUST NOT steal Undo/Redo!
            host.calls.clear()
            edit.setFocus()
            self._app.processEvents()
            self.assertFalse(filt.eventFilter(edit, z_ev))
            self.assertFalse(filt.eventFilter(edit, y_ev))
            self.assertEqual(host.calls, [])
        finally:
            win.close()
            win.deleteLater()

    def test_repeat_menu_stop_available_and_session_snapshot_restored(self) -> None:
        widget = self._make_timeline(60_000)
        canvas = widget.canvas
        try:
            clip_path = os.path.abspath("dummy_multi_repeat_clip.mp4")
            canvas._session_repeat_ranges.clear()
            canvas.set_repeat_clip(clip_path)
            s1 = canvas.trim_controller.add_segment(2_000, 8_000)
            s2 = canvas.trim_controller.add_segment(15_000, 22_000)
            assert s1 and s2

            # Repeat enabled inside Multi-Trim: repeat_bounds is None (no single ab_loop),
            # is_repeat_active is True, and Stop repeating is available even in gaps.
            canvas.set_repeat_enabled(True)
            self.assertIsNone(canvas.repeat_bounds)
            self.assertTrue(canvas.is_repeat_active)

            menu_gap, act_gap = canvas.build_track_context_menu(10_000)
            self.assertIn("repeat", act_gap)
            self.assertEqual(act_gap["repeat"].text(), "Stop repeating")
            menu_gap.close()

            # Switching clips and returning restores Multi-Trim repeat snapshot.
            canvas.set_repeat_clip(None)
            canvas.disable_trim_mode(record_undo=False, clear_history=True)
            self.assertFalse(canvas.is_trim_mode)

            restored = canvas.set_repeat_clip(clip_path)
            self.assertTrue(restored)
            self.assertTrue(canvas.repeat_enabled)
            self.assertTrue(canvas.trim_controller.is_multi_trim)
            self.assertEqual(
                canvas.trim_controller.snapshot.range_tuples_ms(),
                [(2_000, 8_000), (15_000, 22_000)],
            )
            canvas._session_repeat_ranges.clear()
        finally:
            self._cleanup_timeline(widget)

    def test_toggle_play_without_always_repeat_does_not_teleport_from_third_trim(self) -> None:
        from types import SimpleNamespace
        from steempeg.ui.player.controller import PlayerMixin

        widget = self._make_timeline(60_000)
        canvas = widget.canvas
        try:
            s1 = canvas.trim_controller.add_segment(1_000, 4_000)
            s2 = canvas.trim_controller.add_segment(10_000, 14_000)
            s3 = canvas.trim_controller.add_segment(25_000, 30_000)
            assert s1 and s2 and s3
            canvas.set_repeat_enabled(False)

            preview = MultiTrimPreviewController()
            preview._finished = True  # Simulate stale finished flag from earlier playback

            seeks: list[float] = []
            host = PlayerMixin.__new__(PlayerMixin)
            host.custom_timeline = widget
            host._trim_preview_controller = preview
            host.player = SimpleNamespace(
                path="clip.mp4",
                eof_reached=False,
                pause=True,
            )
            host._safe_mpv_seek = lambda sec: seeks.append(sec) or True
            host._ignore_playback_stall = lambda _sec: None
            host._sync_play_button_icon = lambda *, paused: None

            host.toggle_play()

            self.assertEqual(seeks, [])
            self.assertFalse(preview.is_finished)
            self.assertFalse(host.player.pause)
        finally:
            self._cleanup_timeline(widget)


if __name__ == "__main__":
    unittest.main()
