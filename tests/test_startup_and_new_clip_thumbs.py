"""Regression tests for Progressive new-clip poster delivery and startup HWND guards."""
from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import MagicMock

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import (
    QApplication,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from steempeg.ui.library.clips_constants import _CLIP_HEALTH_ROLE
from steempeg.ui.library.controller import LibraryMixin
from steempeg.ui.main_window import MainWindow
from steempeg.ui.player.controls.timeline import CustomTimelineWidget
from steempeg.ui.window_chrome import _nearly_maximized, refresh_dwm_chrome


class _FakeProgressiveHost(LibraryMixin):
    def __init__(self, cache_dir: str) -> None:
        self.cache_dir = cache_dir
        self.grid_clips = QListWidget()
        self.ui = type(
            "_UI",
            (),
            {
                "table_clips": QTableWidget(0, 4),
                "isVisible": lambda _self: True,
                "devicePixelRatioF": lambda _self: 1.0,
            },
        )()
        self._clips_progressive_active = True
        self._clips_scan_active = True
        self._scan_append_new_only = True
        self._scan_snapshot_restore = False
        self._clips_eager_cards_pending = False
        self._clips_poster_indexes = {}
        self._clips_revealing_thumbnails = set()
        self._clips_scroll_active = False
        self._library_panel_mode = "clips"
        self._fake_posters = MagicMock()
        self._fake_posters.image.return_value = None

    def _clips_posters(self):
        return self._fake_posters

    def _clip_card_footer_text(self, title: str, date_raw: str, dur_str: str) -> str:
        return f"{date_raw} • {dur_str}".strip(" •")

    def _fade_in_new_card(self, card, item) -> None:
        return None


class StartupAndNewClipThumbsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def _add_clip_row_and_item(self, host: _FakeProgressiveHost, path: str) -> QListWidgetItem:
        table = host.ui.table_clips
        row = table.rowCount()
        table.insertRow(row)
        t_item = QTableWidgetItem("Wuthering Waves")
        t_item.setData(Qt.UserRole, path)
        t_item.setData(_CLIP_HEALTH_ROLE, "healthy")
        table.setItem(row, 0, t_item)
        table.setItem(row, 1, QTableWidgetItem("CLIP"))
        table.setItem(row, 2, QTableWidgetItem("01 January 2027\n03:39 AM"))
        table.setItem(row, 3, QTableWidgetItem("56s"))

        g_item = QListWidgetItem()
        g_item.setData(Qt.UserRole, row)
        g_item.setData(Qt.UserRole + 1, path)
        host.grid_clips.addItem(g_item)
        return g_item

    def _make_sample_image(self) -> QImage:
        img = QImage(32, 18, QImage.Format.Format_ARGB32)
        img.fill(QColor(80, 160, 240))
        return img

    def test_attach_registers_poster_index_and_delivers_qimage(self) -> None:
        host = _FakeProgressiveHost(cache_dir="")
        path = r"C:\clips\clip_3513350_20270101_003901"
        g_item = self._add_clip_row_and_item(host, path)

        card = host._attach_clip_card_to_grid_item(g_item)
        self.assertIsNotNone(card)
        assert card is not None
        self.assertFalse(card.has_thumbnail())

        key = host._clip_key(path)
        self.assertIn(key, host._clips_poster_indexes)
        self.assertTrue(host._clips_poster_indexes[key].isValid())

        host._apply_clip_poster_thumb(path, self._make_sample_image())
        self.assertTrue(card.has_thumbnail())

    def test_apply_clip_poster_thumb_falls_back_when_index_cleared(self) -> None:
        host = _FakeProgressiveHost(cache_dir="")
        path = r"C:\clips\clip_3513350_20270101_003302"
        g_item = self._add_clip_row_and_item(host, path)

        card = host._attach_clip_card_to_grid_item(g_item)
        self.assertIsNotNone(card)
        assert card is not None
        host._clips_poster_indexes.clear()

        host._apply_clip_poster_thumb(path, self._make_sample_image())
        self.assertTrue(card.has_thumbnail())
        self.assertIn(host._clip_key(path), host._clips_poster_indexes)

    def test_nearly_maximized_does_not_create_hwnd(self) -> None:
        widget = QWidget()
        self.assertFalse(widget.testAttribute(Qt.WidgetAttribute.WA_WState_Created))
        self.assertFalse(_nearly_maximized(widget))
        self.assertFalse(widget.testAttribute(Qt.WidgetAttribute.WA_WState_Created))
        refresh_dwm_chrome(widget)
        self.assertFalse(widget.testAttribute(Qt.WidgetAttribute.WA_WState_Created))

    def test_main_window_and_timeline_do_not_create_premature_hwnds(self) -> None:
        win = MainWindow()
        try:
            self.assertFalse(win.testAttribute(Qt.WidgetAttribute.WA_WState_Created))
            if sys.platform == "win32":
                self.assertTrue(win.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen))
        finally:
            win.close()
            win.deleteLater()

        parent = QWidget()
        timeline = CustomTimelineWidget(parent)
        try:
            self.assertFalse(timeline.testAttribute(Qt.WidgetAttribute.WA_WState_Created))
            self.assertFalse(
                timeline.canvas.preview_widget.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
            )
            self.assertFalse(
                timeline.canvas.text_tooltip.testAttribute(Qt.WidgetAttribute.WA_WState_Created)
            )
        finally:
            timeline.canvas.fps_timer.stop()
            parent.deleteLater()

    def test_find_new_clip_rows_fast_skips_cached_and_temp_and_sorts_newest_first(self) -> None:
        import tempfile
        from pathlib import Path

        from steempeg.library.clips_library_cache import find_new_clip_rows_fast

        with tempfile.TemporaryDirectory() as tmp:
            clips_dir = Path(tmp) / "clips"
            clips_dir.mkdir()
            old_cached = clips_dir / "clip_3513350_20261201_100000"
            new_older = clips_dir / "clip_3513350_20261230_120000"
            new_newest = clips_dir / "clip_3513350_20270101_150000"
            temp_clip = clips_dir / "clip_3513350_20270101_160000"
            for folder in (old_cached, new_older, new_newest, temp_clip):
                folder.mkdir()
            (temp_clip / "clip.pb").write_bytes(b"temp")
            from unittest.mock import patch

            known_keys = {os.path.normcase(os.path.normpath(str(old_cached)))}
            with patch(
                "steempeg.library.clips_library_cache.is_temporary_steam_clip",
                side_effect=lambda p: os.path.basename(p) == temp_clip.name,
            ), patch(
                "steempeg.core.games.find_local_steam_game_name",
                return_value="Wuthering Waves",
            ):
                rows = find_new_clip_rows_fast(
                    [str(clips_dir)],
                    known_keys,
                    cache_dir=tmp,
                    health_cache={},
                    game_names_cache={},
                )

            self.assertEqual(
                [os.path.normcase(r.full_path) for r in rows],
                [
                    os.path.normcase(os.path.normpath(str(new_newest))),
                    os.path.normcase(os.path.normpath(str(new_older))),
                ],
            )
            self.assertEqual(rows[0].game_name.strip(), "Wuthering Waves")

    def test_seed_progressive_clips_from_cache_includes_new_folders_immediately(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from steempeg.library.clips_library_cache import save_clips_library_cache
        from steempeg.library.scan import ScannedClip

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "SteamLibrary"
            clips_dir = root / "clips"
            clips_dir.mkdir(parents=True)
            cached_clip = clips_dir / "clip_3513350_20261220_100000"
            brand_new = clips_dir / "clip_3513350_20270101_200000"
            cached_clip.mkdir()
            brand_new.mkdir()
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir()

            save_clips_library_cache(
                str(cache_dir),
                library_roots=[str(root)],
                clips=[
                    ScannedClip(
                        full_path=str(cached_clip),
                        game_name="   Wuthering Waves",
                        rec_type="🎬 Clip",
                        date_display="20 December 2026\n10:00 AM",
                        duration_str="10s",
                        app_id="3513350",
                        icon_disk_path="",
                        use_unknown_icon=False,
                        health_level="healthy",
                        health_issues=[],
                    )
                ],
            )

            host = _FakeProgressiveHost(cache_dir=str(cache_dir))
            host._clip_health_cache = {}
            host.game_names_cache = {"3513350": "Wuthering Waves"}
            host.saved_filter_state = None
            host._search_query_for_scope = lambda _scope: ""
            host._clips_fitted_slot_count = lambda: 0
            host._clips_shelf_items = lambda _slots: []
            host._update_library_count_label = lambda: None
            host._ensure_clip_health_cache = lambda: None
            host._insert_scanned_clip_row = lambda row: (
                host.ui.table_clips.insertRow(host.ui.table_clips.rowCount())
                or host.ui.table_clips.setItem(
                    host.ui.table_clips.rowCount() - 1,
                    0,
                    QTableWidgetItem(row.full_path),
                )
            )

            with patch(
                "steempeg.core.steam_recording_metadata.is_temporary_steam_clip",
                return_value=False,
            ), patch(
                "steempeg.library.clips_library_cache.is_temporary_steam_clip",
                return_value=False,
            ):
                seeded = host._seed_progressive_clips_from_cache([str(root)])

            self.assertIn(os.path.normcase(os.path.normpath(str(cached_clip))), seeded)
            self.assertIn(os.path.normcase(os.path.normpath(str(brand_new))), seeded)
            first_row_path = host.ui.table_clips.item(0, 0).text()
            self.assertEqual(
                os.path.normcase(os.path.normpath(first_row_path)),
                os.path.normcase(os.path.normpath(str(brand_new))),
            )


if __name__ == "__main__":
    unittest.main()
