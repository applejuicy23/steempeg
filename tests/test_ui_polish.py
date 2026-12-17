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

    def test_short_clip_eof_snap_and_restart_no_500ms_stall(self) -> None:
        from steempeg.ui.player.controls.timeline import TimelineCanvas

        canvas = TimelineCanvas()
        try:
            canvas.fps_timer.stop()

            # 1) Active playback reaching EOF with a frame-PTS gap must glide smoothly
            # to duration_ms rather than teleporting in a single frame.
            canvas.set_duration(2_300)
            canvas.is_playing = True
            canvas.visual_ms = 2_240.0
            canvas.target_ms = 2_240.0
            canvas.set_vlc_time(2_280.0, False, at_eof=True)
            self.assertTrue(canvas._eof_gliding)
            self.assertEqual(canvas.target_ms, 2_300.0)
            self.assertEqual(canvas.visual_ms, 2_240.0)

            # Repeated EOF polls during the glide must not teleport visual_ms.
            canvas.set_vlc_time(2_300.0, False, at_eof=True)
            self.assertTrue(canvas._eof_gliding)
            self.assertEqual(canvas.visual_ms, 2_240.0)

            # Advance in 20ms slices at 1.0x until parked cleanly at exact duration_ms.
            canvas.last_frame_time = time.perf_counter() - 0.020
            canvas.process_60fps_frame()
            self.assertGreaterEqual(canvas.visual_ms, 2_255.0)
            self.assertLessEqual(canvas.visual_ms, 2_275.0)
            self.assertTrue(canvas._eof_gliding)

            canvas.last_frame_time = time.perf_counter() - 0.020
            canvas.process_60fps_frame()
            self.assertGreaterEqual(canvas.visual_ms, 2_275.0)
            self.assertLessEqual(canvas.visual_ms, 2_295.0)
            self.assertTrue(canvas._eof_gliding)

            canvas.last_frame_time = time.perf_counter() - 0.020
            canvas.process_60fps_frame()
            self.assertEqual(canvas.visual_ms, 2_300.0)
            self.assertFalse(canvas._eof_gliding)

            # A 120ms frame spike during EOF glide must be capped (<= ~25ms step), not teleport.
            canvas.is_playing = True
            canvas.visual_ms = 2_240.0
            canvas.target_ms = 2_240.0
            canvas.set_vlc_time(2_280.0, False, at_eof=True)
            self.assertTrue(canvas._eof_gliding)
            canvas.last_frame_time = time.perf_counter() - 0.120
            canvas.process_60fps_frame()
            self.assertLessEqual(canvas.visual_ms, 2_266.0)
            self.assertTrue(canvas._eof_gliding)

            # Already-paused or large-gap EOF (> 500ms * speed) must snap immediately.
            canvas._eof_gliding = False
            canvas.is_playing = False
            canvas.visual_ms = 2_240.0
            canvas.target_ms = 2_240.0
            canvas.set_vlc_time(2_280.0, False, at_eof=True)
            self.assertEqual(canvas.visual_ms, 2_300.0)
            self.assertFalse(canvas._eof_gliding)

            canvas.is_playing = True
            canvas.visual_ms = 1_500.0
            canvas.target_ms = 1_500.0
            canvas.set_vlc_time(2_280.0, False, at_eof=True)
            self.assertEqual(canvas.visual_ms, 2_300.0)
            self.assertFalse(canvas._eof_gliding)

            # force_jump must cancel any active EOF glide immediately.
            canvas.is_playing = True
            canvas.visual_ms = 2_250.0
            canvas.target_ms = 2_250.0
            canvas.set_vlc_time(2_280.0, False, at_eof=True)
            self.assertTrue(canvas._eof_gliding)
            canvas.force_jump(0.0, seek=False)
            self.assertFalse(canvas._eof_gliding)
            self.assertEqual(canvas.visual_ms, 0.0)

            # Normal mid-clip manual pause must still preserve frozen visual_ms.
            canvas.is_playing = True
            canvas.visual_ms = 1_150.0
            canvas.target_ms = 1_150.0
            canvas.set_vlc_time(1_100.0, False, at_eof=False)
            self.assertEqual(canvas.visual_ms, 1_150.0)

            # 2) Non-user seek (EOF restart / clip open) releases on first playing sample.
            canvas.force_jump(0.0, seek=False)
            canvas.user_seek_lock_time = 0.0
            canvas.is_playing = True
            canvas.notify_player_seeking()
            self.assertTrue(canvas._seek_hold_active)
            self.assertFalse(canvas._seek_hold_user_initiated)
            canvas.set_vlc_time(33.0, True)
            self.assertFalse(canvas._seek_hold_active)
            self.assertEqual(canvas.visual_ms, 33.0)

            # 3) Fresh clip open starting at 0 snaps to first playing sample even <500ms.
            canvas.set_duration(0)
            canvas.set_duration(2_300)
            canvas.is_playing = False
            canvas.set_vlc_time(180.0, True)
            self.assertEqual(canvas.visual_ms, 180.0)
        finally:
            canvas.close()

    def test_eof_restart_unblocks_first_valid_position_within_grace(self) -> None:
        from types import SimpleNamespace
        from steempeg.ui.player.controller import PlayerMixin
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget

        timeline = CustomTimelineWidget()
        try:
            timeline.setEnabled(True)
            player = SimpleNamespace(
                seeking=False,
                eof_reached=True,
                time_pos=2.28,
                pause=False,
                dwidth=320,
            )
            host = SimpleNamespace(
                _is_switching=False,
                _awaiting_first_frame=False,
                player=player,
                custom_timeline=timeline,
                _ignore_vlc_until=time.time() + 10.0,
                _restart_from_eof=True,
                _restart_from_eof_target_ms=0.0,
                _last_video_width=320,
                _preview_clip_path=None,
                _pending_trim_restore=None,
                _remux_quality_hold_active=False,
                _playback_loading_active=False,
                ui=SimpleNamespace(),
                _playback_duration_sec=lambda: 2.3,
                _get_trim_preview_controller=lambda: SimpleNamespace(
                    in_manual_gap_mode=False
                ),
                _sync_play_button_icon=lambda *, paused=True: None,
                _apply_video_border=lambda _active: None,
                _update_playback_loading_state=lambda: None,
            )
            timeline.set_duration(2_300)
            timeline.force_jump(0.0, seek=False)
            timeline.canvas.user_seek_lock_time = 0.0

            # Stale eof_reached=True right after restart must be ignored.
            PlayerMixin.update_ui_from_vlc(host)
            self.assertEqual(timeline.canvas.visual_ms, 0.0)
            self.assertTrue(host._restart_from_eof)

            # Stale time_pos near old EOF with eof_reached=False must also be ignored.
            player.eof_reached = False
            player.time_pos = 2.28
            PlayerMixin.update_ui_from_vlc(host)
            self.assertEqual(timeline.canvas.visual_ms, 0.0)
            self.assertTrue(host._restart_from_eof)

            # Real restarted frame near 0:00 must apply immediately despite grace window.
            player.time_pos = 0.033
            PlayerMixin.update_ui_from_vlc(host)
            self.assertFalse(host._restart_from_eof)
            self.assertAlmostEqual(timeline.canvas.visual_ms, 33.0, places=3)
        finally:
            timeline.close()

    def test_remove_preview_vf_noop_when_empty_and_finish_switch_idempotent(self) -> None:
        from types import SimpleNamespace
        from steempeg.ui.player import preview_quality as pq
        from steempeg.ui.player.controller import PlayerMixin

        class _FakePlayer:
            def __init__(self, vf):
                self.props = {"vf": vf}
                self.commands = []
                self.writes = []

            def __getitem__(self, key):
                return self.props[key]

            def __setitem__(self, key, val):
                self.writes.append((key, val))
                self.props[key] = val

            def command(self, *args):
                self.commands.append(args)
                if args[:2] == ("vf", "remove"):
                    self.props["vf"] = []

        # Empty vf must not issue any vf remove commands or property writes.
        empty_player = _FakePlayer([])
        pq.remove_preview_vf(empty_player)
        self.assertEqual(empty_player.commands, [])
        self.assertEqual(empty_player.writes, [])

        # Existing @steempeg_preview filter must still be removed cleanly.
        tagged_player = _FakePlayer([{"label": pq.VF_LABEL, "enabled": True}])
        pq.remove_preview_vf(tagged_player)
        self.assertTrue(tagged_player.commands)
        self.assertEqual(tagged_player.props["vf"], [])

        # _finish_preview_switch must only run once per _media_switch_gen.
        flushes: list[int] = []
        host = SimpleNamespace(
            _media_switch_gen=7,
            _preview_switch_finished_gen=None,
            _awaiting_first_frame=False,
            _is_switching=True,
            _pending_trim_restore=None,
            _pending_open_seek=None,
            _open_seek_timer_armed=False,
            _first_frame_probe_pending=lambda _g: False,
            _kick_linux_embed_surface=lambda: None,
            _flush_deferred_clip_open_work=lambda g: flushes.append(g),
        )
        PlayerMixin._finish_preview_switch(host, 7)
        PlayerMixin._finish_preview_switch(host, 7)
        self.assertEqual(flushes, [7])
        self.assertFalse(host._is_switching)

    def test_eof_avoids_blocking_pause_and_rubberband_only_off_1x(self) -> None:
        from types import SimpleNamespace
        from steempeg.ui.player.controller import PlayerMixin
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget

        class _TrackingPlayer:
            def __init__(self) -> None:
                self.seeking = False
                self.eof_reached = True
                self.time_pos = 2.25
                self.dwidth = 320
                self.speed = 1.0
                self._pause = False
                self.pause_writes: list[bool] = []
                self.props: dict[str, object] = {}
                self.af_writes: list[object] = []

            @property
            def pause(self) -> bool:
                return self._pause

            @pause.setter
            def pause(self, val: bool) -> None:
                self.pause_writes.append(bool(val))
                self._pause = bool(val)

            def __getitem__(self, key: str):
                return self.props.get(key)

            def __setitem__(self, key: str, val: object) -> None:
                if key == "af":
                    self.af_writes.append(val)
                self.props[key] = val

        timeline = CustomTimelineWidget()
        try:
            timeline.setEnabled(True)
            timeline.canvas.fps_timer.stop()
            player = _TrackingPlayer()
            synced_icons: list[bool] = []
            host = SimpleNamespace(
                _is_switching=False,
                _awaiting_first_frame=False,
                player=player,
                custom_timeline=timeline,
                _ignore_vlc_until=0.0,
                _restart_from_eof=False,
                _restart_from_eof_target_ms=0.0,
                _last_video_width=320,
                _preview_clip_path=None,
                _pending_trim_restore=None,
                _remux_quality_hold_active=False,
                _playback_loading_active=False,
                ui=SimpleNamespace(),
                _playback_duration_sec=lambda: 2.3,
                _get_trim_preview_controller=lambda: SimpleNamespace(
                    in_manual_gap_mode=False
                ),
                _sync_play_button_icon=lambda *, paused=True: synced_icons.append(paused),
                _apply_video_border=lambda _active: None,
                _update_playback_loading_state=lambda: None,
                _mpv_has_media=lambda: True,
                _sync_mpv_pitch_filter=lambda s: PlayerMixin._sync_mpv_pitch_filter(host, s),
            )
            timeline.set_duration(2_300)
            timeline.canvas.is_playing = True
            timeline.canvas.visual_ms = 2_250.0
            timeline.canvas.target_ms = 2_250.0

            # EOF must not synchronously write player.pause = True (blocks Qt UI on WASAPI).
            PlayerMixin.update_ui_from_vlc(host)
            self.assertEqual(player.pause_writes, [])
            self.assertEqual(synced_icons, [True])
            self.assertTrue(timeline.canvas._eof_gliding)

            # Pressing the timeline at EOF must not resume playback on release.
            PlayerMixin.on_timeline_press(host)
            self.assertFalse(host.was_playing_before_drag)

            # rubberband is attached only when speed != 1.0x and cleared back at 1.0x.
            PlayerMixin.set_vlc_speed(host, 10)
            self.assertEqual(player.af_writes, [])
            PlayerMixin.set_vlc_speed(host, 15)
            self.assertEqual(player.af_writes, ["rubberband"])
            PlayerMixin.set_vlc_speed(host, 20)
            self.assertEqual(player.af_writes, ["rubberband"])
            PlayerMixin.set_vlc_speed(host, 10)
            self.assertEqual(player.af_writes, ["rubberband", ""])
        finally:
            timeline.close()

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

    def test_square_fit_pixmap_exact_logical_size_at_fractional_dpr(self) -> None:
        from PySide6.QtGui import QPixmap

        from steempeg.ui.icon_utils import app_logo_pixmap, square_fit_pixmap

        src = QPixmap(200, 200)
        for dpr in (1.0, 1.1, 1.2, 1.25, 1.5):
            fitted = square_fit_pixmap(src, 16, dpr=dpr)
            logical = fitted.width() / max(1.0, float(fitted.devicePixelRatio()))
            self.assertEqual(logical, 16.0)
            self.assertGreaterEqual(fitted.devicePixelRatio(), 2.0)

        logo = app_logo_pixmap(16, dpr=1.1)
        self.assertIsNotNone(logo)
        self.assertFalse(logo.isNull())
        self.assertEqual(logo.width() / float(logo.devicePixelRatio()), 16.0)

    def test_pro_badge_and_chrome_buttons_paint_cleanly(self) -> None:
        from PySide6.QtGui import QIcon, QPixmap
        from PySide6.QtCore import QSize

        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.interface_scale import InterfaceScale
        from steempeg.ui.widgets.chrome_buttons import (
            CenteredIconChipButton,
            SmoothTrimButton,
        )
        from steempeg.ui.widgets.pro_badge import ProBadge

        for badge_size in ("title", "splash"):
            badge = ProBadge(size=badge_size)
            try:
                pix = badge.grab()
                self.assertFalse(pix.isNull())
            finally:
                badge.close()

        trim_btn = SmoothTrimButton(" Trim")
        trim_btn.setIcon(QIcon(get_resource_path("trim_icon.png")))
        trim_btn.setIconSize(QSize(16, 16))
        trim_btn.setFixedHeight(30)
        try:
            scale = InterfaceScale(1.2)
            for active in (False, True):
                trim_btn.apply_trim_scale(active, scale)
                self.assertFalse(trim_btn.grab().isNull())
            trim_btn.setEnabled(False)
            self.assertFalse(trim_btn.grab().isNull())
        finally:
            trim_btn.close()

        chip = CenteredIconChipButton("#4a9fd8", corner_radius=8.0, border_px=2.0)
        chip.setFixedSize(28, 28)
        chip.setIcon(QIcon(get_resource_path("settings.png")))
        chip.setIconSize(QSize(16, 16))
        try:
            pix = QPixmap(chip.size())
            chip.render(pix)
            self.assertFalse(pix.isNull())
        finally:
            chip.close()

    def test_whats_new_artwork_selection_and_click_toggle(self) -> None:
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent

        from steempeg.ui.release_communication import WhatsNewDialog

        auto_dlg = WhatsNewDialog("62", "61", "https://example.com/changelog")
        try:
            self.assertIsNotNone(auto_dlg._support_artwork)
            self.assertEqual(auto_dlg._support_artwork.current_artwork, "bughunter_chupi.png")
        finally:
            auto_dlg.close()

        manual_dlg = WhatsNewDialog("62", None, "https://example.com/changelog")
        try:
            lbl = manual_dlg._support_artwork
            self.assertIsNotNone(lbl)
            self.assertEqual(lbl.current_artwork, "bullhorn_chupi.png")
            pt = QPointF(10.0, 10.0)
            click = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                pt,
                pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            lbl.mousePressEvent(click)
            self.assertEqual(lbl.current_artwork, "bughunter_chupi.png")
            lbl.mousePressEvent(click)
            self.assertEqual(lbl.current_artwork, "bullhorn_chupi.png")
        finally:
            manual_dlg.close()

    def test_timeline_clears_ghost_hover_on_window_deactivate(self) -> None:
        from PySide6.QtCore import QEvent

        from steempeg.ui.player.controls.timeline import TimelineCanvas

        canvas = TimelineCanvas()
        try:
            canvas.set_duration(60_000)
            canvas.is_hovering = True
            canvas.hover_x = 125.0
            canvas.eventFilter(canvas, QEvent(QEvent.Type.WindowDeactivate))
            self.assertFalse(canvas.is_hovering)
            self.assertEqual(canvas.hover_x, -1.0)
        finally:
            canvas.close()

    def test_update_center_major_tag_badge_splits_star_and_title(self) -> None:
        from steempeg.ui.update_center import _MajorTagBadge

        badge = _MajorTagBadge()
        try:
            badge.set_marker_text("★ Multi-Trim and Smart Renderer v2")
            self.assertFalse(badge.isHidden())
            self.assertEqual(badge._star_label.text(), "★")
            self.assertEqual(badge._text_label.text(), "Multi-Trim and Smart Renderer v2")

            badge.set_marker_text(None)
            self.assertTrue(badge.isHidden())
        finally:
            badge.close()

    def test_tinted_pixmap_preserves_supersampled_dpr_and_circle_rim(self) -> None:
        from PySide6.QtGui import QColor, QPixmap

        from steempeg.ui.icon_assets import tinted_pixmap
        from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap

        pix = tinted_pixmap("trim_icon.png", "#bda4f0", 14)
        self.assertFalse(pix.isNull())
        self.assertEqual(pix.width() / max(1.0, float(pix.devicePixelRatio())), 14.0)

        src = QPixmap(64, 64)
        src.fill(QColor("#a88bdb"))
        for dpr in (0.9, 1.2, 1.4):
            circle = shaped_game_icon_pixmap(src, 22, ICON_SHAPE_CIRCLE, dpr=dpr)
            self.assertEqual(circle.width() / float(circle.devicePixelRatio()), 22.0)
            img = circle.toImage()
            # Outer corner / edge rim must remain transparent (not hard-clipped).
            self.assertEqual(img.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(img.pixelColor(img.width() // 2, 0).alpha(), 0)
            self.assertEqual(img.pixelColor(img.width() // 2, img.height() - 1).alpha(), 0)

    def test_toolbar_buttons_render_history_queue_and_filter_alignment(self) -> None:
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QPixmap

        from steempeg.ui.icon_utils import app_logo_pixmap
        from steempeg.ui.render_queue_history import RenderQueueHistoryDialog
        from steempeg.ui.render_queue_panel import RenderQueuePanel
        from steempeg.ui.ui_density import COMFORT
        from steempeg.ui.widgets.chrome_buttons import (
            AlignedIconTextButton,
            CenteredToolbarIconButton,
        )
        from steempeg.ui.widgets.filter_pill_button import FilterPillButton

        hist_dlg = RenderQueueHistoryDialog([])
        try:
            self.assertGreaterEqual(hist_dlg._btn_clear.height(), 32)
            self.assertIsInstance(hist_dlg._btn_clear, AlignedIconTextButton)
            self.assertFalse(hist_dlg._btn_clear.grab().isNull())
        finally:
            hist_dlg.close()

        panel = RenderQueuePanel()
        try:
            panel.apply_density(COMFORT)
            self.assertIsInstance(panel._btn_history, CenteredToolbarIconButton)
            self.assertIsInstance(panel._btn_clear, AlignedIconTextButton)
            self.assertLessEqual(panel._btn_history.iconSize().width(), 16)
            self.assertEqual(panel._btn_clear.iconSize(), QSize(14, 14))
            pix = QPixmap(panel._btn_history.size())
            panel._btn_history.render(pix)
            self.assertFalse(pix.isNull())
        finally:
            panel.close()

        fpill = FilterPillButton()
        try:
            self.assertIsInstance(fpill._btn, CenteredToolbarIconButton)
            self.assertFalse(fpill._btn.grab().isNull())
        finally:
            fpill.close()

        p1 = app_logo_pixmap(16, dpr=1.0)
        p2 = app_logo_pixmap(16, dpr=1.0)
        self.assertIsNotNone(p1)
        self.assertIsNotNone(p2)
        self.assertEqual(p1.cacheKey(), p2.cacheKey())

    def test_whats_new_github_button_has_aligned_icon_and_video_outline_padding(self) -> None:
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QPushButton, QSizePolicy

        from steempeg.ui import ui_theme as ut
        from steempeg.ui.release_communication import WhatsNewDialog
        from steempeg.ui.update_center import _MajorTagBadge

        dlg = WhatsNewDialog("62", None, "https://example.com/changelog")
        try:
            btns = [
                b for b in dlg.findChildren(QPushButton)
                if "GitHub Issues" in b.text()
            ]
            self.assertEqual(len(btns), 1)
            self.assertFalse(btns[0].icon().isNull())
            self.assertEqual(btns[0].iconSize(), QSize(16, 16))
        finally:
            dlg.close()

        badge = _MajorTagBadge()
        try:
            self.assertEqual(badge.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Expanding)
        finally:
            badge.close()

        css = ut.player_video_wrapper_stylesheet(chrome_outline=True)
        self.assertIn("border-right: 1px solid", css)
        self.assertIn("padding-right: 1px", css)

    def test_render_history_lazy_scroll_paging_and_site_majors_cache(self) -> None:
        import tempfile
        from unittest.mock import patch

        from steempeg.render.queue_history import RenderBatchRecord
        from steempeg.services import release_catalog as rc
        from steempeg.ui.render_queue_history import RenderQueueHistoryDialog

        batches = [
            RenderBatchRecord(
                id=f"b{i}",
                started_at="2026-12-13T00:00:00Z",
                finished_at="2026-12-13T00:01:00Z",
                cancelled=False,
                jobs=[],
            )
            for i in range(15)
        ]
        dlg = RenderQueueHistoryDialog(batches)
        try:
            self.assertEqual(dlg._loaded_batch_count, 6)
            self.assertFalse(dlg._more_label.isHidden())
            dlg._on_history_scroll(1000)
            self.assertEqual(dlg._loaded_batch_count, 12)
            dlg._on_history_scroll(1000)
            self.assertEqual(dlg._loaded_batch_count, 15)
            self.assertTrue(dlg._more_label.isHidden())
        finally:
            dlg.close()

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = os.path.join(tmpdir, "site_majors.json")
            with patch.object(rc, "_site_majors_cache_path", return_value=cache_file):
                sample = {"62.0": ("Multi-Trim and Smart Renderer v2", "Details")}
                rc.save_site_majors_cache(sample)
                loaded = rc.load_site_majors_cache()
                self.assertEqual(loaded, sample)

    def test_linux_queue_hover_uses_fixed_tool_canvas_and_runs_slide_anim(self) -> None:
        from unittest.mock import patch

        from PySide6.QtCore import QPropertyAnimation, Qt
        from PySide6.QtWidgets import QWidget
        from steempeg.ui.queue_hover import QueueHoverController

        win = QWidget()
        win.resize(960, 600)
        win.move(100, 80)
        win.show()
        fake_app = SimpleNamespace(
            ui=win,
            _portable_shell=False,
            is_fullscreen=False,
            is_theater=False,
            render_queue_panel=None,
            _queue_on_left=lambda: False,
        )
        ctrl = None
        try:
            with patch("steempeg.ui.queue_hover._use_linux_tool_overlay", return_value=True):
                ctrl = QueueHoverController(fake_app)
                self.assertTrue(bool(ctrl._overlay.windowFlags() & Qt.WindowType.Tool))
                self.assertTrue(
                    ctrl._overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
                )
                ctrl._enabled = True
                ctrl._overlay._from_left = False
                ctrl._overlay._panel_w = 360

                ctrl._overlay.set_slide(0.3)
                geom_mid = ctrl._overlay.geometry()
                card_mid_x = ctrl._overlay._card.x()

                ctrl._overlay.set_slide(1.0)
                geom_open = ctrl._overlay.geometry()
                card_open_x = ctrl._overlay._card.x()

                self.assertEqual(geom_mid, geom_open)
                self.assertGreater(card_mid_x, card_open_x)

                ctrl._overlay.set_slide(0.0)
                ctrl._show_overlay()
                ctrl._run_slide(1.0, animated=True)
                self.assertEqual(
                    ctrl._overlay._anim.state(),
                    QPropertyAnimation.State.Running,
                )
        finally:
            if ctrl is not None:
                from PySide6.QtWidgets import QApplication

                qapp = QApplication.instance()
                if qapp is not None:
                    qapp.removeEventFilter(ctrl)
                ctrl._overlay._anim.stop()
                ctrl._watch.stop()
                ctrl._hide_timer.stop()
                ctrl._overlay._grip.close()
                ctrl._overlay.close()
            win.close()

    def test_press_feedback_invalidates_parent_margin_on_enable_toggle(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QPushButton, QVBoxLayout, QWidget
        from steempeg.ui.widgets.press_feedback import install_press_feedback_chip

        container = QWidget()
        container.resize(260, 80)
        lay = QVBoxLayout(container)
        lay.setContentsMargins(10, 10, 10, 10)
        btn = QPushButton("Start", container)
        lay.addWidget(btn)
        container.show()
        install_press_feedback_chip(btn)
        try:
            calls = []
            orig_update = container.update

            def _capture_update(*args):
                if len(args) == 1:
                    calls.append(args[0])
                return orig_update(*args)

            with patch.object(container, "update", side_effect=_capture_update):
                btn.setEnabled(False)
                btn.setEnabled(True)

            expected = btn.geometry().adjusted(-2, -2, 2, 2)
            expanded_calls = [
                r for r in calls if hasattr(r, "width") and r.width() > btn.geometry().width()
                and r.height() > btn.geometry().height()
            ]
            self.assertGreaterEqual(len(expanded_calls), 2)
            self.assertIn(expected, expanded_calls)
        finally:
            container.close()

    def test_update_center_notes_custom_scrollbar_linux_only(self) -> None:
        from unittest.mock import patch

        from steempeg.ui import update_center as uc
        from steempeg.ui.widgets.vertical_scrollbar import SteempegVerticalScrollBar

        with patch.object(uc.sys, "platform", "linux"):
            dlg_linux = uc.UpdateCenterDialog(local_backups=[], defer_fetch=True)
            try:
                self.assertIsInstance(
                    dlg_linux._notes.verticalScrollBar(),
                    SteempegVerticalScrollBar,
                )
                self.assertIn("QScrollBar:vertical", dlg_linux._notes.styleSheet())
            finally:
                dlg_linux.close()

        with patch.object(uc.sys, "platform", "win32"):
            dlg_win = uc.UpdateCenterDialog(local_backups=[], defer_fetch=True)
            try:
                self.assertNotIsInstance(
                    dlg_win._notes.verticalScrollBar(),
                    SteempegVerticalScrollBar,
                )
            finally:
                dlg_win.close()

    def test_format_display_path_native_separators(self) -> None:
        from steempeg.infra.paths import format_display_path

        self.assertEqual(format_display_path(None), "")
        self.assertEqual(format_display_path("   "), "")
        self.assertEqual(
            format_display_path("C:/Users/apple/rendered_videos\\clip.mp4", sep="\\"),
            r"C:\Users\apple\rendered_videos\clip.mp4",
        )
        self.assertEqual(
            format_display_path(r"\\server\share/dir//clip.mp4", sep="\\"),
            r"\\server\share\dir\clip.mp4",
        )
        self.assertEqual(
            format_display_path(r"/home/deck\Videos//clip.mp4", sep="/"),
            "/home/deck/Videos/clip.mp4",
        )

    def test_job_output_and_folder_normalizers_use_native_sep(self) -> None:
        import os

        from steempeg.infra.paths import format_display_path
        from steempeg.render.queue import RenderJob, RenderJobSettings
        from steempeg.render.queue_display import format_job_output
        from steempeg.ui.settings_prefs import (
            normalize_export_folder,
            normalize_screenshots_folder,
        )

        mixed_export = "C:/Users/apple/rendered_videos\\out"
        mixed_shots = "C:/Users/apple\\Screenshots//sub"
        self.assertEqual(normalize_export_folder(mixed_export), format_display_path(mixed_export))
        self.assertEqual(
            normalize_screenshots_folder(mixed_shots),
            format_display_path(mixed_shots),
        )
        self.assertNotIn("/" if os.sep == "\\" else "\\", normalize_export_folder(mixed_export))

        job = RenderJob(
            clip_path="clip_1_2_3",
            game_name="Test",
            clip_date="2026-12-14",
            clip_time="03:00",
            game_icon_path="",
            settings=RenderJobSettings(),
            output_file="C:/Users/apple/rendered_videos\\clip_1.mp4",
        )
        self.assertEqual(
            format_job_output(job),
            f"📁 {format_display_path(job.output_file)}",
        )

    def test_qt_live_interface_scale_setting_and_linux_qt6112(self) -> None:
        from steempeg.ui import windows_native_scale as wns
        from steempeg.ui.settings_prefs import (
            KEY_EXPERIMENTAL_NATIVE_SCALE,
            KEY_LIVE_INTERFACE_SCALE,
            load_experimental_native_scale,
            load_live_interface_scale,
        )

        self.assertTrue(load_live_interface_scale({}))
        self.assertTrue(load_experimental_native_scale({}))
        self.assertFalse(load_live_interface_scale({KEY_LIVE_INTERFACE_SCALE: False}))
        self.assertFalse(load_live_interface_scale({KEY_EXPERIMENTAL_NATIVE_SCALE: False}))
        self.assertEqual(
            load_experimental_native_scale({KEY_LIVE_INTERFACE_SCALE: False}),
            load_live_interface_scale({KEY_LIVE_INTERFACE_SCALE: False}),
        )
        self.assertIn("6.11.2", wns._TESTED_QT_VERSIONS["linux"])

    def test_default_export_folder_stores_empty_for_portability(self) -> None:
        import tempfile

        from steempeg.infra.paths import default_rendered_videos_dir, format_display_path
        from steempeg.ui.settings_prefs import (
            KEY_PERMANENT_EXPORT_FOLDER,
            default_export_dir,
            export_folder_to_store,
            resolve_permanent_export_folder,
            sync_export_folder_to_settings,
        )

        default_dir = default_rendered_videos_dir()
        self.assertEqual(export_folder_to_store(None), "")
        self.assertEqual(export_folder_to_store(default_dir), "")
        self.assertEqual(export_folder_to_store(default_dir.replace("\\", "/")), "")

        with tempfile.TemporaryDirectory() as tmp:
            expected_custom = format_display_path(tmp)
            self.assertEqual(export_folder_to_store(tmp), expected_custom)
            self.assertEqual(
                resolve_permanent_export_folder(
                    {
                        KEY_PERMANENT_EXPORT_FOLDER: "",
                        "render_export_settings": {"save_dir": tmp},
                    }
                ),
                default_export_dir(),
            )
            self.assertEqual(
                resolve_permanent_export_folder({KEY_PERMANENT_EXPORT_FOLDER: tmp}),
                expected_custom,
            )

            class _FakeApp:
                def __init__(self) -> None:
                    self.saved: dict[str, object] = {
                        "render_export_settings": {"save_dir": tmp}
                    }

                def load_user_settings(self) -> dict[str, object]:
                    return dict(self.saved)

                def save_user_settings(self, key: str, value: object) -> None:
                    self.saved[key] = value

            fake = _FakeApp()
            sync_export_folder_to_settings(fake, default_dir)
            self.assertEqual(fake.saved[KEY_PERMANENT_EXPORT_FOLDER], "")
            self.assertEqual(fake.saved["render_export_settings"], {"save_dir": ""})

            sync_export_folder_to_settings(fake, tmp)
            self.assertEqual(fake.saved[KEY_PERMANENT_EXPORT_FOLDER], expected_custom)
            self.assertEqual(
                fake.saved["render_export_settings"], {"save_dir": expected_custom}
            )


if __name__ == "__main__":
    unittest.main()
