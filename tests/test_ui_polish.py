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

    def test_interface_scale_qt_live_moved_and_synced_in_settings(self) -> None:
        from PySide6.QtWidgets import QApplication, QLabel, QPushButton

        from steempeg.ui.interface_scale import InterfaceScaleController
        from steempeg.ui.settings_dialog import SettingsDialog
        from steempeg.ui.settings_prefs import (
            INTERFACE_SCALE_LABELS,
            KEY_INTERFACE_SCALE,
            KEY_TEST_NEW_FULLSCREEN,
            load_test_new_fullscreen,
        )

        app = QApplication.instance() or QApplication([])
        # Retired fullscreen grey-flash workaround always defaults to skipped.
        self.assertTrue(load_test_new_fullscreen({KEY_TEST_NEW_FULLSCREEN: False}))

        steps = tuple(v for v, _ in INTERFACE_SCALE_LABELS if v)
        ctrl = InterfaceScaleController(100, steps, app)
        ctrl.set_shortcuts_enabled(False)
        # Queue a delayed change and make sure set_percent_now overrides it even when hotkeys are off.
        ctrl.request_percent(110)
        self.assertFalse(ctrl.set_percent_now(999))
        self.assertTrue(ctrl.set_percent_now(125))
        self.assertEqual(ctrl.scale.percent, 125)
        self.assertFalse(ctrl._timer.isActive())

        saved_store: dict[str, object] = {KEY_INTERFACE_SCALE: 125}

        class _FakeApp:
            def __init__(self) -> None:
                self._suppress_live_scale_save = False

            def load_user_settings(self) -> dict[str, object]:
                return dict(saved_store)

            def save_user_settings(self, key: str, value: object) -> bool:
                saved_store[key] = value
                return True

        prev_ctrl = getattr(app, "native_interface_scale", None)
        app.native_interface_scale = ctrl
        dlg = None
        try:
            fake = _FakeApp()
            dlg = SettingsDialog(app=fake, prepared_settings=dict(saved_store))
            dlg.finish_preparation()
            # Qt Live checkbox lives in Interface scale; fullscreen grey-flash toggle is gone.
            self.assertEqual(dlg._chk_live_interface_scale.text(), "Qt Live")
            self.assertFalse(hasattr(dlg, "_chk_test_new_fullscreen"))
            self.assertEqual(dlg._combo_interface_scale.currentData(), 125)

            # No restart hint text and no Restart app button in the Interface scale row.
            scale_hints = [
                lbl.text() for lbl in dlg.findChildren(QLabel)
                if "after restarting Steempeg" in lbl.text()
            ]
            self.assertEqual(scale_hints, [])
            self.assertEqual(
                len([b for b in dlg.findChildren(QPushButton) if b.text() == "Restart app"]),
                1,  # Only the Shell section keeps its Restart app button.
            )

            # Ctrl+/Ctrl- while Settings is open syncs dropdown without marking Apply dirty.
            ctrl.set_percent_now(140)
            self.assertEqual(dlg._combo_interface_scale.currentData(), 140)
            self.assertFalse(dlg._form_has_unsaved_changes())

            # Changing Scale in Settings and calling Apply applies live immediately.
            dlg._combo_interface_scale.setCurrentIndex(
                dlg._combo_interface_scale.findData(0)
            )
            self.assertTrue(dlg._form_has_unsaved_changes())
            deferred = dlg._persist_settings()
            self.assertIsNotNone(deferred)
            for fn in deferred:
                fn()
            self.assertEqual(saved_store[KEY_INTERFACE_SCALE], 0)
            self.assertEqual(ctrl.scale.percent, 100)

            # Reopening Settings after a live hotkey change syncs combo to live scale.
            ctrl.set_percent_now(110)
            dlg.refresh_before_opening(dict(saved_store))
            self.assertEqual(dlg._combo_interface_scale.currentData(), 110)
        finally:
            if dlg is not None:
                dlg.close()
                dlg.deleteLater()
            if prev_ctrl is None:
                try:
                    delattr(app, "native_interface_scale")
                except AttributeError:
                    pass
            else:
                app.native_interface_scale = prev_ctrl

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

    def test_playinfo_icons_and_folder_icon_hidpi(self) -> None:
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QColor

        from steempeg.ui.icon_assets import folder_icon, playinfo_icons

        idle, hot = playinfo_icons(16)
        self.assertFalse(idle.isNull())
        self.assertFalse(hot.isNull())
        self.assertGreaterEqual(idle.pixmap(QSize(16, 16), 2.0).width(), 32)
        self.assertGreaterEqual(hot.pixmap(QSize(16, 16), 2.0).width(), 32)

        f1 = folder_icon(14, "#e8e8ec")
        f2 = folder_icon(14, QColor("#e8e8ec"))
        self.assertFalse(f1.isNull())
        self.assertFalse(f2.isNull())
        self.assertGreaterEqual(f1.pixmap(QSize(14, 14), 2.0).width(), 28)

    def test_screenshot_toast_uses_modern_chrome_and_no_emojis(self) -> None:
        import tempfile

        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import QApplication, QWidget

        from steempeg.ui import ui_theme as ut
        from steempeg.ui.player.controller import PlayerMixin
        from steempeg.ui.widgets.chrome_buttons import AlignedIconTextButton

        class _ToastHost(PlayerMixin):
            def __init__(self) -> None:
                self.ui = QWidget()

            def _main_shell_is_minimized(self) -> bool:
                return False

            def _install_screenshot_toast_clickaway(self) -> None:
                pass

            def _hide_screenshot_toast(self) -> None:
                pass

        prev_theme = ut.get_ui_theme()
        host = _ToastHost()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                ut.apply_palette(ut.UI_THEME_TRUE_DARK_OLED)
                host._show_screenshot_toast(tmp)
                self.assertEqual(host._screenshot_toast_title.text(), "Screenshot saved")
                self.assertEqual(
                    host._screenshot_toast_title.font().weight(), QFont.Weight.Bold
                )
                self.assertIsInstance(host._screenshot_toast_btn, AlignedIconTextButton)
                self.assertIsInstance(
                    host._screenshot_toast_open_btn, AlignedIconTextButton
                )
                self.assertEqual(host._screenshot_toast_btn.height(), 32)
                self.assertEqual(host._screenshot_toast_open_btn.height(), 32)
                self.assertIn(
                    "border-radius: 16px",
                    host._screenshot_toast_btn.styleSheet(),
                )
                self.assertIn(
                    "border-radius: 16px",
                    host._screenshot_toast_open_btn.styleSheet(),
                )
                oled_bg = ut.palette_for(ut.UI_THEME_TRUE_DARK_OLED).bg_elevated
                self.assertIn(oled_bg, host._screenshot_toast_panel.styleSheet())

                # Re-showing after switching theme re-tints the cached toast.
                ut.apply_palette(ut.UI_THEME_DEFAULT)
                host._show_screenshot_toast(tmp)
                default_bg = ut.palette_for(ut.UI_THEME_DEFAULT).bg_elevated
                self.assertIn(default_bg, host._screenshot_toast_panel.styleSheet())

                for text in (
                    host._screenshot_toast_title.text(),
                    host._screenshot_toast_label.text(),
                    host._screenshot_toast_btn.text(),
                    host._screenshot_toast_open_btn.text(),
                ):
                    for bad in ("📸", "📋", "📂", "✓"):
                        self.assertNotIn(bad, text)
                self.assertEqual(host._screenshot_toast_btn.text(), "Copy path")
                self.assertEqual(host._screenshot_toast_open_btn.text(), "Open folder")
                self.assertFalse(host._screenshot_toast_btn.icon().isNull())
                self.assertFalse(host._screenshot_toast_open_btn.icon().isNull())

                host._copy_screenshot_dir()
                self.assertEqual(host._screenshot_toast_btn.text(), "Copied")
                self.assertEqual(QApplication.clipboard().text(), os.path.normpath(tmp))
            finally:
                ut.apply_palette(prev_theme)
                if hasattr(host, "_screenshot_toast_timer"):
                    host._screenshot_toast_timer.stop()
                if hasattr(host, "_screenshot_toast"):
                    host._screenshot_toast.close()
                host.ui.close()

    def test_original_help_popup_modern_card_and_dismiss(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QCheckBox, QLabel, QMenu, QPushButton, QWidget

        from steempeg.ui import ui_theme as ut
        from steempeg.ui.render_controller import RenderMixin
        from steempeg.ui.widgets.steempeg_check import SteempegCheckBox

        class _PopupHost(RenderMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.ui.btn_quality_original_help = QPushButton(self.ui)
                self.ui.btn_quality_original_help.setProperty("warning_dismissed", False)
                self.ui.check_smart_renderer = QCheckBox(self.ui)
                self.saved: dict[str, object] = {}

            def save_user_settings(self, key: str, value: object) -> None:
                self.saved[key] = value

        host = _PopupHost()
        captured_menus: list[QMenu] = []

        class _CaptureMenu(QMenu):
            def exec(self, *args, **kwargs):  # noqa: D401, A003
                captured_menus.append(self)
                return None

        try:
            with patch("PySide6.QtWidgets.QMenu", _CaptureMenu):
                host.ui.check_smart_renderer.setChecked(True)
                host.show_original_help_popup()
                self.assertEqual(len(captured_menus), 0)

                host.ui.check_smart_renderer.setChecked(False)
                host.show_original_help_popup()

            self.assertEqual(len(captured_menus), 1)
            menu = captured_menus[0]
            self.assertIn(ut.active_palette().bg_settings_panel, menu.styleSheet())
            badge_labels = [lbl for lbl in menu.findChildren(QLabel) if lbl.text() == "Stream Copy"]
            self.assertEqual(len(badge_labels), 1)
            self.assertIn("#e6a817", badge_labels[0].styleSheet())
            self.assertIn("border: 2px solid #e6a817", badge_labels[0].styleSheet())

            labels = [lbl.text() for lbl in menu.findChildren(QLabel)]
            self.assertIn("Direct Copy warning", labels)
            checks = menu.findChildren(SteempegCheckBox)
            self.assertEqual(len(checks), 1)
            self.assertEqual(checks[0].text(), "I read and understand, don't show this again")
            self.assertFalse(checks[0].isChecked())
            checks[0].setChecked(True)
            self.assertEqual(
                host.saved.get("original_preset_warning_dismissed"), True
            )
            self.assertTrue(host.ui.btn_quality_original_help.isHidden())
        finally:
            for m in captured_menus:
                m.close()
            host.ui.close()

    def test_new_settings_and_start_render_icons_load_and_normalize(self) -> None:
        from PySide6.QtCore import QSize

        from steempeg.ui import icon_assets as ia

        for icon in (
            ia.preview_settings_icon(16),
            ia.render_settings_icon(18),
            ia.marker_settings_icon(22),
            ia.queue_resume_icon(18),
            ia.queue_leave_icon(18),
        ):
            self.assertFalse(icon.isNull())

        # Shaded PNGs must retain multiple luminance levels rather than flat fill.
        for icon, sz in (
            (ia.preview_settings_icon(16), 16),
            (ia.render_settings_icon(18), 18),
        ):
            img = icon.pixmap(QSize(sz, sz), 2.0).toImage()
            lumas = {
                (img.pixelColor(x, y).red() + img.pixelColor(x, y).green()) // 2
                for y in range(img.height())
                for x in range(img.width())
                if img.pixelColor(x, y).alpha() >= 200
            }
            self.assertGreater(len(lumas), 4)

        def _opaque_y_bounds(icon) -> tuple[int, int, int, int]:
            pix = icon.pixmap(QSize(18, 18), 2.0)
            self.assertEqual(pix.size(), QSize(36, 36))
            img = pix.toImage()
            coords = [
                (x, y)
                for y in range(img.height())
                for x in range(img.width())
                if img.pixelColor(x, y).alpha() >= 24
            ]
            self.assertTrue(coords)
            xs = [x for x, _ in coords]
            ys = [y for _, y in coords]
            return min(xs), max(xs), min(ys), max(ys)

        spans: list[tuple[str, int, int]] = []
        for mode in ("deep_verify", "original", "cpu", "hw", "queue"):
            icon = ia.start_render_mode_icon(mode, 18)
            self.assertFalse(icon.isNull())
            min_x, max_x, min_y, max_y = _opaque_y_bounds(icon)
            spans.append((mode, max_x - min_x + 1, max_y - min_y + 1))
        for mode, gw, gh in spans:
            self.assertGreaterEqual(max(gw, gh), 26, (mode, gw, gh))
            self.assertLessEqual(gh, 31, (mode, gw, gh))

        # Icons shift down onto capital-letter vertical center without bottom clipping.
        heights: dict[str, int] = {}
        for name, icon in (
            ("render_settings", ia.render_settings_icon(18)),
            ("pause", ia.pause_render_icon(18)),
            ("cancel", ia.cancel_render_icon(18)),
            ("queue_resume", ia.queue_resume_icon(18)),
            ("start_original", ia.start_render_mode_icon("original", 18)),
        ):
            _, _, min_y, max_y = _opaque_y_bounds(icon)
            self.assertLess(max_y, 36, (name, min_y, max_y))
            self.assertGreater((min_y + max_y) / 2.0, 17.5, (name, min_y, max_y))
            heights[name] = max_y - min_y + 1
        self.assertLess(heights["pause"], heights["render_settings"])
        self.assertLess(heights["queue_resume"], heights["render_settings"])

    def test_start_render_icon_mode_priority_rules(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QCheckBox, QComboBox, QPushButton, QWidget

        from steempeg.ui.render_controller import RenderMixin

        class _ModeHost(RenderMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.ui.btn_start = QPushButton(self.ui)
                self.ui.combo_quality = QComboBox(self.ui)
                self.ui.combo_quality.addItems(
                    ["Original (Lossless, 1440p)", "1440p (2K)", "1080p (FHD)"]
                )
                self.ui.combo_encoder = QComboBox(self.ui)
                self.ui.combo_encoder.addItem("NVENC (NVIDIA GPU)", "h264_nvenc")
                self.ui.combo_encoder.addItem("CPU (Software)", "libx264")
                self.ui.check_pro_deep_verify = QCheckBox(self.ui)

            def _queue_drives_start_cta(self) -> bool:
                return False

            def _queue_pending_count(self) -> int:
                return 0

        host = _ModeHost()
        try:
            with patch("steempeg.ui.render_pro_controls.pro_enabled", return_value=True):
                # Pending queue takes precedence over render mode icons.
                self.assertEqual(host._start_render_icon_mode(pending_queue=2), "queue")

                # PRO Deep bitstream verification overrides both Original and Re-encode.
                host.ui.check_pro_deep_verify.setChecked(True)
                host.ui.combo_quality.setCurrentIndex(0)
                self.assertEqual(host._start_render_icon_mode(pending_queue=0), "deep_verify")
                host.ui.combo_quality.setCurrentIndex(1)
                self.assertEqual(host._start_render_icon_mode(pending_queue=0), "deep_verify")

                # Without deep verify: Original -> rocket; HW -> bolt; CPU -> slow_motion.
                host.ui.check_pro_deep_verify.setChecked(False)
                host.ui.combo_quality.setCurrentIndex(0)
                self.assertEqual(host._start_render_icon_mode(pending_queue=0), "original")

                host.ui.combo_quality.setCurrentIndex(1)
                host.ui.combo_encoder.setCurrentIndex(0)
                self.assertEqual(host._start_render_icon_mode(pending_queue=0), "hw")

                host.ui.combo_encoder.setCurrentIndex(1)
                self.assertEqual(host._start_render_icon_mode(pending_queue=0), "cpu")

                host._sync_start_render_icon(pending_queue=0, force=True)
                self.assertFalse(host.ui.btn_start.icon().isNull())
        finally:
            host.ui.close()

    def test_result_header_and_completion_dialogs_show_yellow_pause_time(self) -> None:
        from steempeg.render.queue import JobStatus, RenderJob, RenderJobSettings
        from steempeg.ui.batch_complete_dialog import BatchCompleteDialog
        from steempeg.ui.render_complete_dialog import RenderCompleteDialog
        from steempeg.ui.render_result_widgets import ResultHeader

        hdr_with_pause = ResultHeader(
            "Clip exported",
            "Ready",
            elapsed_seconds=42.0,
            pause_seconds=15.0,
        )
        hdr_no_pause = ResultHeader(
            "Clip exported",
            "Ready",
            elapsed_seconds=42.0,
            pause_seconds=None,
        )
        hdr_zero_pause = ResultHeader(
            "Clip exported",
            "Ready",
            elapsed_seconds=42.0,
            pause_seconds=0.0,
        )
        try:
            self.assertEqual(hdr_with_pause.elapsed.text(), "Render time: 42.0 s")
            self.assertEqual(hdr_with_pause.pause_elapsed.text(), "Pause Time: 15.0 s")
            self.assertFalse(hdr_with_pause.pause_elapsed.isHidden())
            self.assertIn("#ffcc00", hdr_with_pause.pause_elapsed.styleSheet().lower())

            self.assertTrue(hdr_no_pause.pause_elapsed.isHidden())
            self.assertTrue(hdr_zero_pause.pause_elapsed.isHidden())
        finally:
            hdr_with_pause.close()
            hdr_no_pause.close()
            hdr_zero_pause.close()

        job = RenderJob(
            clip_path="clip_test",
            game_name="Test Game",
            clip_date="2026-12-17",
            clip_time="22:00",
            game_icon_path="",
            settings=RenderJobSettings(output_preset="Original"),
            status=JobStatus.COMPLETED,
            output_file="out.mp4",
        )
        single_dlg = RenderCompleteDialog(
            job,
            "out.mp4",
            elapsed_seconds=69.0,
            pause_seconds=25.0,
        )
        batch_dlg = BatchCompleteDialog(
            [job],
            elapsed_seconds=120.0,
            pause_seconds=30.0,
        )
        try:
            self.assertEqual(single_dlg._result_header.elapsed.text(), "Render time: 1m 09.0s")
            self.assertEqual(single_dlg._result_header.pause_elapsed.text(), "Pause Time: 25.0 s")
            self.assertFalse(single_dlg._result_header.pause_elapsed.isHidden())

            self.assertEqual(batch_dlg._result_header.elapsed.text(), "Render time: 2m 00.0s")
            self.assertEqual(batch_dlg._result_header.pause_elapsed.text(), "Pause Time: 30.0 s")
            self.assertFalse(batch_dlg._result_header.pause_elapsed.isHidden())
        finally:
            single_dlg.close()
            batch_dlg.close()

    def test_queue_history_persists_elapsed_and_pause_seconds_and_subtracts_in_controller(
        self,
    ) -> None:
        import os
        import tempfile
        from unittest.mock import patch

        from PySide6.QtWidgets import QWidget

        from steempeg.render.queue import JobStatus, RenderJob, RenderJobSettings, RenderQueue
        from steempeg.render.queue_history import (
            RenderBatchRecord,
            append_batch,
            load_history,
            snapshot_completed_job,
            snapshot_queue_batch,
        )
        from steempeg.ui.render_controller import RenderMixin

        job = RenderJob(
            clip_path="clip_1",
            game_name="Game",
            clip_date="2026-12-17",
            clip_time="22:00",
            game_icon_path="",
            settings=RenderJobSettings(output_preset="Original"),
            status=JobStatus.COMPLETED,
            output_file="out.mp4",
        )
        single_rec = snapshot_completed_job(
            job, "out.mp4", elapsed_seconds=65.4321, pause_seconds=12.5
        )
        self.assertAlmostEqual(single_rec.elapsed_seconds or 0.0, 65.4321)
        self.assertAlmostEqual(single_rec.pause_seconds or 0.0, 12.5)

        q = RenderQueue()
        q.add(job)
        batch_rec = snapshot_queue_batch(
            q, started_at="2026-12-17T20:00:00+00:00", elapsed_seconds=90.0, pause_seconds=5.25
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            hist_path = os.path.join(tmpdir, "render_queue_history.json")
            append_batch(hist_path, batch_rec)
            append_batch(hist_path, single_rec)
            loaded = load_history(hist_path)
            self.assertEqual(len(loaded), 2)
            self.assertAlmostEqual(loaded[0].elapsed_seconds or 0.0, 65.432)
            self.assertAlmostEqual(loaded[0].pause_seconds or 0.0, 12.5)
            self.assertAlmostEqual(loaded[1].elapsed_seconds or 0.0, 90.0)
            self.assertAlmostEqual(loaded[1].pause_seconds or 0.0, 5.25)

        legacy = RenderBatchRecord.from_dict(
            {"id": "old", "started_at": "", "finished_at": "", "cancelled": False, "jobs": []}
        )
        self.assertIsNotNone(legacy)
        self.assertIsNone(legacy.elapsed_seconds)
        self.assertIsNone(legacy.pause_seconds)

        class _FinishHost(RenderMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.render_thread = type("_T", (), {"paused_seconds": lambda _self: 15.0})()
                self._render_started_monotonic = 100.0
                self._queue_batch_active = True
                self._batch_pause_elapsed_sec = 3.0

            def _sync_queue_job_render_status(self, *args, **kwargs) -> None:
                pass

            def refresh_render_queue_panel(self) -> None:
                pass

            def update_playback_badge(self) -> None:
                pass

            def _persist_render_queue(self) -> None:
                pass

            def process_next_in_queue(self) -> None:
                pass

        host = _FinishHost()
        try:
            host._active_render_job = job
            with (
                patch("steempeg.ui.render_controller.time.monotonic", return_value=165.0),
                patch.object(host, "_save_render_companion_meta"),
            ):
                RenderMixin.on_render_finished(host, True, "", "out.mp4")
            self.assertAlmostEqual(host._last_render_elapsed_sec or 0.0, 50.0)
            self.assertAlmostEqual(host._last_render_pause_sec or 0.0, 15.0)
            self.assertAlmostEqual(host._batch_pause_elapsed_sec, 18.0)

            host._batch_started_monotonic = 50.0
            with (
                patch("steempeg.ui.render_controller.time.monotonic", return_value=168.0),
                patch.object(host, "_restore_render_performance_prefs"),
                patch("steempeg.ui.render_controller.set_settings_panel_locked"),
                patch.object(host, "_repaint_render_status_frame"),
                patch.object(host, "_update_start_button_label"),
                patch.object(host, "_release_idle_queue_preview_stamp"),
                patch.object(host, "_sync_queue_player_and_dash_chrome"),
                patch.object(host, "_archive_batch_to_history"),
                patch.object(host, "update_status_indicator"),
                patch.object(host, "update_final_setup"),
                patch.object(host, "_notify_render_outcome"),
                patch.object(host, "_show_batch_complete_dialog"),
            ):
                host.render_queue = q
                RenderMixin._finish_queue_batch(host)
            self.assertAlmostEqual(host._last_batch_elapsed_sec or 0.0, 100.0)
            self.assertAlmostEqual(host._last_batch_pause_sec or 0.0, 18.0)
        finally:
            host.ui.close()

    def test_clip_health_menu_uses_severity_icons_and_wrench(self) -> None:
        from PySide6.QtWidgets import QWidget, QWidgetAction

        from steempeg.core.dash.health import ClipHealth, ClipHealthReport
        from steempeg.ui.icon_assets import (
            health_issue_critical_pixmap,
            health_issue_info_pixmap,
            health_issue_warning_pixmap,
            health_issue_wrench_pixmap,
        )
        from steempeg.ui.player.clip_health_chrome import (
            build_clip_health_menu,
            classify_health_issue,
        )

        # All four health-issue pixmap helpers render non-blank HiDPI glyphs.
        def _opaque_colors(pix):
            img = pix.toImage()
            return [
                img.pixelColor(x, y)
                for y in range(img.height())
                for x in range(img.width())
                if img.pixelColor(x, y).alpha() >= 80
            ]

        crit_cols = _opaque_colors(health_issue_critical_pixmap(15, dpr=2.0))
        warn_cols = _opaque_colors(health_issue_warning_pixmap(15, dpr=2.0))
        info_cols = _opaque_colors(health_issue_info_pixmap(15, dpr=2.0))
        wrench_cols = _opaque_colors(health_issue_wrench_pixmap(15, dpr=2.0))
        self.assertTrue(crit_cols and warn_cols and info_cols and wrench_cols)
        self.assertGreater(
            sum(c.red() for c in crit_cols) / len(crit_cols),
            sum(c.green() for c in crit_cols) / len(crit_cols) + 50,
        )
        self.assertGreater(
            sum(c.red() + c.green() for c in warn_cols) / len(warn_cols),
            sum(c.blue() for c in warn_cols) / len(warn_cols) * 2,
        )
        self.assertTrue(all(c.red() >= 220 and c.blue() >= 220 for c in info_cols))
        self.assertTrue(all(c.red() >= 220 and c.blue() >= 220 for c in wrench_cols))

        # Classification covers all requested issue categories.
        self.assertEqual(
            classify_health_issue("Reconstructed manifest only (no original session.mpd)"),
            "reconstructed",
        )
        self.assertEqual(classify_health_issue("No audio track on disk"), "info")
        self.assertEqual(
            classify_health_issue("Audio/video start offset 2.3s (video ~0.0s, audio ~2.3s)"),
            "warning",
        )
        self.assertEqual(
            classify_health_issue("Corrupt decode timeline jump: 37s between first fragments"),
            "warning",
        )
        self.assertEqual(
            classify_health_issue("Empty or unreadable folder", report_level=ClipHealth.DEAD),
            "critical",
        )

        # Popup menu adds padded QWidgetAction rows without leading "• " bullets.
        host = QWidget()
        try:
            report = ClipHealthReport(
                ClipHealth.DEGRADED,
                [
                    "Reconstructed manifest only (no original session.mpd)",
                    "No audio track on disk",
                    "Audio/video start offset 2.3s (video ~0.0s, audio ~2.3s)",
                ],
            )
            menu = build_clip_health_menu(host, report)
            issue_rows = [
                act.defaultWidget()
                for act in menu.actions()
                if isinstance(act, QWidgetAction)
                and act.defaultWidget() is not None
                and act.defaultWidget().property("health_issue_kind") is not None
            ]
            self.assertEqual(len(issue_rows), 3)
            self.assertEqual(
                [w.property("health_issue_kind") for w in issue_rows],
                ["reconstructed", "info", "warning"],
            )
            for row_widget in issue_rows:
                self.assertGreaterEqual(row_widget.layout().spacing(), 8)
                text = row_widget.property("health_issue_text") or ""
                self.assertFalse(text.startswith("•"))
        finally:
            host.close()

    def test_new_clip_watcher_is_readonly_and_emits_clip_removed(self) -> None:
        import os
        import shutil
        import tempfile

        from steempeg.core.dash.discovery import find_mpd_paths_readonly
        from steempeg.services.new_clip_watcher import (
            NewClipWatcher,
            clip_is_complete,
            read_clip_duration_sec,
        )

        with tempfile.TemporaryDirectory() as tmp:
            clips_dir = os.path.join(tmp, "clips")
            clip_dir = os.path.join(clips_dir, "clip_3513350_20261218_000001")
            video_dir = os.path.join(clip_dir, "video", "fg_1")
            os.makedirs(video_dir, exist_ok=True)
            with open(os.path.join(clip_dir, "clip.pb"), "wb") as f:
                f.write(b"\x08\x01")
            mpd_path = os.path.join(video_dir, "session.mpd")
            with open(mpd_path, "w", encoding="utf-8") as f:
                f.write(
                    '<MPD mediaPresentationDuration="PT12.0S"><Period>'
                    '<SegmentTemplate presentationTimeOffset="1000000" '
                    'timescale="1000000"/></Period></MPD>'
                )

            watcher = NewClipWatcher()
            watcher.start([clips_dir])

            # Adding and inspecting a transient clip never writes session_fixed.mpd.
            transient = os.path.join(clips_dir, "clip_3513350_20261218_000002")
            t_vid = os.path.join(transient, "video", "fg_2")
            os.makedirs(t_vid, exist_ok=True)
            with open(os.path.join(transient, "clip.pb"), "wb") as f:
                f.write(b"\x08\x02")
            with open(os.path.join(t_vid, "session.mpd"), "w", encoding="utf-8") as f:
                f.write(
                    '<MPD mediaPresentationDuration="PT11.5S"><Period>'
                    '<SegmentTemplate presentationTimeOffset="5000000" '
                    'timescale="1000000"/></Period></MPD>'
                )

            watcher._on_container_changed(clips_dir)
            self.assertEqual(
                find_mpd_paths_readonly(transient),
                [os.path.join(t_vid, "session.mpd")],
            )
            self.assertTrue(clip_is_complete(transient))
            self.assertAlmostEqual(read_clip_duration_sec(transient) or 0.0, 11.5)
            self.assertFalse(os.path.exists(os.path.join(t_vid, "session_fixed.mpd")))

            # Removing the transient folder triggers clip_removed cleanly.
            removed: list[str] = []
            watcher.clip_removed.connect(removed.append)
            shutil.rmtree(transient)
            watcher._on_container_changed(clips_dir)
            self.assertEqual(removed, [os.path.normpath(transient)])
            watcher.stop()

    def test_format_render_elapsed_tenths_and_rollover(self) -> None:
        from steempeg.ui.render_result_widgets import format_render_elapsed

        self.assertEqual(format_render_elapsed(None), "")
        self.assertEqual(format_render_elapsed(-1.0), "")
        self.assertEqual(format_render_elapsed(float("nan")), "")
        self.assertEqual(format_render_elapsed(0.0), "0.0 s")
        self.assertEqual(format_render_elapsed(0.385), "0.4 s")
        self.assertEqual(format_render_elapsed(14.548), "14.5 s")
        self.assertEqual(format_render_elapsed(59.96), "1m 00.0s")
        self.assertEqual(format_render_elapsed(93.4), "1m 33.4s")
        self.assertEqual(format_render_elapsed(3661.24), "1h 01m 01.2s")

    def test_temporary_steam_clip_ignored_across_watcher_scanner_and_cache(self) -> None:
        import os
        import shutil
        import tempfile
        import time

        from steempeg.core.steam_recording_metadata import is_temporary_steam_clip
        from steempeg.library.clips_library_cache import (
            clips_from_library_cache,
            save_clips_library_cache,
        )
        from steempeg.library.scan import ScannedClip, discover_clip_paths
        from steempeg.services.new_clip_watcher import NewClipWatcher

        def _write_clip(folder: str, fg_name: str, pb_bytes: bytes | None) -> None:
            video_dir = os.path.join(folder, "video", fg_name)
            os.makedirs(video_dir, exist_ok=True)
            if pb_bytes is not None:
                with open(os.path.join(folder, "clip.pb"), "wb") as handle:
                    handle.write(pb_bytes)
            with open(os.path.join(video_dir, "session.mpd"), "w", encoding="utf-8") as handle:
                handle.write(
                    '<MPD mediaPresentationDuration="PT12.0S"><Period>'
                    '<SegmentTemplate presentationTimeOffset="1000000" '
                    'timescale="1000000"/></Period></MPD>'
                )

        with tempfile.TemporaryDirectory() as tmp:
            clips_dir = os.path.join(tmp, "clips")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(clips_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)

            perm = os.path.join(clips_dir, "clip_3513350_20261123_105437")
            temp_immediate = os.path.join(clips_dir, "clip_3513350_20261217_223348")
            temp_delayed = os.path.join(clips_dir, "clip_3513350_20261217_223400")
            no_pb = os.path.join(clips_dir, "clip_3513350_20261217_223500")
            ghost = os.path.join(clips_dir, "clip_3513350_20261217_212922")

            _write_clip(perm, "fg_3513350_20261123_105330", b"\x10\x01\x40\x00")
            _write_clip(no_pb, "fg_3513350_20261123_105331", None)

            self.assertFalse(is_temporary_steam_clip(perm))
            self.assertFalse(is_temporary_steam_clip(no_pb))
            self.assertFalse(is_temporary_steam_clip(os.path.join(tmp, "missing_clip")))

            watcher = NewClipWatcher()
            ready: list[str] = []
            removed: list[str] = []
            watcher.new_clip_ready.connect(ready.append)
            watcher.clip_removed.connect(removed.append)
            watcher.start([clips_dir])

            # Case 1: temporary=1 present when container fires.
            _write_clip(temp_immediate, "fg_3513350_20261123_105330", b"\x10\x01\x40\x01")
            self.assertTrue(is_temporary_steam_clip(temp_immediate))
            watcher._on_container_changed(clips_dir)
            self.assertNotIn(temp_immediate, watcher._pending)

            # Case 2: folder appears without clip.pb first, then clip.pb with temporary=1 arrives.
            _write_clip(temp_delayed, "fg_3513350_20261123_105330", None)
            watcher._on_container_changed(clips_dir)
            self.assertIn(temp_delayed, watcher._pending)
            with open(os.path.join(temp_delayed, "clip.pb"), "wb") as handle:
                handle.write(b"\x10\x01\x40\x01")
            watcher._pending[temp_delayed]["stable_at"] = time.monotonic() - 10.0
            watcher._check_pending()
            self.assertNotIn(temp_delayed, watcher._pending)
            self.assertEqual(ready, [])

            # Scanner keeps the permanent clip (even sharing fg_3513350_20261123_105330)
            # and drops both temporary clips.
            discovered, _dupes = discover_clip_paths([clips_dir])
            norm_discovered = [os.path.normpath(p) for p in discovered]
            self.assertIn(os.path.normpath(perm), norm_discovered)
            self.assertNotIn(os.path.normpath(temp_immediate), norm_discovered)
            self.assertNotIn(os.path.normpath(temp_delayed), norm_discovered)

            # Cache loader with require_exists=True drops vanished ghosts and temporary clips.
            def _row(path: str) -> ScannedClip:
                return ScannedClip(
                    full_path=path,
                    game_name="   Wuthering Waves",
                    rec_type="🎬 Clip",
                    date_display="18 December 2026\n01:30 AM",
                    duration_str="11s",
                    app_id="3513350",
                    icon_disk_path="",
                    use_unknown_icon=False,
                    health_level="healthy",
                    health_issues=[],
                )

            save_clips_library_cache(
                cache_dir,
                library_roots=[clips_dir],
                clips=[_row(perm), _row(temp_immediate), _row(ghost)],
            )
            kept = clips_from_library_cache(
                cache_dir,
                library_roots=[clips_dir],
                require_exists=True,
            )
            self.assertEqual(
                [os.path.normpath(r.full_path) for r in kept],
                [os.path.normpath(perm)],
            )

            # Deleting temporary clips does not trigger clip_removed.
            shutil.rmtree(temp_immediate)
            shutil.rmtree(temp_delayed)
            watcher._on_container_changed(clips_dir)
            self.assertEqual(removed, [])
            watcher.stop()

    def test_remove_library_clip_paths_surgical_without_grid_rebuild(self) -> None:
        import os
        import tempfile

        from PySide6.QtCore import QSize, Qt
        from PySide6.QtWidgets import (
            QListWidget,
            QListWidgetItem,
            QTableWidget,
            QTableWidgetItem,
            QWidget,
        )

        from steempeg.library.scan import ScannedClip
        from steempeg.ui.library.controller import LibraryMixin
        from steempeg.ui.library.grid_view import ClipCard

        class _StubController(LibraryMixin):
            def __init__(self, paths: list[str]) -> None:
                table = QTableWidget(len(paths), 4)
                grid = QListWidget()
                grid.setViewMode(QListWidget.ViewMode.IconMode)
                rows: list[ScannedClip] = []
                cards: dict[str, ClipCard] = {}
                for row, path in enumerate(paths):
                    item = QTableWidgetItem(f"Game {row}")
                    item.setData(Qt.ItemDataRole.UserRole, path)
                    table.setItem(row, 0, item)
                    for col in range(1, 4):
                        table.setItem(row, col, QTableWidgetItem(str(col)))

                    gitem = QListWidgetItem(grid)
                    gitem.setSizeHint(QSize(200, 140))
                    gitem.setData(Qt.ItemDataRole.UserRole, row)
                    gitem.setData(Qt.ItemDataRole.UserRole + 1, path)
                    card = ClipCard(f"Game {row}", "11s", "CLIP", "", "", row)
                    grid.setItemWidget(gitem, card)
                    cards[path] = card
                    rows.append(
                        ScannedClip(
                            full_path=path,
                            game_name=f"Game {row}",
                            rec_type="🎬 Clip",
                            date_display="Today",
                            duration_str="11s",
                            app_id="3513350",
                            icon_disk_path="",
                            use_unknown_icon=False,
                            health_level="healthy",
                            health_issues=[],
                        )
                    )
                ui = QWidget()
                ui.table_clips = table
                self.ui = ui
                self.grid_clips = grid
                self.cards = cards
                self._library_clip_rows = rows
                self._clip_live_paths = {
                    os.path.normcase(os.path.normpath(p)) for p in paths
                }
                self._clips_visual_selected_rows = {
                    os.path.normcase(os.path.normpath(paths[0]))
                }
                self.rebuilt = False
                self.count_updates = 0

            def build_netflix_grid(self) -> None:
                self.rebuilt = True
                raise AssertionError("build_netflix_grid should not run during surgical removal")

            def _update_library_count_label(self) -> None:
                self.count_updates += 1

        p0 = os.path.join("C:", os.sep, "clips", "clip_3513350_20261218_000000")
        p1 = os.path.join("C:", os.sep, "clips", "clip_3513350_20261218_000001")
        p2 = os.path.join("C:", os.sep, "clips", "clip_3513350_20261218_000002")
        ctrl = _StubController([p0, p1, p2])
        try:
            removed = ctrl._remove_library_clip_paths_from_ui([p0.upper()])
            self.assertEqual(removed, 1)
            self.assertFalse(ctrl.rebuilt)
            self.assertEqual(ctrl.count_updates, 1)
            self.assertEqual(ctrl.ui.table_clips.rowCount(), 2)
            self.assertEqual(ctrl.grid_clips.count(), 2)
            self.assertEqual([r.full_path for r in ctrl._library_clip_rows], [p1, p2])
            self.assertNotIn(os.path.normcase(os.path.normpath(p0)), ctrl._clip_live_paths)
            self.assertNotIn(
                os.path.normcase(os.path.normpath(p0)),
                ctrl._clips_visual_selected_rows,
            )

            # Surviving ClipCard instances must be preserved verbatim with updated row_idx.
            for idx, expected_path in enumerate((p1, p2)):
                gitem = ctrl.grid_clips.item(idx)
                self.assertEqual(gitem.data(Qt.ItemDataRole.UserRole), idx)
                self.assertEqual(gitem.data(Qt.ItemDataRole.UserRole + 1), expected_path)
                self.assertIs(ctrl.grid_clips.itemWidget(gitem), ctrl.cards[expected_path])
                self.assertEqual(ctrl.cards[expected_path].row_idx, idx)

            # Missing folder deletion returns cleanly without raising.
            with tempfile.TemporaryDirectory() as tmp:
                ctrl._rmtree_clip_folder(os.path.join(tmp, "already_gone"))
        finally:
            ctrl.grid_clips.close()
            ctrl.ui.table_clips.close()
            ctrl.ui.close()

    def test_progressive_preseed_paints_first_screen_and_reconciles_worker(self) -> None:
        import os
        import shutil
        import tempfile

        from PySide6.QtCore import Qt
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QComboBox, QListWidget, QTableWidget, QWidget

        from steempeg.library.clips_library_cache import save_clips_library_cache
        from steempeg.library.scan import ScannedClip
        from steempeg.ui.library.controller import LibraryMixin
        from steempeg.ui.library.grid_view import ClipCard

        class _ProgressiveStub(LibraryMixin):
            def __init__(self, cache_dir: str, clips_dir: str) -> None:
                ui = QWidget()
                ui.resize(1600, 960)
                table = QTableWidget(0, 4, ui)
                ui.table_clips = table
                grid = QListWidget(ui)
                grid.setViewMode(QListWidget.ViewMode.IconMode)
                grid.setGeometry(0, 0, 560, 760)
                combo = QComboBox(ui)
                combo.addItem("Default")
                self.ui = ui
                self.grid_clips = grid
                self.combo_sort = combo
                self.cache_dir = cache_dir
                self.clips_folders = [clips_dir]
                self.saved_filter_state = None
                self._clips_progressive_active = True
                self._clips_scan_active = False
                self._scan_snapshot_restore = False
                self._clips_eager_cards_pending = False
                self._clip_health_cache = {}
                self._library_clip_rows = []
                self._clip_live_paths = set()
                self._reset_clips_seen()

            def get_game_icon(self, _app_id: str, *, allow_download: bool = False) -> QIcon:
                return QIcon()

            def _sync_cured_role_on_item(self, _item, _clip_path: str) -> None:
                pass

            def _is_clip_cured(self, _clip_path: str) -> bool:
                return False

            def _clip_live_visible(self) -> bool:
                return True

            def _update_library_count_label(self) -> None:
                pass

            def sync_clip_card_edge_roles(self) -> None:
                pass

            def _notify_update_center_library_ready(self) -> None:
                pass

            def _save_clip_health_cache(self) -> None:
                pass

            def _purge_inferior_session_siblings(self) -> int:
                return 0

            def _progressive_clips_post_settle(self) -> None:
                pass

            def _schedule_clip_duration_backfill(self, *_a, **_kw) -> None:
                pass

        def _row(path: str) -> ScannedClip:
            return ScannedClip(
                full_path=path,
                game_name="   Wuthering Waves",
                rec_type="🎬 Clip",
                date_display="18 December 2026\n01:30 AM",
                duration_str="11s",
                app_id="3513350",
                icon_disk_path="",
                use_unknown_icon=False,
                health_level="healthy",
                health_issues=[],
            )

        with tempfile.TemporaryDirectory() as tmp:
            clips_dir = os.path.join(tmp, "clips")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(clips_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)

            p1 = os.path.join(clips_dir, "clip_3513350_20261218_000010")
            p2 = os.path.join(clips_dir, "clip_3513350_20261218_000020")
            p3 = os.path.join(clips_dir, "clip_3513350_20261218_000030")
            p_ghost = os.path.join(clips_dir, "clip_3513350_20261218_000040")
            p_new = os.path.join(clips_dir, "clip_3513350_20261218_000050")
            for p in (p1, p2, p3, p_new):
                os.makedirs(p, exist_ok=True)

            save_clips_library_cache(
                cache_dir,
                library_roots=[clips_dir],
                clips=[_row(p_ghost), _row(p1), _row(p2), _row(p3)],
            )

            ctrl = _ProgressiveStub(cache_dir, clips_dir)
            try:
                ctrl._progressive_seeded_keys = ctrl._seed_progressive_clips_from_cache(
                    [clips_dir]
                )
                ctrl._progressive_live_keys = set()
                ctrl._progressive_new_rows_added = False

                # Pre-seed dropped vanished p_ghost and materialized visible cards BEFORE show().
                self.assertEqual(ctrl.ui.table_clips.rowCount(), 3)
                self.assertEqual(ctrl.grid_clips.count(), 3)
                initial_paths = [
                    ctrl.grid_clips.item(i).data(Qt.ItemDataRole.UserRole + 1)
                    for i in range(3)
                ]
                self.assertEqual(initial_paths, [p3, p2, p1])
                cards_by_path = {}
                for i, path in enumerate(initial_paths):
                    card = ctrl.grid_clips.itemWidget(ctrl.grid_clips.item(i))
                    self.assertIsInstance(card, ClipCard)
                    cards_by_path[path] = card

                # Simulate p1 disappearing before worker scan finishes while p_new is discovered.
                shutil.rmtree(p1)
                ctrl._on_progressive_clips_batch([_row(p3), _row(p2), _row(p_new)])
                ctrl._on_progressive_clips_finished(3)

                final_paths = [
                    ctrl.grid_clips.item(i).data(Qt.ItemDataRole.UserRole + 1)
                    for i in range(ctrl.grid_clips.count())
                ]
                self.assertEqual(final_paths, [p_new, p3, p2])
                self.assertEqual(ctrl.ui.table_clips.rowCount(), 3)
                # Pre-painted cards for p3 and p2 stayed intact without rebuilding.
                self.assertIs(
                    ctrl.grid_clips.itemWidget(ctrl.grid_clips.item(1)),
                    cards_by_path[p3],
                )
                self.assertIs(
                    ctrl.grid_clips.itemWidget(ctrl.grid_clips.item(2)),
                    cards_by_path[p2],
                )
            finally:
                posters = getattr(ctrl, "_progressive_clip_posters", None)
                if posters is not None and hasattr(posters, "clear"):
                    posters.clear()
                ctrl.grid_clips.close()
                ctrl.ui.close()

    def test_about_round_pixmap_cache_warmup_and_timing_log(self) -> None:
        from unittest.mock import patch

        from PySide6.QtGui import QColor
        from PySide6.QtWidgets import QDialog, QWidget

        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.lifecycle import (
            LifecycleMixin,
            _round_pixmap,
            _round_pixmap_cached,
            warmup_about_assets,
        )

        _round_pixmap_cached.cache_clear()
        p1 = _round_pixmap(
            get_resource_path("ffmpeg.png"),
            68,
            plate=QColor("#121317"),
            ring=QColor("#2f9a35"),
            ring_width=1.25,
            content_scale=0.72,
        )
        self.assertFalse(p1.isNull())
        info_after_first = _round_pixmap_cached.cache_info()
        p2 = _round_pixmap(
            get_resource_path("ffmpeg.png"),
            68,
            plate=QColor("#121317"),
            ring=QColor("#2f9a35"),
            ring_width=1.25,
            content_scale=0.72,
        )
        self.assertFalse(p2.isNull())
        self.assertEqual(p2.cacheKey(), p1.cacheKey())
        self.assertGreater(
            _round_pixmap_cached.cache_info().hits, info_after_first.hits
        )

        with self.assertLogs(level="INFO") as warmup_logs:
            warmup_about_assets()
        self.assertTrue(
            any("About warmup: done in " in msg for msg in warmup_logs.output),
            warmup_logs.output,
        )

        class _AboutHost(LifecycleMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.ui.resize(1600, 960)

            def load_user_settings(self) -> dict:
                return {"steempeg_pro": True}

            def show_report_dialog(self) -> None:
                pass

            def show_kofi_dialog(self) -> None:
                pass

        host = _AboutHost()
        try:
            with (
                patch.object(QDialog, "exec", return_value=0),
                self.assertLogs(level="INFO") as logs,
            ):
                host.show_about_dialog()
            self.assertTrue(
                any(
                    "About opening: build_ms=" in msg
                    and "(shell=" in msg
                    and "center=" in msg
                    for msg in logs.output
                ),
                logs.output,
            )
        finally:
            host.ui.close()

    def test_clips_from_library_cache_keeps_sibling_video_fg_and_bg(self) -> None:
        import tempfile

        from steempeg.library.clips_library_cache import (
            clips_from_library_cache,
            save_clips_library_cache,
        )
        from steempeg.library.scan import ScannedClip

        def _row(path: str, rec_type: str) -> ScannedClip:
            return ScannedClip(
                full_path=path,
                game_name="   Wuthering Waves",
                rec_type=rec_type,
                date_display="24 November 2026\n05:34 PM",
                duration_str="3s",
                app_id="3513350",
                icon_disk_path="",
                use_unknown_icon=False,
                health_level="healthy",
                health_issues=[],
            )

        with tempfile.TemporaryDirectory() as tmp:
            gamerec = os.path.join(tmp, "gamerecordings")
            clips_dir = os.path.join(gamerec, "clips")
            video_dir = os.path.join(gamerec, "video")
            other_dir = os.path.join(tmp, "other")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(cache_dir, exist_ok=True)

            clip_p = os.path.join(clips_dir, "clip_3513350_20261218_000010")
            fg_p = os.path.join(video_dir, "fg_3513350_20261124_143405")
            bg_p = os.path.join(video_dir, "bg_3513350_20261124_143500")
            off_p = os.path.join(other_dir, "clip_3513350_20261218_000099")
            for p in (clip_p, fg_p, bg_p, off_p):
                os.makedirs(p, exist_ok=True)

            save_clips_library_cache(
                cache_dir,
                library_roots=[clips_dir],
                clips=[
                    _row(clip_p, "🎬 Clip"),
                    _row(fg_p, "🎥 FG"),
                    _row(bg_p, "🔄 BG"),
                    _row(off_p, "🎬 Clip"),
                ],
            )

            restored = clips_from_library_cache(
                cache_dir,
                library_roots=[clips_dir],
                require_exists=True,
            )
            self.assertEqual(
                {os.path.normpath(row.full_path) for row in restored},
                {os.path.normpath(clip_p), os.path.normpath(fg_p), os.path.normpath(bg_p)},
            )

    def test_windows_nuitka_aumid_shortcut_uses_running_executable(self) -> None:
        import tempfile
        from unittest.mock import patch

        from steempeg.infra import os_notify, paths

        with tempfile.TemporaryDirectory() as tmp:
            app_dir = os.path.join(tmp, "PortableSteempeg")
            os.makedirs(app_dir, exist_ok=True)
            real_exe = os.path.join(app_dir, "Steempeg.exe")
            fake_py = os.path.join(app_dir, "python.exe")
            with open(real_exe, "wb") as fh:
                fh.write(b"MZ")

            with (
                patch.object(os_notify.sys, "platform", "win32"),
                patch.object(os_notify.sys, "executable", fake_py),
                patch.object(paths, "is_frozen_build", return_value=True),
                patch.object(paths, "running_executable", return_value=real_exe),
                patch.dict(os.environ, {"LOCALAPPDATA": os.path.join(tmp, "empty_localappdata")}),
            ):
                self.assertEqual(os_notify._toast_exe_candidate(), real_exe)
                self.assertEqual(
                    os_notify._shortcut_launch_target(),
                    (real_exe, "", app_dir),
                )

    def test_kofi_dialog_title_does_not_overlap_mark_badge(self) -> None:
        from PySide6.QtWidgets import QLabel, QWidget

        from steempeg.ui.kofi_dialog import prepare_kofi_dialog

        host = QWidget()
        host.resize(1600, 960)
        dialog = prepare_kofi_dialog(host)
        try:
            dialog.show()
            self._app.processEvents()
            badge = dialog.findChild(QWidget, "KofiMarkBadge")
            title = dialog.findChild(QLabel, "KofiTitle")
            self.assertIsNotNone(badge)
            self.assertIsNotNone(title)
            self.assertFalse(badge.geometry().intersects(title.geometry()))
            self.assertGreaterEqual(title.geometry().top(), badge.geometry().bottom())
        finally:
            dialog.close()
            host.close()

    def test_about_kofi_opens_direct_url_without_donate_dialog(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QDialog, QPushButton, QWidget

        from steempeg.ui.lifecycle import LifecycleMixin

        class _AboutHost(LifecycleMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.ui.resize(1600, 960)
                self.donate_dialog_called = False

            def load_user_settings(self) -> dict:
                return {"steempeg_pro": True}

            def show_report_dialog(self) -> None:
                pass

            def show_kofi_dialog(self) -> None:
                self.donate_dialog_called = True

        host = _AboutHost()
        captured_btn: list[QPushButton] = []

        def _fake_exec(dlg: QDialog) -> int:
            btn = dlg.findChild(QPushButton, "AboutKofiBtn")
            if btn is not None:
                captured_btn.append(btn)
                btn.click()
            return 0

        try:
            with (
                patch(
                    "steempeg.services.kofi_remote.resolve_kofi_url",
                    return_value="https://ko-fi.com/applejuicy23",
                ),
                patch("webbrowser.open") as mock_open,
                patch.object(QDialog, "exec", _fake_exec),
            ):
                host.show_about_dialog()
            self.assertEqual(len(captured_btn), 1)
            mock_open.assert_called_once_with("https://ko-fi.com/applejuicy23")
            self.assertFalse(host.donate_dialog_called)
        finally:
            host.ui.close()

    def test_about_dev_profile_opens_github_profile(self) -> None:
        from unittest.mock import patch

        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QDialog, QWidget

        from steempeg.ui.lifecycle import LifecycleMixin

        class _AboutHost(LifecycleMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.ui.resize(1600, 960)

            def load_user_settings(self) -> dict:
                return {"steempeg_pro": True}

            def show_report_dialog(self) -> None:
                pass

            def show_kofi_dialog(self) -> None:
                pass

        host = _AboutHost()
        found_profile: list[QWidget] = []

        def _fake_exec(dlg: QDialog) -> int:
            prof = dlg.findChild(QWidget, "AboutDevProfile")
            if prof is not None:
                found_profile.append(prof)
                pt = QPointF(prof.width() / 2.0, prof.height() / 2.0)
                ev = QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    pt,
                    pt,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                prof.mouseReleaseEvent(ev)
            return 0

        try:
            with (
                patch("webbrowser.open") as mock_open,
                patch.object(QDialog, "exec", _fake_exec),
            ):
                host.show_about_dialog()
            self.assertEqual(len(found_profile), 1)
            mock_open.assert_called_once_with("https://github.com/applejuicy23")
        finally:
            host.ui.close()

    def test_filter_pill_repaints_margin_on_popup_hide_and_leave(self) -> None:
        from unittest.mock import patch

        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QHBoxLayout, QWidget

        from steempeg.ui.widgets.filter_pill_button import FilterPillButton

        host = QWidget()
        layout = QHBoxLayout(host)
        pill = FilterPillButton(host)
        layout.addWidget(pill)
        popup = QWidget(host)
        host.show()
        self._app.processEvents()

        try:
            with patch(
                "steempeg.ui.widgets.filter_pill_button.repaint_widget_margin"
            ) as mock_fp_repaint, patch(
                "steempeg.ui.widgets.chrome_buttons.repaint_widget_margin"
            ) as mock_cb_repaint:
                pill.track_filter_popup(popup)
                popup.show()
                popup.hide()
                self.assertTrue(
                    any(call.args[0] is pill._btn for call in mock_fp_repaint.call_args_list)
                )
                mock_fp_repaint.reset_mock()
                pill.leaveEvent(QEvent(QEvent.Type.Leave))
                self.assertTrue(
                    any(call.args[0] is pill._btn for call in mock_fp_repaint.call_args_list)
                )
                pill._btn.leaveEvent(QEvent(QEvent.Type.Leave))
                self.assertTrue(
                    any(call.args[0] is pill._btn for call in mock_cb_repaint.call_args_list)
                )
                mock_cb_repaint.reset_mock()
                rel = QMouseEvent(
                    QEvent.Type.MouseButtonRelease,
                    QPointF(4, 4),
                    QPointF(4, 4),
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier,
                )
                pill._btn.mouseReleaseEvent(rel)
                self.assertTrue(
                    any(call.args[0] is pill._btn for call in mock_cb_repaint.call_args_list)
                )
        finally:
            host.close()

    def test_window_border_tokens_dialogs_and_express_player(self) -> None:
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.express_player import build_express_player_qss
        from steempeg.ui.widgets.dialog_chrome import SteempegDialog
        from steempeg.ui.window_chrome import _hex_to_colorref

        original = ut.get_ui_theme()
        try:
            for theme, expected in (
                (ut.UI_THEME_DEFAULT, "#383838"),
                (ut.UI_THEME_TRUE_DARK, "#262626"),
                (ut.UI_THEME_TRUE_DARK_OLED, "#2a2a2a"),
            ):
                ut.apply_palette(theme)
                self.assertEqual(ut.window_border_color(), expected)
                self.assertEqual(ut.chrome_colors_for_active()["border"], expected)
                self.assertIn(
                    f"border: 1px solid {expected};",
                    build_express_player_qss(fullscreen=False),
                )
                self.assertIn(
                    "border: none;",
                    build_express_player_qss(fullscreen=True),
                )

            ut.apply_palette(ut.UI_THEME_DEFAULT)
            dlg = SteempegDialog("Border Test")
            try:
                margins = dlg._card.layout().contentsMargins()
                self.assertEqual(
                    (margins.left(), margins.top(), margins.right(), margins.bottom()),
                    (1, 1, 1, 1),
                )
                self.assertEqual(dlg._card._border_color.name(), "#383838")

                ut.apply_palette(ut.UI_THEME_TRUE_DARK)
                dlg.apply_ui_theme_chrome()
                self.assertEqual(dlg._card._border_color.name(), "#262626")

                ut.apply_palette(ut.UI_THEME_TRUE_DARK_OLED)
                dlg.apply_ui_theme_chrome()
                self.assertEqual(dlg._card._border_color.name(), "#2a2a2a")
            finally:
                dlg.close()

            self.assertEqual(_hex_to_colorref("#262626"), 0x00262626)
            self.assertEqual(_hex_to_colorref("#123456"), 0x00563412)
        finally:
            ut.apply_palette(original)


if __name__ == "__main__":
    unittest.main()
