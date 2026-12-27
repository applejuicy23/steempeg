"""Focused unit tests for startup performance caches and fast paths."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class StartupPerfTests(unittest.TestCase):
    """Verify persistent startup caches, icon cropping, scandir, and splash fast close."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_capabilities_disk_cache_hit_and_fingerprint_invalidation(self) -> None:
        from types import SimpleNamespace
        from steempeg.core import capabilities as cap

        with tempfile.TemporaryDirectory() as tmp:
            fp_state = {"val": ["ffmpeg.exe", 100, 1]}
            sub_calls: list[list[str]] = []

            def fake_run(cmd, **_kwargs):
                sub_calls.append(list(cmd))
                rc = 0 if ("nvenc" in str(cmd)) else 1
                return SimpleNamespace(returncode=rc)

            cap.clear_capabilities_cache()
            try:
                with (
                    patch("steempeg.infra.paths.get_save_directory", return_value=tmp),
                    patch.object(cap, "_ffmpeg_binary_fingerprint", lambda: list(fp_state["val"])),
                    patch.object(cap, "_windows_display_drivers", return_value=[["GPU", "1.0"]]),
                    patch.object(cap.subprocess, "run", side_effect=fake_run),
                ):
                    first = cap.detect_supported_encoders()
                    self.assertTrue(any(c == "h264_nvenc" for _, c in first))
                    self.assertGreater(len(sub_calls), 0)
                    cache_file = Path(tmp) / "cache" / "capabilities_cache.json"
                    self.assertTrue(cache_file.is_file())

                    # Warm process / fresh memory cache must read JSON without spawning ffmpeg.
                    sub_calls.clear()
                    cap.clear_capabilities_cache()
                    second = cap.detect_supported_encoders()
                    self.assertEqual(second, first)
                    self.assertEqual(sub_calls, [])

                    # Changing the ffmpeg binary fingerprint must invalidate disk cache.
                    fp_state["val"] = ["ffmpeg.exe", 200, 2]
                    cap.clear_capabilities_cache()
                    third = cap.detect_supported_encoders()
                    self.assertEqual(third, first)
                    self.assertGreater(len(sub_calls), 0)
            finally:
                cap.clear_capabilities_cache()

    def test_pro_artwork_persists_cache_and_invalidates_on_asset_change(self) -> None:
        from PIL import Image
        from steempeg.ui import pro_artwork as pa

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "logo.png"
            Image.new("RGBA", (8, 8), (180, 120, 230, 255)).save(src)
            save_root = Path(tmp) / "save"

            with patch("steempeg.infra.paths.get_save_directory", return_value=str(save_root)):
                first = pa.tinted_asset_path(str(src), "#ff66aa")
                self.assertTrue(Path(first).is_file())
                self.assertEqual(Path(first).parent, save_root / "cache" / "pro_artwork")

                with patch.object(
                    pa, "save_tinted_artwork", side_effect=AssertionError("re-tinted")
                ):
                    second = pa.tinted_asset_path(str(src), "#ff66aa")
                    self.assertEqual(second, first)

                # Changing the source file must trigger a fresh cache key.
                Image.new("RGBA", (12, 12), (180, 120, 230, 255)).save(src)
                os.utime(src, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
                third = pa.tinted_asset_path(str(src), "#ff66aa")
                self.assertNotEqual(third, first)
                self.assertTrue(Path(third).is_file())

    def test_theater_mode_icon_uses_cropped_cache(self) -> None:
        from steempeg.ui import icon_assets as ia

        ia._THEATER_CROPPED_CACHE.clear()
        ia._THEATER_ICON_CACHE.clear()
        icon_open = ia.theater_mode_icon(22, closed=False)
        icon_closed = ia.theater_mode_icon(22, closed=True)
        self.assertFalse(icon_open.isNull())
        self.assertFalse(icon_closed.isNull())
        self.assertIn(False, ia._THEATER_CROPPED_CACHE)
        self.assertIn(True, ia._THEATER_CROPPED_CACHE)

    def test_nested_steam_session_folders_scandir(self) -> None:
        from steempeg.core.clip_identity import nested_steam_session_folders

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "video" / "fg_730_20261216_010203").mkdir(parents=True)
            (root / "clips" / "clip_730_20261216_040506").mkdir(parents=True)
            (root / "video" / "unrelated_dir").mkdir(parents=True)
            (root / "video" / "fg_730_20261216_070809").write_text("not a dir", encoding="utf-8")

            found = nested_steam_session_folders(str(root))
            keys = [k for k, _p in found]
            paths = [Path(p) for _k, p in found]
            self.assertEqual(len(found), 2)
            self.assertEqual(keys[0], "730_20261216_010203")
            self.assertEqual(keys[1], "730_20261216_040506")
            self.assertEqual(paths[0], root / "video" / "fg_730_20261216_010203")
            self.assertEqual(paths[1], root / "clips" / "clip_730_20261216_040506")

    def test_launch_splash_hold_zero_finishes_without_sleep(self) -> None:
        from steempeg.ui import launch_splash as ls

        prepared: list[bool] = []
        ls.show_launch_splash(force=True, pro=False, hide_kofi=True)
        try:
            self.assertIsNotNone(ls._splash)
            with patch.object(ls.time, "sleep", side_effect=AssertionError("slept")):
                ls.hold_launch_splash_opening(
                    hold_s=0.0, force=True, prepare=lambda: prepared.append(True)
                )
            self.assertEqual(prepared, [True])
            self.assertIsNone(ls._splash)
        finally:
            ls.finish_launch_splash(force=True)

    def test_is_clip_library_root_and_container_fast_paths(self) -> None:
        from steempeg.library.scan import is_clip_library_root, is_steam_clip_container_folder

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip_pkg = root / "fg_730_20261216_010203"
            clip_pkg.mkdir()
            # Clip package names short-circuit to False without scanning subfolders.
            self.assertFalse(is_clip_library_root(str(clip_pkg)))
            self.assertFalse(is_steam_clip_container_folder(str(clip_pkg)))

            clips_dir = root / "clips"
            clips_dir.mkdir()
            self.assertTrue(is_clip_library_root(str(clips_dir)))

            clip_only = root / "my_library_root"
            (clip_only / "clip_730_20261216_010203").mkdir(parents=True)
            self.assertTrue(is_clip_library_root(str(clip_only)))

            mixed = root / "mixed_root"
            (mixed / "clip_730_20261216_010203").mkdir(parents=True)
            (mixed / "other_folder").mkdir(parents=True)
            self.assertFalse(is_clip_library_root(str(mixed)))

    def test_steam_media_signature_scandir(self) -> None:
        from steempeg.core.clip_identity import folder_has_video_chunks, steam_media_signature

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "video" / "fg_730_20261216_010203"
            sub.mkdir(parents=True)
            (sub / "init-stream0.m4s").write_bytes(b"1234")
            (sub / "chunk-stream0-00001.m4s").write_bytes(b"abcdef")
            (sub / "chunk-stream0-00002.salvage.m4s").write_bytes(b"ignored")
            (sub / "notes.txt").write_bytes(b"ignored")

            sig = steam_media_signature(str(root))
            self.assertEqual(
                sig,
                {
                    "init-stream0.m4s": 4,
                    "chunk-stream0-00001.m4s": 6,
                },
            )
            self.assertTrue(folder_has_video_chunks(str(root)))

    def test_clip_discover_trace_opt_in(self) -> None:
        from steempeg.library.clip_discover_trace import tracing_enabled

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STEEMPEG_TRACE_CLIPS", None)
            self.assertFalse(tracing_enabled())
        with patch.dict(os.environ, {"STEEMPEG_TRACE_CLIPS": "1"}):
            self.assertTrue(tracing_enabled())

    def test_extract_clip_poster_frame_negative_cache(self) -> None:
        from types import SimpleNamespace
        from steempeg.core import clip_thumbnails as ct

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip_dir = root / "clip_3513350_20261216_010203"
            (clip_dir / "video" / "fg_1").mkdir(parents=True)
            mpd = clip_dir / "video" / "fg_1" / "session_fixed.mpd"
            mpd.write_text("<MPD/>", encoding="utf-8")
            cache_dir = root / "cache"
            calls: list[list[str]] = []

            def fake_run(cmd, **_kwargs):
                calls.append(list(cmd))
                raise OSError("ffmpeg failed")

            with patch.object(ct.subprocess, "run", side_effect=fake_run):
                first = ct.extract_clip_poster_frame(str(clip_dir), str(cache_dir))
                self.assertEqual(first, "")
                self.assertEqual(len(calls), 2)
                marker = Path(ct.clip_poster_cache_path(str(cache_dir), str(clip_dir)) + ".failed")
                self.assertTrue(marker.is_file())

                # Second call hits negative marker and spawns zero ffmpeg processes.
                calls.clear()
                second = ct.extract_clip_poster_frame(str(clip_dir), str(cache_dir))
                self.assertEqual(second, "")
                self.assertEqual(calls, [])

                # Updating folder mtime invalidates cache key and retries extraction.
                os.utime(clip_dir, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
                third = ct.extract_clip_poster_frame(str(clip_dir), str(cache_dir))
                self.assertEqual(third, "")
                self.assertEqual(len(calls), 2)

    def test_clip_card_and_thumbnail_reveal_without_opacity_effect(self) -> None:
        from PySide6.QtGui import QImage
        from steempeg.ui.library.grid_view import ClipCard

        card = ClipCard(
            "Test Game",
            "Today | 0:05",
            "CLIP",
            "",
            "",
            0,
        )
        self.assertFalse(card.has_thumbnail())
        card.reveal_card(delay_ms=50)
        self.assertIsNone(card.graphicsEffect())
        self.assertIsNotNone(card._reveal_veil)
        self.assertTrue(card.is_revealing())
        self.assertTrue(card._reveal_veil.is_revealing())
        card._begin_press()
        self.assertFalse(card.is_revealing())
        card._finish_press()

        card.show()
        self._app.processEvents()
        card._card_revealed = False
        card.reveal_card(delay_ms=50)
        self.assertTrue(card.is_revealing())
        card.hide()
        self.assertFalse(card.is_revealing())

        img = QImage(32, 18, QImage.Format.Format_RGBA8888)
        img.fill(0xFF4488CC)
        card.set_thumbnail_image(img, animate=True, delay_ms=60)
        self.assertTrue(card.has_thumbnail())
        self.assertTrue(card.thumb_label.is_revealing())
        self.assertEqual(card.thumb_label._reveal.currentValue(), 0.0)
        card.finish_thumbnail_reveal()
        self.assertFalse(card.thumb_label.is_revealing())

    def test_scroll_preserves_visible_reveals_and_finishes_offscreen(self) -> None:
        from types import SimpleNamespace
        from weakref import WeakSet
        from PySide6.QtCore import QRect
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        from steempeg.ui.library.controller import LibraryMixin
        from steempeg.ui.library.grid_view import ClipCard

        class FakeWheel:
            @staticmethod
            def isActive() -> bool:
                return False

        class FakeHost:
            _on_clips_scroll = LibraryMixin._on_clips_scroll
            _prune_offscreen_clip_reveals = LibraryMixin._prune_offscreen_clip_reveals
            _schedule_clip_card_edge_sync = lambda self: None
            _schedule_clips_viewport_refresh = lambda self, *a, **kw: None
            _schedule_clips_idle_fill = lambda self: None

            def __init__(self, grid: QListWidget) -> None:
                self.grid_clips = grid
                self._clips_scroll_offset = 0
                self._clips_progressive_active = True
                self._clips_scan_active = False
                self._clips_scroll_active = False
                self._clips_viewport_resize_filter = SimpleNamespace(wheel_input=FakeWheel())
                self._clips_revealing_thumbnails = WeakSet()
                self._clips_traversed_ranges = []
                self._card_fade_burst = (0.0, 2)
                self._clips_viewport_timer = None
                self._posters = SimpleNamespace(postpone_visited=lambda: None)

            def _clips_posters(self):
                return self._posters

        grid = QListWidget()
        grid.resize(600, 400)
        grid.show()
        self._app.processEvents()
        item_vis = QListWidgetItem()
        item_off = QListWidgetItem()
        grid.addItem(item_vis)
        grid.addItem(item_off)
        card_vis = ClipCard("Visible", "Today", "CLIP", "", "", 0)
        card_off = ClipCard("Offscreen", "Today", "CLIP", "", "", 1)
        grid.setItemWidget(item_vis, card_vis)
        grid.setItemWidget(item_off, card_off)

        img = QImage(32, 18, QImage.Format.Format_RGBA8888)
        img.fill(0xFF2266AA)
        card_vis.set_thumbnail_image(img, animate=True, delay_ms=50)
        card_off.set_thumbnail_image(img, animate=True, delay_ms=50)
        card_vis.setGeometry(QRect(10, 10, 200, 150))
        card_vis.show()
        card_off.setGeometry(QRect(10, 1200, 200, 150))
        card_off.show()

        host = FakeHost(grid)
        host._clips_revealing_thumbnails.add(card_vis)
        host._clips_revealing_thumbnails.add(card_off)

        host._on_clips_scroll()
        self.assertTrue(card_vis.is_revealing())
        self.assertIn(card_vis, host._clips_revealing_thumbnails)
        self.assertFalse(card_off.is_revealing())
        self.assertNotIn(card_off, host._clips_revealing_thumbnails)
        card_vis.finish_reveals()
        grid.close()

    def test_paint_clip_poster_zero_delay_while_scrolling(self) -> None:
        from weakref import WeakSet
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        from steempeg.ui.library.controller import LibraryMixin
        from steempeg.ui.library.grid_view import ClipCard

        class FakeHost:
            _paint_clip_poster = LibraryMixin._paint_clip_poster
            _clip_card_cascade_delay_ms = LibraryMixin._clip_card_cascade_delay_ms

            def __init__(self, grid: QListWidget) -> None:
                self.grid_clips = grid
                self._clips_progressive_active = True
                self._clips_scan_active = False
                self._clips_scroll_active = True
                self._clips_revealing_thumbnails = WeakSet()
                self._card_fade_burst = (0.0, 0)

            @staticmethod
            def _table_row_for_grid_item(_item) -> int:
                return -1

        grid = QListWidget()
        grid.resize(600, 400)
        grid.show()
        item = QListWidgetItem()
        grid.addItem(item)
        card = ClipCard("Test", "Today", "CLIP", "", "", 0)
        item.setSizeHint(card.size())
        grid.setItemWidget(item, card)
        self._app.processEvents()

        recorded_delays: list[int] = []
        orig_reveal = card.reveal_thumbnail

        def spy_reveal(delay_ms: int = 0) -> None:
            recorded_delays.append(delay_ms)
            orig_reveal(delay_ms)

        card.reveal_thumbnail = spy_reveal  # type: ignore[method-assign]
        img = QImage(32, 18, QImage.Format.Format_RGBA8888)
        img.fill(0xFF3377BB)

        host = FakeHost(grid)
        host._paint_clip_poster(item, img)
        self.assertEqual(recorded_delays, [0])
        card.finish_reveals()
        grid.close()

    def test_attach_progressive_card_skips_no_preview_dim_veil(self) -> None:
        from types import SimpleNamespace
        from weakref import WeakSet
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem
        from steempeg.ui.library.controller import LibraryMixin

        class FakeHost:
            _attach_clip_card_to_grid_item = LibraryMixin._attach_clip_card_to_grid_item
            _fade_in_new_card = LibraryMixin._fade_in_new_card
            _clip_key = staticmethod(LibraryMixin._clip_key)
            _table_row_for_grid_item = staticmethod(lambda _item: 0)
            _clip_card_footer_text = staticmethod(lambda _t, d, dur: f"{d} | {dur}")
            _snapshot_local_poster_only = staticmethod(lambda _p: "")

            def __init__(self, grid: QListWidget, table: QTableWidget) -> None:
                self.grid_clips = grid
                self.ui = SimpleNamespace(
                    table_clips=table,
                    isVisible=lambda: False,
                    devicePixelRatioF=lambda: 1.0,
                )
                self.cache_dir = tempfile.gettempdir()
                self._clips_progressive_active = True
                self._clips_scan_active = False
                self._scan_snapshot_restore = False
                self._clips_scroll_active = False
                self._clips_revealing_thumbnails = WeakSet()
                self._library_panel_mode = "list"
                self._posters = SimpleNamespace(
                    image=lambda _k: None,
                    remember=lambda _k, _v: None,
                )

            def _clips_posters(self):
                return self._posters

        table = QTableWidget(1, 4)
        t0 = QTableWidgetItem("Demo Game")
        t0.setData(Qt.ItemDataRole.UserRole, "C:/clips/clip_730_20261216_010203")
        table.setItem(0, 0, t0)
        table.setItem(0, 2, QTableWidgetItem("Today"))
        table.setItem(0, 3, QTableWidgetItem("0:05"))

        grid = QListWidget()
        item = QListWidgetItem()
        grid.addItem(item)
        host = FakeHost(grid, table)

        with patch("steempeg.core.games.game_icon_cache_path", return_value=""):
            card = host._attach_clip_card_to_grid_item(item)

        self.assertIsNotNone(card)
        assert card is not None
        self.assertFalse(card.has_thumbnail())
        self.assertFalse(card._dim_no_preview)
        grid.close()

    def test_clip_card_border_and_fractional_dpr_clip(self) -> None:
        from PySide6.QtGui import QColor, QImage, QPixmap
        from PySide6.QtWidgets import QWidget
        from steempeg.ui.library.grid_view import (
            ClipCard,
            _CardBorderOverlay,
            _clip_pixmap_to_corners,
        )

        # Fractional 1.25 DPR thumbnail must have transparent clipped top-right & edges.
        src_pix = QPixmap(318, 180)
        src_pix.setDevicePixelRatio(1.25)
        src_pix.fill(QColor(255, 255, 255, 255))
        clipped = _clip_pixmap_to_corners(src_pix, 12, 12, 0, 0, w=254, h=144)
        clipped_img = clipped.toImage()
        self.assertEqual(clipped_img.pixelColor(clipped_img.width() - 1, 1).alpha(), 0)
        self.assertEqual(clipped_img.pixelColor(clipped_img.width() - 1, 70).alpha(), 0)
        self.assertEqual(clipped_img.pixelColor(0, 70).alpha(), 0)

        # Rendered ClipCard uses _CardBorderOverlay with symmetric left/right borders.
        host = QWidget()
        host.setStyleSheet("background: #161616;")
        host.resize(300, 220)
        thumb = QImage(320, 180, QImage.Format.Format_RGBA8888)
        thumb.fill(0xFFFFFFFF)
        for role in ("mid", "top"):
            card = ClipCard(
                "Test Game",
                "Today",
                "CLIP",
                "",
                "",
                0,
                thumb_image=thumb,
                parent=host,
            )
            card.set_edge_role(role)
            self.assertIsInstance(card._border_overlay, _CardBorderOverlay)
            card.move(20, 20)
            host.show()
            self._app.processEvents()
            snap = host.grab().toImage()
            host_dpr = snap.devicePixelRatio()
            y_mid = round(90 * host_dpr)
            x_left_border = round(20.5 * host_dpr)
            x_right_border = round((20 + 253.5) * host_dpr)
            self.assertLess(snap.pixelColor(x_left_border, y_mid).red(), 150)
            self.assertLess(snap.pixelColor(x_right_border, y_mid).red(), 150)
            if role == "mid":
                tr_corner = snap.pixelColor(
                    round((20 + 253) * host_dpr), round(21 * host_dpr)
                )
                self.assertLess(tr_corner.red(), 120)
            card.set_selected(True)
            self.assertEqual(card._border_overlay._border_width, 3.0)
            card.close()
        host.close()

    def test_smooth_trim_button_keeps_color_when_press_scaled(self) -> None:
        from PySide6.QtWidgets import QWidget
        from steempeg.ui.widgets.chrome_buttons import SmoothTrimButton
        from steempeg.ui.widgets.press_feedback import install_press_feedback_chip

        host = QWidget()
        host.setStyleSheet("background: #141414;")
        host.resize(160, 60)
        btn = SmoothTrimButton(" Trim", host)
        btn.setGeometry(20, 12, 90, 32)
        filt = install_press_feedback_chip(btn)
        assert filt is not None
        host.show()

        for active, check_rgb in (
            (False, lambda c: c.red() > 110 and c.green() > 80 and c.blue() < 80),
            (True, lambda c: c.red() > 100 and c.green() < 75 and c.blue() < 75),
        ):
            btn.set_trim_active(active)
            filt._apply_scale(0.94)
            self._app.processEvents()
            img = btn.grab().toImage()
            center = img.pixelColor(round(img.width() * 0.25), img.height() // 2)
            self.assertTrue(
                check_rgb(center),
                f"Expected {'red' if active else 'yellow'} fill at center, got {center.getRgb()}",
            )
        host.close()

    def test_repaint_widget_margin_walks_past_tight_wrapper(self) -> None:
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QPushButton, QWidget
        from steempeg.ui.widgets.press_feedback import repaint_widget_margin

        outer = QWidget()
        outer.setGeometry(0, 0, 200, 100)
        tight_wrap = QWidget(outer)
        tight_wrap.setGeometry(20, 20, 80, 32)
        btn = QPushButton("Leave", tight_wrap)
        btn.setGeometry(0, 0, 80, 32)

        updated_rects: list[QRect] = []
        orig_update = outer.update

        def spy_update(*args):
            if len(args) == 1 and isinstance(args[0], QRect):
                updated_rects.append(args[0])
            return orig_update(*args)

        outer.update = spy_update  # type: ignore[method-assign]
        repaint_widget_margin(btn, pad=2)
        self.assertEqual(len(updated_rects), 1)
        self.assertEqual(updated_rects[0], QRect(18, 18, 84, 36))
        outer.close()

    def test_press_feedback_and_dpi_guard_repaint_parent_margins(self) -> None:
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QPushButton, QWidget
        from steempeg.ui.widgets import press_feedback as pf

        host = QWidget()
        btn = QPushButton("Render Queue", host)
        btn.setGeometry(10, 10, 120, 32)
        filt = pf.install_press_feedback_chip(btn)
        guard = pf.ensure_fractional_dpi_fringe_guard(self._app)
        assert filt is not None and guard is not None

        with patch.object(pf, "repaint_widget_margin") as mock_repaint:
            filt._apply_scale(0.95)
            filt.eventFilter(btn, QEvent(QEvent.Type.Leave))
            filt.eventFilter(btn, QEvent(QEvent.Type.Hide))
            self.assertGreaterEqual(mock_repaint.call_count, 3)

        with (
            patch.object(pf, "_is_fractional_dpr", return_value=True),
            patch.object(pf, "repaint_widget_margin") as mock_guard_repaint,
        ):
            guard.eventFilter(btn, QEvent(QEvent.Type.Leave))
            mock_guard_repaint.assert_called_once_with(btn, pad=2)
        host.close()

    def test_volume_control_collapse_repaints_full_expanded_span(self) -> None:
        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QWidget
        from steempeg.ui.player.controls import audio as audio_mod

        host = QWidget()
        host.resize(320, 80)
        vol = audio_mod.VolumeControlWidget(host)
        vol.move(10, 10)
        vol.resize(44, 40)
        vol._expand_w = 210
        vol._last_painted_w = 210
        vol.anim_max.setEndValue(44)

        with patch.object(audio_mod, "repaint_widget_margin") as mock_repaint:
            vol.hide_items()
            mock_repaint.assert_called_once()
            _w, kwargs = mock_repaint.call_args[0][0], mock_repaint.call_args[1]
            self.assertIs(_w, vol)
            self.assertEqual(kwargs["pad"], 4)
            self.assertEqual(kwargs["extra_rect"], QRect(0, 0, 210, 40))
        host.close()

    def test_iter_steam_library_screenshots_scandir_and_skips_thumbnails(self) -> None:
        from steempeg.core.steam_screenshots import iter_steam_library_screenshots

        with tempfile.TemporaryDirectory() as tmp:
            shot_dir = os.path.join(tmp, "userdata", "12345678", "760", "remote", "730", "screenshots")
            thumb_dir = os.path.join(shot_dir, "thumbnails")
            os.makedirs(thumb_dir, exist_ok=True)
            img_a = os.path.join(shot_dir, "20261201120000_1.jpg")
            img_b = os.path.join(shot_dir, "20261201120001_1.png")
            thumb = os.path.join(thumb_dir, "20261201120000_1.jpg")
            ignored = os.path.join(shot_dir, "notes.txt")
            for p in (img_a, img_b, thumb, ignored):
                with open(p, "wb") as f:
                    f.write(b"x")

            rows = iter_steam_library_screenshots(steam_path=tmp)
            paths = {os.path.normpath(r["path"]) for r in rows}
            self.assertEqual(paths, {os.path.normpath(img_a), os.path.normpath(img_b)})
            self.assertTrue(all(r["app_id"] == "730" for r in rows))

    def test_screenshot_thumb_backfill_parallel_prescale_no_temp_files(self) -> None:
        from PIL import Image
        from steempeg.library.screenshots_library_cache import (
            THUMB_DIR,
            THUMB_MAX_H,
            THUMB_MAX_W,
            screenshot_thumb_path_nostat,
        )
        from steempeg.ui.library.screenshot_thumb_backfill import ScreenshotThumbBackfillWorker

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = os.path.join(tmp, "cache")
            src_dir = os.path.join(tmp, "src")
            os.makedirs(src_dir, exist_ok=True)
            entries: list[tuple[str, float]] = []
            for idx in range(6):
                p = os.path.join(src_dir, f"shot_{idx}.png")
                Image.new("RGB", (800, 450), color=(20 * idx, 80, 140)).save(p)
                entries.append((p, os.path.getmtime(p)))

            emitted: list[tuple[str, str]] = []
            worker = ScreenshotThumbBackfillWorker(entries, cache_dir)
            worker.thumb_ready.connect(lambda src, out: emitted.append((src, out)))
            worker.run()

            self.assertEqual(len(emitted), 6)
            for src, mtime in entries:
                out = screenshot_thumb_path_nostat(cache_dir, src, mtime)
                self.assertTrue(os.path.isfile(out))
                with Image.open(out) as thumb_img:
                    self.assertEqual(thumb_img.size, (THUMB_MAX_W, THUMB_MAX_H))
            leftover_tmp = [
                n for n in os.listdir(os.path.join(cache_dir, THUMB_DIR)) if ".tmp" in n
            ]
            self.assertEqual(leftover_tmp, [])

    def test_screenshot_photo_caches_dpr_pixmap_icons_and_fade(self) -> None:
        from PIL import Image
        from PySide6.QtGui import QPixmap
        from steempeg.ui.library import screenshot_photo as sp_mod

        sp_mod.clear_screenshot_photo_caches()
        with tempfile.TemporaryDirectory() as tmp:
            thumb = os.path.join(tmp, "thumb.jpg")
            icon = os.path.join(tmp, "icon.png")
            Image.new("RGB", (384, 216), color=(110, 80, 160)).save(thumb)
            Image.new("RGBA", (64, 64), color=(220, 180, 90, 255)).save(icon)

            card = sp_mod.ScreenshotPhoto(
                "", title="Test", subtitle="Steam", card_size="medium", source="steam"
            )
            card.show()
            self._app.processEvents()
            card.set_game_icon(icon)
            self.assertEqual(len(sp_mod._game_icon_cache), 1)
            card.set_thumbnail(thumb, animate=True)
            self.assertIsNone(card.graphicsEffect())
            self.assertIsNotNone(card._thumb_fade_anim)
            self.assertFalse(card._scaled_pix.isNull())
            self.assertEqual(len(sp_mod._thumb_pixmap_cache), 1)

            with patch.object(QPixmap, "scaled", side_effect=AssertionError("unexpected rescale")):
                card.repaint()
                self._app.processEvents()

            card._stop_thumb_fade()
            self.assertEqual(card._thumb_alpha, 1.0)
            card.close()
        sp_mod.clear_screenshot_photo_caches()

    def test_screenshots_lazy_full_shelf_sorting_o1_viewport_and_skip_stat(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QListWidget
        from steempeg.ui.library.rendered_library import (
            RenderedLibraryMixin,
            _SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX,
            _SHOT_VIEWPORT_OVERSCAN_TOP_PX,
        )

        class _FakeScreenshotsHost(RenderedLibraryMixin):
            def __init__(self, grid: QListWidget):
                self.ui = None
                self.grid_screenshots = grid
                self.table_screenshots = None
                self.cache_dir = ""
                self._library_panel_mode = "clips"
                self._screenshots_view_mode = "grid"
                self._screenshots_card_size = "medium"
                self._screenshots_session_painted = False
                self._screenshots_prefetch_payload = None
                self._screenshots_known_count = 0
                self._screenshots_cache_empty = False
                self._screenshot_live_paths = set()
                self._screenshot_items_by_path = {}
                self._screenshot_seen_paths = set()
                self._screenshots_filter_games = None
                self._screenshots_filter_folders = None
                self.game_names_cache = {}
                self._sort_applied_by_panel = {}

            def _screenshots_folder_path(self) -> str:
                return ""

            def _screenshots_global_sort_index(self) -> int:
                return 0

            def _update_library_count_label(self) -> None:
                pass

            def _sync_library_scrollbars(self) -> None:
                pass

            def _schedule_screenshots_viewport_refresh(self, delay_ms: int = 0) -> None:
                pass

            def _schedule_screenshots_grid_reflow(self, delay_ms: int = 0) -> None:
                pass

            def _schedule_screenshot_game_name_backfill(self) -> None:
                pass

        grid = QListWidget()
        grid.setViewMode(QListWidget.ViewMode.IconMode)
        grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        grid.setWrapping(True)
        grid.setUniformItemSizes(True)
        from steempeg.ui.library.card_sizes import screenshot_card_size_spec, screenshot_grid_size

        grid.setSpacing(screenshot_card_size_spec("medium").spacing)
        grid.setGridSize(screenshot_grid_size("medium"))
        grid.resize(620, 480)
        grid.show()

        host = _FakeScreenshotsHost(grid)
        steam_rows = [
            {
                "full_path": f"C:/fake/steam_{i:04d}.jpg",
                "mtime": float(1000 + i),
                "game_name": "Game B" if i % 3 == 0 else ("Game C" if i % 3 == 1 else "Game A"),
                "source": "steam",
                "app_id": "10",
            }
            for i in range(598)
        ]
        steempeg_rows = [
            {
                "full_path": "C:/fake/steempeg_new.png",
                "mtime": 2000.0,
                "game_name": "Game Z",
                "source": "steempeg",
                "app_id": "",
            },
            {
                "full_path": "C:/fake/steempeg_old.png",
                "mtime": 1500.0,
                "game_name": "Game A",
                "source": "steempeg",
                "app_id": "",
            },
        ]
        payload = {
            "steempeg_rows": steempeg_rows,
            "steam_rows": steam_rows,
            "games_catalog": {},
            "known_count": 600,
        }

        # While on Clips tab, prefetch payload stays idle (zero grid items).
        host._on_screenshots_cache_prefetch_ok(payload)
        self._app.processEvents()
        self.assertEqual(grid.count(), 0)

        # Switching to Screenshots plants every row at once.
        host._library_panel_mode = "screenshots"
        host._ensure_screenshots_shelf_for_tab()
        self.assertEqual(grid.count(), 600)

        # Sorting reorders ALL 600 rows (including Steam rows).
        class _Combo:
            def currentData(self):
                return 1  # Game Name A - Z

            def currentIndex(self):
                return 0

        host.combo_sort = _Combo()
        host._screenshots_global_sort_index = lambda: 1
        host.apply_screenshots_sorting()
        self.assertEqual(grid.item(0).data(Qt.ItemDataRole.UserRole + 1), "Game A")
        self.assertEqual(grid.item(599).data(Qt.ItemDataRole.UserRole + 1), "Game Z")

        # O(1) _screenshots_visible_items matches brute-force across scroll & filtering.
        grid.doItemsLayout()
        self._app.processEvents()
        bar = grid.verticalScrollBar()
        for frac in (0.0, 0.5, 1.0):
            bar.setValue(int(bar.maximum() * frac))
            self._app.processEvents()
            got = host._screenshots_visible_items()
            vp_area = grid.viewport().rect().adjusted(
                0, -_SHOT_VIEWPORT_OVERSCAN_TOP_PX, 0, _SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX
            )
            expected = [
                grid.item(i)
                for i in range(grid.count())
                if grid.item(i) is not None
                and not grid.item(i).isHidden()
                and vp_area.intersects(grid.visualRect(grid.model().index(i, 0)))
            ]
            self.assertEqual([id(it) for it in got], [id(it) for it in expected])

        # Filter hiding >65% of items still matches brute-force in O(1).
        host._screenshots_filter_games = {"Game A"}
        host._apply_screenshots_filters(refresh_viewport=False)
        grid.doItemsLayout()
        bar.setValue(int(bar.maximum() * 0.5))
        self._app.processEvents()
        got_filtered = host._screenshots_visible_items()
        vp_area = grid.viewport().rect().adjusted(
            0, -_SHOT_VIEWPORT_OVERSCAN_TOP_PX, 0, _SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX
        )
        expected_filtered = [
            grid.item(i)
            for i in range(grid.count())
            if grid.item(i) is not None
            and not grid.item(i).isHidden()
            and vp_area.intersects(grid.visualRect(grid.model().index(i, 0)))
        ]
        self.assertEqual([id(it) for it in got_filtered], [id(it) for it in expected_filtered])

        # Medium card size must NOT call os.path.getsize() during _attach_screenshot_photo.
        with patch("os.path.getsize", side_effect=AssertionError("getsize called")):
            host._attach_screenshot_photo(
                grid.item(0),
                "C:/fake/steam_0001.jpg",
                title="Game A",
                mtime=1200.0,
                source="steam",
            )
        grid.close()

    def test_clips_shelf_capacity_and_preseed_include_partial_bottom_row(self) -> None:
        import os
        import tempfile

        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QComboBox, QListWidget, QTableWidget, QWidget

        from steempeg.library.clips_library_cache import save_clips_library_cache
        from steempeg.library.scan import ScannedClip
        from steempeg.ui.library.card_sizes import (
            CARD_SIZE_BIG,
            CARD_SIZE_MEDIUM,
            CARD_SIZE_SMALL,
        )
        from steempeg.ui.library.controller import LibraryMixin
        from steempeg.ui.library.grid_view import ClipCard

        class _PreseedStub(LibraryMixin):
            def __init__(self, cache_dir: str, clips_dir: str, card_size: str) -> None:
                ui = QWidget()
                ui.resize(1600, 650)
                table = QTableWidget(0, 4, ui)
                ui.table_clips = table
                grid = QListWidget(ui)
                grid.setViewMode(QListWidget.ViewMode.IconMode)
                grid.setSpacing(15)
                grid.setGeometry(0, 0, 560, 900)
                combo = QComboBox(ui)
                combo.addItem("Default")
                self.ui = ui
                self.grid_clips = grid
                self.combo_sort = combo
                self.cache_dir = cache_dir
                self.clips_folders = [clips_dir]
                self.saved_filter_state = None
                self._clips_card_size = card_size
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

        with tempfile.TemporaryDirectory() as tmp:
            clips_dir = os.path.join(tmp, "clips")
            cache_dir = os.path.join(tmp, "cache")
            os.makedirs(clips_dir, exist_ok=True)
            os.makedirs(cache_dir, exist_ok=True)

            rows = []
            for idx in range(12):
                p = os.path.join(clips_dir, f"clip_3513350_20261218_{idx:06d}")
                os.makedirs(p, exist_ok=True)
                rows.append(
                    ScannedClip(
                        full_path=p,
                        game_name="Wuthering Waves",
                        rec_type="🎬 Clip",
                        date_display="18 December 2026\n01:30 AM",
                        duration_str="11s",
                        app_id="3513350",
                        icon_disk_path="",
                        use_unknown_icon=False,
                        health_level="healthy",
                        health_issues=[],
                    )
                )

            save_clips_library_cache(cache_dir, library_roots=[clips_dir], clips=rows)

            stub = _PreseedStub(cache_dir, clips_dir, CARD_SIZE_BIG)
            try:
                # Big (254x184, spacing=15 -> cell_h=199, cols=2): 900px = 4 full + 1 partial = 10.
                self.assertEqual(stub._clips_shelf_capacity(), 10)

                # Medium (168x136, spacing=10 -> cell_h=146): ceil(900/146) = 7 rows.
                stub._clips_card_size = CARD_SIZE_MEDIUM
                stub.grid_clips.setSpacing(10)
                self.assertEqual(stub._clips_shelf_capacity(), 21)

                # Small (128x108, spacing=8 -> cell_h=116): ceil(900/116) = 8 rows.
                stub._clips_card_size = CARD_SIZE_SMALL
                stub.grid_clips.setSpacing(8)
                self.assertEqual(stub._clips_shelf_capacity(), 32)

                # Reset to Big and verify pre-seed materializes rows 1..5 (indices 0..9) only.
                stub._clips_card_size = CARD_SIZE_BIG
                stub.grid_clips.setSpacing(15)
                stub._seed_progressive_clips_from_cache([clips_dir])
                self.assertEqual(stub.grid_clips.count(), 12)
                for i in range(10):
                    self.assertIsInstance(
                        stub.grid_clips.itemWidget(stub.grid_clips.item(i)),
                        ClipCard,
                    )
                for i in range(10, 12):
                    self.assertIsNone(
                        stub.grid_clips.itemWidget(stub.grid_clips.item(i))
                    )
            finally:
                stub.ui.close()

    def test_settings_dialog_drops_library_shelf_combo_and_keeps_pref_compat(self) -> None:
        from steempeg.ui.settings_dialog import SettingsDialog
        from steempeg.ui.settings_prefs import (
            KEY_SCREENSHOTS_SHELF_LOAD,
            SHOTS_SHELF_SCROLL,
            load_screenshots_shelf_load,
        )

        self.assertEqual(
            load_screenshots_shelf_load({KEY_SCREENSHOTS_SHELF_LOAD: "v50"}), "full"
        )
        self.assertEqual(load_screenshots_shelf_load({}), SHOTS_SHELF_SCROLL)
        dlg = SettingsDialog(app=None)
        self.assertFalse(hasattr(dlg, "_combo_shots_shelf"))
        dlg.close()


if __name__ == "__main__":
    unittest.main()
