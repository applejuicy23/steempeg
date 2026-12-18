"""Offscreen tests for DASH EOF seek recovery and WhatsNewDialog Linux scrollbar."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch


class DashSeekAndWhatsNewTests(unittest.TestCase):
    """Verify DASH demuxer EOF detection, seek deduplication, and WhatsNew scrollbars."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_mpv_dash_demuxer_at_eof_detects_latched_demuxer(self) -> None:
        from steempeg.core.dash.mpd_playback import mpv_dash_demuxer_at_eof

        self.assertFalse(mpv_dash_demuxer_at_eof(None))
        self.assertTrue(
            mpv_dash_demuxer_at_eof(
                SimpleNamespace(
                    path="/clips/c1/video/fg/session_fixed.mpd",
                    eof_reached=False,
                    demuxer_cache_state={"eof": True},
                )
            )
        )
        self.assertTrue(
            mpv_dash_demuxer_at_eof(
                SimpleNamespace(
                    path="/clips/c1/video/fg/session_fixed.mpd",
                    eof_reached=True,
                    demuxer_cache_state={"eof": False},
                )
            )
        )
        self.assertFalse(
            mpv_dash_demuxer_at_eof(
                SimpleNamespace(
                    path="/clips/c1/video/fg/session_fixed.mpd",
                    eof_reached=False,
                    demuxer_cache_state={"eof": False},
                )
            )
        )
        self.assertFalse(
            mpv_dash_demuxer_at_eof(
                SimpleNamespace(
                    path="/exports/clip.mp4",
                    eof_reached=True,
                    demuxer_cache_state={"eof": True},
                )
            )
        )

    def test_safe_mpv_seek_reopens_mpd_when_demuxer_cache_hit_eof(self) -> None:
        from steempeg.ui.player.controller import PlayerMixin

        load_calls: list[tuple[str, float]] = []
        seek_calls: list[float] = []

        class _FakePlayer:
            path = "/tmp/clip/video/session_fixed.mpd"
            eof_reached = False
            demuxer_cache_state = {"eof": True}

            def loadfile(self, path, *, start=0.0):
                load_calls.append((path, start))

            def seek(self, pos, **_kwargs):
                seek_calls.append(pos)

        class _FakeCanvas:
            user_seek_lock_time = 0.0

        canvas = _FakeCanvas()
        dummy = SimpleNamespace(
            player=_FakePlayer(),
            _is_switching=False,
            _awaiting_first_frame=False,
            _restart_from_eof=True,  # must still reopen even if already restarted once
            _restart_from_eof_target_ms=0.0,
            _ignore_vlc_until=0.0,
            custom_timeline=SimpleNamespace(canvas=canvas),
            _mpv_has_media=lambda: True,
            _kick_linux_embed_surface=lambda: None,
        )

        ok = PlayerMixin._safe_mpv_seek(dummy, 9.5)
        self.assertTrue(ok)
        self.assertEqual(load_calls, [("/tmp/clip/video/session_fixed.mpd", 9.5)])
        self.assertEqual(seek_calls, [])
        self.assertTrue(dummy._restart_from_eof)
        self.assertEqual(dummy._restart_from_eof_target_ms, 9500.0)
        self.assertGreater(canvas.user_seek_lock_time, 0.0)

        # Healthy MPD (not at EOF) uses normal seek
        dummy.player.demuxer_cache_state = {"eof": False}
        load_calls.clear()
        ok2 = PlayerMixin._safe_mpv_seek(dummy, 5.0)
        self.assertTrue(ok2)
        self.assertEqual(load_calls, [])
        self.assertEqual(seek_calls, [5.0])

    def test_timeline_single_click_emits_seek_once_drag_emits_on_release(self) -> None:
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent

        from steempeg.ui.player.controls.timeline import TimelineCanvas

        canvas = TimelineCanvas()
        canvas.resize(400, 60)
        canvas.set_duration(10000)
        emitted: list[int] = []
        canvas.seek_requested.connect(emitted.append)

        try:
            pt = QPointF(300.0, 30.0)
            press = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                pt,
                pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            release_same = QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                pt,
                pt,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            canvas.mousePressEvent(press)
            canvas.mouseReleaseEvent(release_same)
            self.assertEqual(len(emitted), 1)

            # Now drag to a new position before releasing -> emits final release target
            emitted.clear()
            pt_drag = QPointF(200.0, 30.0)
            canvas.mousePressEvent(press)
            release_moved = QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                pt_drag,
                pt_drag,
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            canvas.mouseReleaseEvent(release_moved)
            self.assertEqual(len(emitted), 2)
            self.assertNotEqual(emitted[0], emitted[1])
        finally:
            canvas.close()
            canvas.deleteLater()

    def test_whats_new_uses_custom_vertical_scrollbar_only_on_linux(self) -> None:
        from steempeg.ui.release_communication import WhatsNewDialog
        from steempeg.ui.widgets.vertical_scrollbar import SteempegVerticalScrollBar

        with patch.object(sys, "platform", "linux"):
            for prev in (None, "62"):
                dlg = WhatsNewDialog("62.1", prev, "https://example.com")
                try:
                    bar = dlg._notes.verticalScrollBar()
                    self.assertIsInstance(bar, SteempegVerticalScrollBar)
                    self.assertIn("QScrollBar:vertical", dlg._notes.styleSheet())
                finally:
                    dlg.close()
                    dlg.deleteLater()

        with patch.object(sys, "platform", "win32"):
            dlg = WhatsNewDialog("62.1", "62", "https://example.com")
            try:
                bar = dlg._notes.verticalScrollBar()
                self.assertNotIsInstance(bar, SteempegVerticalScrollBar)
            finally:
                dlg.close()
                dlg.deleteLater()

    def test_linux_native_scale_allows_qt_6_12_1_and_handles_ctrl_plus_minus(self) -> None:
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication

        from steempeg.ui.app_events import remove_app_filter
        from steempeg.ui.windows_native_scale import _TESTED_QT_VERSIONS, WindowsNativeScale

        self.assertIn("6.12.1", _TESTED_QT_VERSIONS["linux"])
        self.assertEqual(_TESTED_QT_VERSIONS["win32"], {"6.11.2"})

        app = QApplication.instance()
        steps_recorded: list[int] = []
        ctrl = WindowsNativeScale(app, 100, (90, 100, 110, 125), lambda _f: None, 1.0)
        ctrl.step = lambda delta: steps_recorded.append(delta)  # type: ignore[method-assign]
        try:
            for key, ev_type in (
                (Qt.Key.Key_Equal, QEvent.Type.ShortcutOverride),
                (Qt.Key.Key_Equal, QEvent.Type.KeyPress),
                (Qt.Key.Key_Plus, QEvent.Type.KeyPress),
                (Qt.Key.Key_Minus, QEvent.Type.ShortcutOverride),
                (Qt.Key.Key_Minus, QEvent.Type.KeyPress),
            ):
                ev = QKeyEvent(ev_type, key, Qt.KeyboardModifier.ControlModifier)
                self.assertTrue(ctrl.eventFilter(app, ev))
            self.assertEqual(steps_recorded, [1, 1, -1])
        finally:
            remove_app_filter(app, ctrl)


if __name__ == "__main__":
    unittest.main()
