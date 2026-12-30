"""Tests for ClipCard tooltip removal and hover-to-play preview pipeline."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QEnterEvent, QImage, QMouseEvent
from PySide6.QtWidgets import QApplication

from steempeg.core.card_preview_decoder import (
    CardPreviewProcess,
    frame_rgb_cover,
    resolve_card_preview_source,
)
from steempeg.ui.library.card_hover_preview import CardHoverPreviewController
from steempeg.ui.library.card_sizes import CARD_SIZE_BIG, CARD_SIZE_MEDIUM, CARD_SIZE_SMALL
from steempeg.ui.library.grid_view import ClipCard
from steempeg.ui.settings_prefs import (
    DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC,
    KEY_CLIP_CARD_HOVER_PREVIEW,
    KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC,
    get_clip_card_hover_preview,
    get_clip_card_hover_preview_delay_ms,
    get_clip_card_hover_preview_delay_sec,
    load_clip_card_hover_preview,
    load_clip_card_hover_preview_delay_sec,
    normalize_clip_card_hover_preview,
    normalize_clip_card_hover_preview_delay_sec,
    set_clip_card_hover_preview,
    set_clip_card_hover_preview_delay_sec,
)


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv[:1])
    return app


def _make_rgb_frame(av, width: int, height: int, r: int, g: int, b: int):
    frame = av.VideoFrame(width, height, "rgb24")
    plane = frame.planes[0]
    row = bytes((r, g, b)) * width
    stride = int(plane.line_size)
    if stride == width * 3:
        buf = row * height
    else:
        buf = (row + b"\x00" * (stride - width * 3)) * height
    plane.update(buf)
    return frame


def _make_synthetic_mp4(path: str, *, width: int = 160, height: int = 90, frames: int = 12) -> None:
    import av

    with av.open(path, mode="w") as container:
        stream = container.add_stream("mpeg4", rate=12)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        for i in range(frames):
            frame = _make_rgb_frame(av, width, height, (i * 20) % 255, 80, 180)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


class TestClipCardTooltipSuppression(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_app()

    def test_no_native_tooltip_on_big_or_medium_cards(self) -> None:
        for size in (CARD_SIZE_BIG, CARD_SIZE_MEDIUM):
            card = ClipCard(
                "Hatsune Miku: Project DIVA Mega Mix+",
                "11 May 2026\n02:42 PM • 2m 56s",
                "CLIP",
                "",
                "",
                0,
                card_size=size,
                info_tip="Hatsune Miku: Project DIVA Mega Mix+\n11 May 2026\n02:42 PM • 2m 56s",
                tags=[("Hatsune Miku", "#b29ae7")],
                note="Great combo!",
            )
            self.assertEqual(card.toolTip(), "", f"Unexpected tooltip for size={size}")
            self.assertEqual(card.tags(), (("Hatsune Miku", "#b29ae7"),))
            self.assertEqual(card.note(), "Great combo!")
            # Re-updating tags/notes must keep native tooltip suppressed.
            card.set_tags([("Updated", "#22c55e")])
            card.set_note("Updated note")
            self.assertEqual(card.toolTip(), "", f"Tooltip reappeared for size={size}")
            card.deleteLater()

    def test_small_card_keeps_and_updates_info_tooltip(self) -> None:
        card = ClipCard(
            "Hatsune Miku: Project DIVA Mega Mix+",
            "11 May 2026\n02:42 PM • 2m 56s",
            "CLIP",
            "",
            "",
            0,
            card_size=CARD_SIZE_SMALL,
            info_tip="Hatsune Miku: Project DIVA Mega Mix+\n11 May 2026\n02:42 PM • 2m 56s",
            tags=[("Hatsune Miku", "#b29ae7")],
            note="Great combo!",
        )
        tip = card.toolTip()
        self.assertTrue(tip)
        self.assertIn("Hatsune Miku: Project DIVA Mega Mix+", tip)
        self.assertIn("11 May 2026", tip)
        self.assertIn("Tags: Hatsune Miku", tip)
        self.assertIn("Note: Great combo!", tip)

        card.set_tags([("Updated", "#22c55e")])
        card.set_note("Updated note")
        self.assertIn("Tags: Updated", card.toolTip())
        self.assertIn("Note: Updated note", card.toolTip())

        card.set_date_footer("12 May 2026\n03:00 PM • 1m 05s")
        self.assertIn("12 May 2026", card.toolTip())
        self.assertIn("Tags: Updated", card.toolTip())

        card.set_title("Renamed Game")
        self.assertIn("Renamed Game", card.toolTip())
        self.assertIn("12 May 2026", card.toolTip())
        self.assertIn("Note: Updated note", card.toolTip())
        card.deleteLater()


class TestHoverPreviewPrefs(unittest.TestCase):
    def tearDown(self) -> None:
        set_clip_card_hover_preview_delay_sec(DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC)

    def test_normalize_and_load_preference(self) -> None:
        self.assertEqual(DEFAULT_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC, 1)
        self.assertTrue(normalize_clip_card_hover_preview(None))
        self.assertTrue(normalize_clip_card_hover_preview("on"))
        self.assertTrue(normalize_clip_card_hover_preview(1))
        self.assertFalse(normalize_clip_card_hover_preview(False))
        self.assertFalse(normalize_clip_card_hover_preview("off"))
        self.assertFalse(normalize_clip_card_hover_preview("0"))

        self.assertEqual(normalize_clip_card_hover_preview_delay_sec(None), 1)
        self.assertEqual(normalize_clip_card_hover_preview_delay_sec("Off"), 0)
        self.assertEqual(normalize_clip_card_hover_preview_delay_sec(False), 0)
        self.assertEqual(normalize_clip_card_hover_preview_delay_sec(True), 1)
        self.assertEqual(normalize_clip_card_hover_preview_delay_sec("4s"), 4)
        self.assertEqual(normalize_clip_card_hover_preview_delay_sec(99), 10)
        self.assertEqual(normalize_clip_card_hover_preview_delay_sec(-3), 0)

        self.assertEqual(
            load_clip_card_hover_preview_delay_sec({KEY_CLIP_CARD_HOVER_PREVIEW_DELAY_SEC: 5}), 5
        )
        self.assertEqual(get_clip_card_hover_preview_delay_sec(), 5)
        self.assertEqual(get_clip_card_hover_preview_delay_ms(), 5000)
        self.assertTrue(get_clip_card_hover_preview())

        # Legacy boolean fallback.
        self.assertEqual(load_clip_card_hover_preview_delay_sec({KEY_CLIP_CARD_HOVER_PREVIEW: False}), 0)
        self.assertFalse(get_clip_card_hover_preview())
        self.assertEqual(load_clip_card_hover_preview_delay_sec({}), 1)
        self.assertTrue(load_clip_card_hover_preview({}))
        self.assertTrue(get_clip_card_hover_preview())

    def test_controller_reads_live_delay_and_off(self) -> None:
        set_clip_card_hover_preview_delay_sec(0)
        ctrl = CardHoverPreviewController()
        self.assertEqual(ctrl._effective_delay_ms(), 0)
        set_clip_card_hover_preview_delay_sec(3)
        self.assertEqual(ctrl._effective_delay_ms(), 3000)
        ctrl.shutdown()


class TestCardPreviewSourceResolution(unittest.TestCase):
    def test_resolve_flat_video_and_skip_non_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = os.path.join(tmp, "demo.mp4")
            mkv = os.path.join(tmp, "demo.mkv")
            mp3 = os.path.join(tmp, "song.mp3")
            png = os.path.join(tmp, "shot.png")
            for p in (mp4, mkv, mp3, png):
                with open(p, "wb") as fh:
                    fh.write(b"123")

            src_mp4 = resolve_card_preview_source(mp4)
            src_mkv = resolve_card_preview_source(mkv)
            self.assertIsNotNone(src_mp4)
            self.assertEqual(src_mp4.kind, "file")
            self.assertIsNotNone(src_mkv)
            self.assertEqual(src_mkv.kind, "file")
            self.assertIsNone(resolve_card_preview_source(mp3))
            self.assertIsNone(resolve_card_preview_source(png))
            self.assertIsNone(resolve_card_preview_source(os.path.join(tmp, "missing.mp4")))

    def test_resolve_dash_manifest_with_preroll(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "clip.pb"), "wb") as fh:
                fh.write(b"\x01")
            session_mpd = (
                '<?xml version="1.0"?>'
                '<MPD mediaPresentationDuration="PT10S">'
                '<Period start="PT101.25S">'
                '<AdaptationSet mimeType="video/mp4">'
                '<Representation id="0">'
                '<SegmentTemplate initialization="init-stream0.m4s" '
                'media="chunk-stream0-$Number%05d$.m4s" timescale="1000" '
                'duration="3000" startNumber="1" presentationTimeOffset="100000" />'
                '</Representation></AdaptationSet></Period></MPD>'
            )
            with open(os.path.join(tmp, "session.mpd"), "w", encoding="utf-8") as fh:
                fh.write(session_mpd)
            with open(os.path.join(tmp, "session_fixed.mpd"), "w", encoding="utf-8") as fh:
                fh.write(session_mpd)
            with open(os.path.join(tmp, "init-stream0.m4s"), "wb") as fh:
                fh.write(b"init")
            for num in (2, 1, 3):
                with open(os.path.join(tmp, f"chunk-stream0-{num:05d}.m4s"), "wb") as fh:
                    fh.write(b"chunk")

            src = resolve_card_preview_source(tmp)
            self.assertIsNotNone(src)
            self.assertEqual(src.kind, "dash")
            self.assertEqual(len(src.chunk_paths), 3)
            self.assertTrue(src.chunk_paths[0].endswith("chunk-stream0-00001.m4s"))
            self.assertAlmostEqual(src.preroll_sec, 1.25, places=2)

    def test_resolve_dash_raw_fallback_without_mpd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "video")
            os.makedirs(sub)
            with open(os.path.join(sub, "init-stream0.m4s"), "wb") as fh:
                fh.write(b"init")
            with open(os.path.join(sub, "chunk-stream0-00001.m4s"), "wb") as fh:
                fh.write(b"chunk1")

            src = resolve_card_preview_source(tmp)
            self.assertIsNotNone(src)
            self.assertEqual(src.kind, "dash")
            self.assertEqual(len(src.chunk_paths), 1)


class TestFrameCoverAndSubprocess(unittest.TestCase):
    def test_frame_rgb_cover_preserves_exact_byte_size(self) -> None:
        import av

        for src_w, src_h in ((320, 180), (420, 180), (180, 320)):
            frame = _make_rgb_frame(av, src_w, src_h, 120, 120, 120)
            out = frame_rgb_cover(frame, 254, 144)
            self.assertEqual(len(out), 254 * 144 * 3)

    def test_card_preview_process_streams_real_frames_and_shuts_down(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = os.path.join(tmp, "tiny.mp4")
            _make_synthetic_mp4(mp4, width=160, height=90, frames=10)

            got_frame = threading.Event()
            received: list[tuple[int, int, int, int]] = []

            def _on_frame(gen: int, w: int, h: int, payload: bytes) -> None:
                if w > 0 and h > 0 and payload:
                    received.append((gen, w, h, len(payload)))
                    got_frame.set()

            proc = CardPreviewProcess(_on_frame)
            try:
                started = proc.start_stream(7, mp4, 160, 90, 18.0)
                self.assertTrue(started)
                self.assertTrue(got_frame.wait(timeout=8.0), "Worker did not emit a frame")
                gen, w, h, nbytes = received[0]
                self.assertEqual(gen, 7)
                self.assertEqual((w, h), (160, 90))
                self.assertEqual(nbytes, 160 * 90 * 3)
                proc.stop_stream(7)
            finally:
                proc.shutdown()


class TestCardHoverPreviewController(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_app()

    def tearDown(self) -> None:
        set_clip_card_hover_preview(True)

    def test_dwell_and_restore_static_thumbnail(self) -> None:
        app = _ensure_app()
        started_calls: list[tuple[int, str, int, int, float]] = []
        stopped_calls: list[int] = []

        ctrl = CardHoverPreviewController(delay_ms=25, fps=18.0)
        ctrl._process = SimpleNamespace(
            start_stream=lambda g, p, w, h, f: started_calls.append((g, p, w, h, f)) or True,
            stop_stream=lambda g=0: stopped_calls.append(g),
            shutdown=lambda: None,
        )

        poster = QImage(160, 90, QImage.Format.Format_RGB32)
        poster.fill(QColor("#224466"))
        card = ClipCard(
            "Test Game",
            "Today",
            "CLIP",
            "",
            "",
            0,
            card_size=CARD_SIZE_BIG,
            thumb_image=poster,
            on_hover_preview_enter=lambda c: ctrl.on_card_enter(c, "demo.mp4"),
            on_hover_preview_leave=lambda c: ctrl.on_card_leave(c),
        )
        card.show()
        app.processEvents()

        # Simulate hover enter (bypassing window activation check on offscreen platform).
        enter_ev = QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10))
        ctrl._timer.setInterval(25)
        card._hovered = True
        with mock.patch(
            "steempeg.ui.library.card_hover_preview._window_is_active", return_value=True
        ):
            card.enterEvent(enter_ev)
            deadline = time.monotonic() + 1.0
            while not started_calls and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)

            self.assertEqual(len(started_calls), 1)
            gen, path, w, h, fps = started_calls[0]
            self.assertEqual(path, "demo.mp4")
            self.assertEqual((w, h), (254, 144))
            self.assertEqual(fps, 18.0)

            frame_img = QImage(w, h, QImage.Format.Format_RGB888)
            frame_img.fill(QColor("#ff55aa"))
            ctrl._deliver_frame(gen, frame_img)
            self.assertTrue(card._hover_preview_active)
            self.assertIsNotNone(card.thumb_label._live_frame)

            # Clicking stops preview immediately and clears live frame.
            press_ev = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(10, 10),
                QPointF(10, 10),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            card.mousePressEvent(press_ev)
            self.assertFalse(card._hover_preview_active)
            self.assertIsNone(card.thumb_label._live_frame)
            self.assertIn(gen, stopped_calls)

        card.close()
        card.deleteLater()
        ctrl.shutdown()

    def test_click_and_loading_done_rearm_preview_while_hovered(self) -> None:
        app = _ensure_app()
        started_calls: list[tuple[int, str, int, int, float]] = []
        stopped_calls: list[int] = []

        ctrl = CardHoverPreviewController(delay_ms=25, fps=18.0)
        ctrl._process = SimpleNamespace(
            start_stream=lambda g, p, w, h, f: started_calls.append((g, p, w, h, f)) or True,
            stop_stream=lambda g=0: stopped_calls.append(g),
            shutdown=lambda: None,
        )
        card = ClipCard(
            "Test Game",
            "Today",
            "CLIP",
            "",
            "",
            0,
            card_size=CARD_SIZE_BIG,
            on_hover_preview_enter=lambda c: ctrl.on_card_enter(c, "demo.mp4"),
            on_hover_preview_leave=lambda c: ctrl.on_card_leave(c),
        )
        card.show()
        card._hovered = True
        app.processEvents()

        with mock.patch(
            "steempeg.ui.library.card_hover_preview._window_is_active", return_value=True
        ):
            press_ev = QMouseEvent(
                QEvent.Type.MouseButtonPress,
                QPointF(10, 10),
                QPointF(10, 10),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier,
            )
            release_ev = QMouseEvent(
                QEvent.Type.MouseButtonRelease,
                QPointF(10, 10),
                QPointF(10, 10),
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            card.mousePressEvent(press_ev)
            card.mouseReleaseEvent(release_ev)
            deadline = time.monotonic() + 1.0
            while not started_calls and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(started_calls), 1)

            # Loading cancels preview, finishing load while still hovered re-arms it.
            card.set_loading(True)
            self.assertEqual(len(stopped_calls), 1)
            card.set_loading(False)
            deadline = time.monotonic() + 1.0
            while len(started_calls) < 2 and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            self.assertEqual(len(started_calls), 2)

        card.close()
        card.deleteLater()
        ctrl.shutdown()

    def test_disabled_preference_never_starts_worker(self) -> None:
        set_clip_card_hover_preview(False)
        started_calls: list = []
        ctrl = CardHoverPreviewController(delay_ms=10)
        ctrl._process = SimpleNamespace(
            start_stream=lambda *args: started_calls.append(args) or True,
            stop_stream=lambda *_args: None,
            shutdown=lambda: None,
        )
        card = ClipCard("Test", "Today", "CLIP", "", "", 0)
        card._hovered = True
        with mock.patch(
            "steempeg.ui.library.card_hover_preview._window_is_active", return_value=True
        ):
            ctrl.on_card_enter(card, "demo.mp4")
            _ensure_app().processEvents()
            time.sleep(0.03)
            _ensure_app().processEvents()
        self.assertEqual(started_calls, [])
        card.deleteLater()
        ctrl.shutdown()

    def test_prewarm_cancels_on_quick_leave_and_fires_on_linger(self) -> None:
        app = _ensure_app()
        warmed = []
        started = []
        ctrl = CardHoverPreviewController(delay_ms=2000, fps=18.0)
        ctrl._process = SimpleNamespace(
            warm_up=lambda: warmed.append(True),
            start_stream=lambda *args: started.append(args) or True,
            stop_stream=lambda *_args: None,
            shutdown=lambda: None,
        )
        card = ClipCard("Test", "Today", "CLIP", "", "", 0)
        card.show()
        card._hovered = True
        with mock.patch(
            "steempeg.ui.library.card_hover_preview._window_is_active", return_value=True
        ):
            # Quick leave cancels pre-warm before 500ms.
            ctrl.on_card_enter(card, "demo.mp4")
            self.assertTrue(ctrl._prewarm_timer.isActive())
            ctrl.on_card_leave(card)
            self.assertFalse(ctrl._prewarm_timer.isActive())
            self.assertEqual(warmed, [])

            # Lingering past pre-warm timer calls warm_up() before dwell timeout.
            ctrl._prewarm_timer.setInterval(20)
            ctrl.on_card_enter(card, "demo.mp4")
            ctrl._prewarm_timer.start(20)
            deadline = time.monotonic() + 0.5
            while not warmed and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            self.assertTrue(warmed)
            self.assertEqual(started, [])

        card.close()
        card.deleteLater()
        ctrl.shutdown()


class TestTimelineScrubTimer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_app()

    def test_update_playhead_emits_immediately_before_throttled_seek(self) -> None:
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget

        tl = CustomTimelineWidget()
        tl.resize(400, 80)
        tl.set_duration(180_000)
        canvas = tl.canvas

        moved: list[int] = []
        seeks: list[int] = []
        tl.playhead_time_changed.connect(moved.append)
        tl.seek_requested.connect(seeks.append)

        # Simulate mid-drag throttled update where seek is delayed 40ms.
        canvas.drag_state = "playhead"
        canvas._last_drag_seek_at = time.perf_counter()
        canvas.update_playhead(200.0, immediate_seek=False)

        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0], int(canvas.visual_ms))
        self.assertEqual(seeks, [])
        self.assertTrue(canvas.is_user_holding_playhead())

        canvas._drag_seek_timer.stop()
        canvas.drag_state = "none"
        self.assertFalse(canvas.is_user_holding_playhead())
        tl.deleteLater()

    def test_force_jump_sets_hold_and_emits_time(self) -> None:
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget

        tl = CustomTimelineWidget()
        tl.set_duration(180_000)
        moved: list[int] = []
        tl.playhead_time_changed.connect(moved.append)

        tl.canvas.force_jump(96_000, seek=True)
        self.assertEqual(moved, [96_000])
        self.assertTrue(tl.canvas.is_user_holding_playhead())
        tl.deleteLater()

    def test_player_update_ui_preserves_scrub_time_during_drag_and_seeking(self) -> None:
        from PySide6.QtWidgets import QLabel

        from steempeg.ui.player.controller import PlayerMixin
        from steempeg.ui.player.controls.timeline import CustomTimelineWidget

        class _FakeHost(PlayerMixin):
            def __init__(self) -> None:
                self.ui = SimpleNamespace(label_time=QLabel("00:00 / 00:00"))
                self.custom_timeline = CustomTimelineWidget()
                self.custom_timeline.set_duration(175_000)
                self.player = SimpleNamespace(
                    seeking=True,
                    eof_reached=False,
                    pause=True,
                    time_pos=93.0,  # stale 01:33
                    dwidth=1280,
                )
                self._force_pause = False
                self._playback_loading_active = False
                self._remux_quality_hold_active = False
                self._last_video_width = 1280
                self._ignore_vlc_until = 0.0
                self.custom_timeline.playhead_time_changed.connect(
                    self.on_timeline_playhead_moved
                )

            def _playback_duration_sec(self) -> float:
                return 175.0

            def _apply_video_border(self, _want: bool) -> None:
                pass

            def _update_playback_loading_state(self) -> None:
                pass

            def _sync_play_button_icon(self, *, paused: bool) -> None:
                pass

            def _get_trim_preview_controller(self):
                return SimpleNamespace(in_manual_gap_mode=False, reset=lambda: None)

            def _mpv_has_media(self) -> bool:
                return True

        host = _FakeHost()
        canvas = host.custom_timeline.canvas
        canvas.drag_state = "playhead"
        canvas.visual_ms = 96_000.0
        canvas.playhead_time_changed.emit(96_000)
        self.assertEqual(host.ui.label_time.text(), "01:36 / 02:55")

        # While mpv is seeking with stale time_pos=93s, timer must stay at 01:36.
        host.update_ui_from_vlc()
        self.assertEqual(host.ui.label_time.text(), "01:36 / 02:55")

        # Even when mpv reports seeking=False with stale time_pos=93s during drag.
        host.player.seeking = False
        host.update_ui_from_vlc()
        self.assertEqual(host.ui.label_time.text(), "01:36 / 02:55")

        # Once drag finishes and hold clears, mpv's time_pos owns the readout again.
        canvas.drag_state = "none"
        canvas.user_seek_lock_time = 0.0
        canvas._clear_seek_hold()
        host.update_ui_from_vlc()
        self.assertEqual(host.ui.label_time.text(), "01:33 / 02:55")
        host.custom_timeline.deleteLater()


if __name__ == "__main__":
    unittest.main()
