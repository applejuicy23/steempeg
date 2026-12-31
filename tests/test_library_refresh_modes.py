"""Unit tests for the three-mode library Refresh system (Light / Full / per-tab)."""
from __future__ import annotations

import os
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QApplication,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
    QWidgetAction,
)

from steempeg.library import rendered_scan, scan
from steempeg.library.rendered_scan import ScannedRenderedFile
from steempeg.library.scan import ScannedClip
from steempeg.ui.library.clip_poster_backfill import ProgressivePosters
from steempeg.ui.library.controller import LibraryMixin
from steempeg.ui.library.library_styles import sync_library_scrollbars
from steempeg.ui.library.rendered_library import (
    RenderedLibraryMixin,
    _SHOT_APP_ID_ROLE,
    _SHOT_GAME_ROLE,
    _SHOT_MTIME_ROLE,
    _SHOT_SOURCE_ROLE,
)
from steempeg.ui.library.steam_screenshots_scan import SteamScreenshotsScanWorker
from steempeg.ui.widgets.refresh_button import RefreshButton, RefreshMenuHeader


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _dummy_clip(path: str) -> ScannedClip:
    return ScannedClip(
        full_path=path,
        game_name="Test Game",
        rec_type="CLIP",
        date_display="01 Jan 2026\n12:00 PM",
        duration_str="0:10",
        app_id="123",
        icon_disk_path="",
        use_unknown_icon=False,
        health_level="healthy",
        health_issues=[],
    )


def _dummy_rendered(path: str) -> ScannedRenderedFile:
    return ScannedRenderedFile(
        full_path=path,
        display_title=os.path.basename(path),
        icon_path="",
        is_unknown=False,
        game_filter_name="Test Game",
        type_label="MP4",
        date_str="01 Jan 2026",
        time_str="12:00 PM",
        size_str="1.0 MB",
        needs_poster=False,
    )


def _flip_drive_case(path: str) -> str:
    drive, rest = os.path.splitdrive(os.path.normpath(path))
    if drive:
        flipped = drive.lower() if drive.isupper() else drive.upper()
        return flipped + rest
    return path


class _CombinedLibraryHost(RenderedLibraryMixin, LibraryMixin):
    """Minimal host combining RenderedLibraryMixin + LibraryMixin MRO."""


class TestScanDiffHelpers(unittest.TestCase):
    def test_run_library_scan_known_paths_case_insensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_clip = os.path.join(tmp, "clip_100_20260101_120000")
            new_clip = os.path.join(tmp, "clip_100_20260101_130000")
            os.makedirs(old_clip)
            os.makedirs(new_clip)
            emitted: list[str] = []
            discovered_counts: list[int] = []

            def _fake_single(path, **_kwargs):
                return _dummy_clip(path)

            with (
                mock.patch.object(
                    scan,
                    "discover_clip_paths",
                    return_value=([old_clip, new_clip], 0),
                ),
                mock.patch.object(scan, "scan_single_clip", side_effect=_fake_single),
            ):
                stats = scan.run_library_scan(
                    [tmp],
                    cache_dir=tmp,
                    health_cache={},
                    game_names_cache={},
                    fast=True,
                    on_discovered=discovered_counts.append,
                    on_clip=lambda row, _i, _t: emitted.append(row.full_path),
                    should_cancel=lambda: False,
                    known_paths={_flip_drive_case(old_clip)},
                )

            self.assertEqual(stats.clip_count, 1)
            self.assertEqual(discovered_counts, [0, 1])
            self.assertEqual(emitted, [new_clip])

    def test_run_rendered_scan_known_paths_case_insensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_file = os.path.join(tmp, "clip_100_old.mp4")
            new_file = os.path.join(tmp, "clip_100_new.mp4")
            with open(old_file, "wb") as fh:
                fh.write(b"a")
            with open(new_file, "wb") as fh:
                fh.write(b"b")
            emitted: list[str] = []
            discovered: list[int] = []

            with mock.patch.object(
                rendered_scan,
                "scan_single_rendered_file",
                side_effect=lambda full, *_a, **_kw: _dummy_rendered(full),
            ):
                stats = rendered_scan.run_rendered_scan(
                    [tmp],
                    {},
                    tmp,
                    {},
                    known_paths={_flip_drive_case(old_file)},
                    on_discovered=discovered.append,
                    on_file=lambda row, _i, _t: emitted.append(row.full_path),
                )

            self.assertEqual(stats.file_count, 1)
            self.assertEqual(discovered, [1])
            self.assertEqual(emitted, [new_file])

    def test_steam_screenshots_worker_known_paths_diff(self):
        _app()
        with tempfile.TemporaryDirectory() as tmp:
            keep = os.path.join(tmp, "keep.jpg")
            deleted = os.path.join(tmp, "deleted.jpg")
            added = os.path.join(tmp, "added.jpg")
            fake_entries = [
                {"path": keep, "mtime": 10.0, "app_id": "570", "game_name": "Dota 2"},
                {"path": added, "mtime": 20.0, "app_id": "570", "game_name": "Dota 2"},
            ]
            worker = SteamScreenshotsScanWorker(
                game_names_cache={"570": "Dota 2"},
                known_paths={_flip_drive_case(keep), deleted},
            )
            batches: list[list] = []
            removed: list[list] = []
            finished: list[int] = []
            worker.batch_ready.connect(batches.append)
            worker.removed_paths_ready.connect(removed.append)
            worker.finished_ok.connect(finished.append)

            with mock.patch(
                "steempeg.core.steam_screenshots.iter_steam_library_screenshots",
                return_value=fake_entries,
            ):
                worker.run()

            self.assertEqual(removed, [[deleted]])
            self.assertEqual(len(batches), 1)
            self.assertEqual([r["path"] for r in batches[0]], [added])
            self.assertEqual(finished, [1])

    def test_progressive_posters_clear_failed_preserves_images(self):
        _app()
        with tempfile.TemporaryDirectory() as tmp:
            posters = ProgressivePosters(tmp)
            img = QImage(4, 4, QImage.Format.Format_ARGB32)
            img.fill(Qt.GlobalColor.red)
            posters.remember("cached_key", img)
            posters._failed.add("failed_key")

            posters.clear_failed()

            self.assertEqual(posters._failed, set())
            self.assertIsNotNone(posters.image("cached_key"))


class TestRefreshMenuAndDispatch(unittest.TestCase):
    def _build_host(self, mode: str):
        _app()
        host = _CombinedLibraryHost()
        host.ui = QWidget()
        host.btn_refresh = RefreshButton(host.ui)
        host._library_panel_mode = mode
        host.light_refresh_active_library_section = mock.Mock()
        host.full_refresh_active_library_section = mock.Mock()
        host.full_refresh_all_libraries = mock.Mock()
        host.refresh_steam_icons = mock.Mock()
        host.refresh_steam_banners = mock.Mock()
        host.refresh_steam_names = mock.Mock()
        host.recheck_clip_health = mock.Mock()
        host.recheck_rendered_health = mock.Mock()
        host.setup_refresh_menu()
        return host

    def test_refresh_button_tooltip(self):
        _app()
        btn = RefreshButton()
        self.assertIn("Light refresh libraries", btn.main_btn.toolTip())

    def test_menu_actions_and_dispatch_for_all_tabs(self):
        expected = {
            "clips": (
                "⚡  Light Refresh Clips Manager",
                "🔄  Full Refresh Clips Manager",
                "🔄  Full Refresh All",
            ),
            "rendered": (
                "⚡  Light Refresh Rendered videos",
                "🔄  Full Refresh Rendered videos",
                "🔄  Full Refresh All",
            ),
            "screenshots": (
                "⚡  Light Refresh Screenshots",
                "🔄  Full Refresh Screenshots",
                "🔄  Full Refresh All",
            ),
        }
        for mode, labels in expected.items():
            with self.subTest(mode=mode):
                host = self._build_host(mode)
                captured: list[QMenu] = []

                class _CapturingMenu(QMenu):
                    def exec(self, *_args, **_kwargs):
                        captured.append(self)
                        return None

                with mock.patch(
                    "steempeg.ui.library.controller.QMenu", _CapturingMenu
                ):
                    host.btn_refresh.menu_btn.click()

                self.assertEqual(len(captured), 1)
                non_sep = [a for a in captured[0].actions() if not a.isSeparator()]
                self.assertIsInstance(non_sep[0], QWidgetAction)
                header_widget = non_sep[0].defaultWidget()
                self.assertIsInstance(header_widget, RefreshMenuHeader)
                self.assertIn("Library Refresh", header_widget.title.text())
                actions = [a for a in non_sep if not isinstance(a, QWidgetAction)]
                self.assertEqual(tuple(a.text() for a in actions[:3]), labels)

                actions[0].trigger()
                actions[1].trigger()
                actions[2].trigger()
                host.light_refresh_active_library_section.assert_called_once()
                host.full_refresh_active_library_section.assert_called_once()
                host.full_refresh_all_libraries.assert_called_once()

                if mode == "clips":
                    self.assertTrue(any("icons" in a.text().lower() for a in actions[3:]))
                    self.assertTrue(any("health" in a.text().lower() for a in actions[3:]))
                elif mode == "rendered":
                    self.assertTrue(any("rendered health" in a.text().lower() for a in actions[3:]))
                else:
                    self.assertEqual(len(actions), 3)

    def test_rendered_mixin_refresh_library_calls_light_refresh_all(self):
        host = _CombinedLibraryHost()
        host.light_refresh_all_libraries = mock.Mock()
        host.refresh_library()
        host.light_refresh_all_libraries.assert_called_once()


class TestLightRefreshBehaviors(unittest.TestCase):
    def test_light_refresh_clips_prunes_deleted_and_keeps_unrelated_preview(self):
        _app()
        with tempfile.TemporaryDirectory() as tmp:
            alive_path = os.path.join(tmp, "clip_100_alive")
            gone_path = os.path.join(tmp, "clip_100_gone")
            os.makedirs(alive_path)

            host = _CombinedLibraryHost()
            host.ui = QWidget()
            host.ui.table_clips = QTableWidget(0, 4)
            host.grid_clips = QListWidget()
            host.clips_folders = [tmp]
            host.cache_dir = tmp
            host._library_panel_mode = "clips"
            host._library_clip_rows = [_dummy_clip(alive_path), _dummy_clip(gone_path)]
            host._preview_clip_path = alive_path
            host._clips_scan_active = False

            for idx, row in enumerate(host._library_clip_rows):
                host.ui.table_clips.insertRow(idx)
                item = QTableWidgetItem(row.game_name)
                item.setData(Qt.ItemDataRole.UserRole, row.full_path)
                host.ui.table_clips.setItem(idx, 0, item)
                gitem = QListWidgetItem(row.game_name)
                gitem.setData(Qt.ItemDataRole.UserRole, idx)
                gitem.setData(Qt.ItemDataRole.UserRole + 1, row.full_path)
                host.grid_clips.addItem(gitem)

            host._media_path_is_in_use = (
                lambda p: os.path.normpath(p) == os.path.normpath(alive_path)
            )
            host.close_current_clip = mock.Mock()
            host.reapply_saved_library_filters = mock.Mock()
            host._persist_clips_library_snapshot = mock.Mock()
            host._refresh_clips_missing_media = mock.Mock()
            host._append_new_clips_only = mock.Mock()

            host.light_refresh_clips_library()

            host.close_current_clip.assert_not_called()
            host.reapply_saved_library_filters.assert_called_once()
            host._persist_clips_library_snapshot.assert_called_once()
            host._refresh_clips_missing_media.assert_called_once()
            host._append_new_clips_only.assert_called_once()
            self.assertEqual([r.full_path for r in host._library_clip_rows], [alive_path])
            self.assertEqual(host.ui.table_clips.rowCount(), 1)
            self.assertEqual(host.grid_clips.count(), 1)
            self.assertTrue(host._light_refresh_clips_pruned)
            self.assertTrue(host._light_refresh_clips_requested)

    def test_light_refresh_rendered_prunes_deleted_without_wiping_survivors(self):
        _app()
        with tempfile.TemporaryDirectory() as tmp:
            alive_file = os.path.join(tmp, "alive.mp4")
            gone_file = os.path.join(tmp, "gone.mp4")
            with open(alive_file, "wb") as fh:
                fh.write(b"ok")

            host = _CombinedLibraryHost()
            host.table_rendered = QTableWidget(0, 4)
            host.grid_rendered = QListWidget()
            host.cache_dir = tmp
            host.game_names_cache = {}
            host._rendered_scan_active = False
            host._ensure_rendered_widgets = mock.Mock()
            host._collect_rendered_scan_roots = mock.Mock(return_value=[])
            host._apply_rendered_filters = mock.Mock()
            host._persist_rendered_library_snapshot = mock.Mock()
            host._update_library_count_label = mock.Mock()
            host._library_rendered_rows = [
                _dummy_rendered(alive_file),
                _dummy_rendered(gone_file),
            ]
            host._saved_rendered_selection_path = gone_file

            surviving_card = types.SimpleNamespace(row_idx=0)
            for idx, row in enumerate(host._library_rendered_rows):
                host.table_rendered.insertRow(idx)
                item = QTableWidgetItem(row.display_title)
                item.setData(Qt.ItemDataRole.UserRole, row.full_path)
                host.table_rendered.setItem(idx, 0, item)
                gitem = QListWidgetItem(row.display_title)
                gitem.setData(Qt.ItemDataRole.UserRole, idx)
                gitem.setData(Qt.ItemDataRole.UserRole + 1, row.full_path)
                host.grid_rendered.addItem(gitem)
            # Track surviving card index remap via direct itemWidget lookup.
            with mock.patch.object(
                host.grid_rendered,
                "itemWidget",
                side_effect=lambda it: surviving_card
                if it.data(Qt.ItemDataRole.UserRole + 1) == alive_file
                else None,
            ):
                host.light_refresh_rendered_library()

            self.assertEqual([r.full_path for r in host._library_rendered_rows], [alive_file])
            self.assertEqual(host.table_rendered.rowCount(), 1)
            self.assertEqual(host.grid_rendered.count(), 1)
            self.assertEqual(host.grid_rendered.item(0).data(Qt.ItemDataRole.UserRole), 0)
            self.assertEqual(surviving_card.row_idx, 0)
            self.assertEqual(host._saved_rendered_selection_path, "")
            host._apply_rendered_filters.assert_called_once()
            host._persist_rendered_library_snapshot.assert_called_once()

    def test_light_refresh_screenshots_skips_unopened_and_diffs_when_loaded(self):
        _app()
        with tempfile.TemporaryDirectory() as tmp:
            kept_local = os.path.join(tmp, "kept.png")
            new_local = os.path.join(tmp, "new.png")
            gone_local = os.path.join(tmp, "gone.png")
            steam_shot = os.path.join(tmp, "steam_1.jpg")
            with open(kept_local, "wb") as fh:
                fh.write(b"1")
            with open(new_local, "wb") as fh:
                fh.write(b"2")

            host = _CombinedLibraryHost()
            host._library_panel_mode = "clips"
            host.grid_screenshots = QListWidget()
            host.table_screenshots = QTableWidget(0, 4)
            host._screenshots_session_painted = False
            host._ensure_screenshots_widgets = mock.Mock()
            host._screenshots_folder_path = mock.Mock(return_value=tmp)
            host._start_steam_screenshots_scan = mock.Mock()
            host._schedule_screenshots_viewport_refresh = mock.Mock()

            # Unopened Screenshots tab must not trigger a Steam scan.
            host.light_refresh_screenshots_library(only_if_loaded=True)
            host._start_steam_screenshots_scan.assert_not_called()

            # Populate loaded grid with kept local, deleted local, and steam shot.
            host._screenshots_scanned_folder = tmp
            host._screenshots_session_painted = True
            host._screenshot_seen_paths = set()
            host._screenshot_items_by_path = {}
            host._screenshot_live_paths = set()
            for path, source in (
                (kept_local, "steempeg"),
                (gone_local, "steempeg"),
                (steam_shot, "steam"),
            ):
                it = QListWidgetItem()
                it.setData(Qt.ItemDataRole.UserRole, path)
                it.setData(_SHOT_MTIME_ROLE, 1.0)
                it.setData(_SHOT_GAME_ROLE, "Test Game")
                it.setData(_SHOT_SOURCE_ROLE, source)
                it.setData(_SHOT_APP_ID_ROLE, "")
                host.grid_screenshots.addItem(it)
                key = host._screenshot_path_key(path)
                host._screenshot_seen_paths.add(key)
                host._screenshot_items_by_path[key] = it

            host._collect_steempeg_screenshot_rows = mock.Mock(
                return_value=[
                    {
                        "full_path": kept_local,
                        "mtime": 1.0,
                        "game_name": "Test Game",
                        "source": "steempeg",
                        "app_id": "",
                    },
                    {
                        "full_path": new_local,
                        "mtime": 2.0,
                        "game_name": "Test Game",
                        "source": "steempeg",
                        "app_id": "",
                    },
                ]
            )
            host._enrich_steempeg_screenshot_identity = lambda _p, g, a, source="steempeg": (g, a)
            host._screenshots_cell_qsize = mock.Mock(return_value=host.grid_screenshots.sizeHint())

            host.light_refresh_screenshots_library(only_if_loaded=True)

            paths = [
                host.grid_screenshots.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(host.grid_screenshots.count())
            ]
            self.assertIn(kept_local, paths)
            self.assertIn(new_local, paths)
            self.assertIn(steam_shot, paths)
            self.assertNotIn(gone_local, paths)
            host._start_steam_screenshots_scan.assert_called_once_with(
                known_paths={steam_shot},
                light_mode=True,
                light_changed=True,
            )
            host._schedule_screenshots_viewport_refresh.assert_called_once_with(0)


class TestRefreshVisualFeedback(unittest.TestCase):
    def test_refresh_button_busy_spinner_and_menu_guard(self):
        _app()
        host = _CombinedLibraryHost()
        host.ui = QWidget()
        host.btn_refresh = RefreshButton(host.ui)
        host._library_panel_mode = "clips"
        host.setup_refresh_menu()

        self.assertFalse(host.btn_refresh.is_busy())
        self.assertTrue(host.btn_refresh.main_btn.isEnabled())
        self.assertFalse(host.btn_refresh.menu_btn.icon().isNull())

        host.btn_refresh.set_busy(True)
        self.assertTrue(host.btn_refresh.is_busy())
        self.assertFalse(host.btn_refresh.main_btn.isEnabled())
        self.assertTrue(host.btn_refresh.menu_btn.icon().isNull())

        menu_opened: list[bool] = []

        class _FailIfOpenedMenu(QMenu):
            def exec(self, *_args, **_kwargs):
                menu_opened.append(True)
                return None

        with mock.patch(
            "steempeg.ui.library.controller.QMenu", _FailIfOpenedMenu
        ):
            host.btn_refresh.menu_btn.click()
        self.assertEqual(menu_opened, [])

        host.btn_refresh.set_busy(False)
        self.assertFalse(host.btn_refresh.is_busy())
        self.assertTrue(host.btn_refresh.main_btn.isEnabled())
        self.assertFalse(host.btn_refresh.menu_btn.icon().isNull())

    def test_scrollbars_stay_visible_during_light_refresh_and_hide_on_full(self):
        _app()
        host = _CombinedLibraryHost()
        host.ui = QWidget()
        host.ui.table_clips = QTableWidget()
        host.grid_clips = QListWidget()
        host.table_rendered = QTableWidget()
        host.grid_rendered = QListWidget()
        host.grid_screenshots = QListWidget()
        host.table_screenshots = QTableWidget()

        with mock.patch(
            "steempeg.ui.library.library_styles.library_view_needs_vertical_scroll",
            return_value=True,
        ):
            # Light refresh on Clips keeps scrollbar visible.
            host._clips_scan_active = True
            host._scan_append_new_only = True
            host._rendered_scan_active = False
            sync_library_scrollbars(host)
            self.assertEqual(
                host.grid_clips.verticalScrollBarPolicy(),
                Qt.ScrollBarPolicy.ScrollBarAlwaysOn,
            )

            # Light refresh on Rendered keeps scrollbar visible.
            host._clips_scan_active = False
            host._rendered_scan_active = True
            host._rendered_scan_append_new_only = True
            sync_library_scrollbars(host)
            self.assertEqual(
                host.grid_rendered.verticalScrollBarPolicy(),
                Qt.ScrollBarPolicy.ScrollBarAlwaysOn,
            )

            # Full scan on Clips still hides scrollbars during rebuild.
            host._clips_scan_active = True
            host._scan_append_new_only = False
            host._rendered_scan_active = False
            sync_library_scrollbars(host)
            self.assertEqual(
                host.grid_clips.verticalScrollBarPolicy(),
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
            )

    def test_refresh_visual_lock_waits_for_workers_and_pulse(self):
        _app()
        host = _CombinedLibraryHost()
        host.ui = QWidget()
        host.btn_refresh = RefreshButton(host.ui)
        host.grid_clips = QListWidget()
        host.ui.table_clips = QTableWidget()
        host.grid_rendered = QListWidget()
        host.table_rendered = QTableWidget()
        host.grid_screenshots = QListWidget()
        host.table_screenshots = QTableWidget()
        host.combo_sort = QPushButton("Sort")
        host.btn_filter_pill = QPushButton("Filter")
        host._clips_scan_active = True
        host._scan_append_new_only = True
        host._rendered_scan_active = False
        host._steam_screenshots_worker = None
        host._sync_library_scrollbars = mock.Mock()

        host._begin_refresh_visual_feedback(light=True)
        self.assertTrue(host.btn_refresh.is_busy())
        self.assertFalse(host.grid_clips.isEnabled())
        self.assertFalse(host.grid_rendered.isEnabled())
        self.assertFalse(host.combo_sort.isEnabled())
        self.assertFalse(host.btn_filter_pill.isEnabled())

        # _sync_library_scan_interaction_lock(busy=False) must NOT unlock mid-refresh.
        host._sync_library_scan_interaction_lock(busy=False)
        self.assertFalse(host.grid_clips.isEnabled())
        self.assertTrue(host.btn_refresh.is_busy())

        # Pulse finished while worker is still running -> stay locked.
        host._on_refresh_pulse_done()
        self.assertTrue(host._refresh_visual_active)
        self.assertFalse(host.grid_clips.isEnabled())
        self.assertTrue(host.btn_refresh.is_busy())

        # Worker finishes after pulse -> unlock cleanly.
        host._clips_scan_active = False
        host._maybe_finish_refresh_visual_feedback()
        self.assertFalse(host._refresh_visual_active)
        self.assertFalse(host.btn_refresh.is_busy())
        self.assertTrue(host.grid_clips.isEnabled())
        self.assertTrue(host.grid_rendered.isEnabled())
        self.assertTrue(host.combo_sort.isEnabled())
        self.assertTrue(host.btn_filter_pill.isEnabled())


class TestFastScanAndPreviewSwitch(unittest.TestCase):
    def test_scan_stream_chunks_matches_stream_chunk_numbers(self):
        from steempeg.core.dash.repair import _scan_stream_chunks, _stream_chunk_numbers

        with tempfile.TemporaryDirectory() as tmp:
            # Valid video/audio chunks, 0-byte chunk, unrelated files.
            for name, payload in (
                ("chunk-stream0-00003.m4s", b"abc"),
                ("chunk-stream0-00001.m4s", b"a"),
                ("chunk-stream0-00002.m4s", b""),
                ("chunk-stream1-00010.m4s", b"z"),
                ("chunk-stream1-00002.m4s", b"yy"),
                ("chunk-stream1-bad.m4s", b"no"),
                ("init-stream0.m4s", b"init"),
                ("notes.txt", b"hi"),
            ):
                with open(os.path.join(tmp, name), "wb") as fh:
                    fh.write(payload)

            v_nums, a_nums = _scan_stream_chunks(tmp)
            self.assertEqual(v_nums, [1, 3])
            self.assertEqual(a_nums, [2, 10])
            self.assertEqual(v_nums, _stream_chunk_numbers(tmp, 0))
            self.assertEqual(a_nums, _stream_chunk_numbers(tmp, 1))

    def test_parallel_run_library_scan_order_force_health_and_cancel(self):
        import time

        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for idx in range(8):
                p = os.path.join(tmp, f"clip_100_20260101_{120000 + idx}")
                os.makedirs(p)
                paths.append(p)

            calls: list[tuple[str, bool]] = []

            def _fake_single(path, *, fast, force_health=None, **_kwargs):
                # Reverse sleeps so completion order differs from submission order.
                delay = 0.01 * (8 - paths.index(path))
                time.sleep(delay)
                eff_force = (not fast) if force_health is None else bool(force_health)
                calls.append((path, eff_force))
                return _dummy_clip(path)

            emitted: list[str] = []
            with (
                mock.patch.object(scan, "discover_clip_paths", return_value=(paths, 0)),
                mock.patch.object(scan, "scan_single_clip", side_effect=_fake_single),
            ):
                stats = scan.run_library_scan(
                    [tmp],
                    cache_dir=tmp,
                    health_cache={},
                    game_names_cache={},
                    fast=False,
                    force_health=False,
                    on_discovered=lambda _n: None,
                    on_clip=lambda row, _i, _t: emitted.append(row.full_path),
                    should_cancel=lambda: False,
                )

            self.assertEqual(stats.clip_count, 8)
            self.assertEqual(emitted, paths)
            self.assertTrue(all(f is False for _p, f in calls))

            # force_health=True forwards force=True.
            calls.clear()
            with (
                mock.patch.object(scan, "discover_clip_paths", return_value=(paths[:4], 0)),
                mock.patch.object(scan, "scan_single_clip", side_effect=_fake_single),
            ):
                scan.run_library_scan(
                    [tmp],
                    cache_dir=tmp,
                    health_cache={},
                    game_names_cache={},
                    fast=False,
                    force_health=True,
                    on_discovered=lambda _n: None,
                    on_clip=lambda _r, _i, _t: None,
                    should_cancel=lambda: False,
                )
            self.assertEqual(len(calls), 4)
            self.assertTrue(all(f is True for _p, f in calls))

            # should_cancel stops emission immediately.
            emitted_cancel: list[str] = []
            with (
                mock.patch.object(scan, "discover_clip_paths", return_value=(paths, 0)),
                mock.patch.object(scan, "scan_single_clip", side_effect=_fake_single),
            ):
                stats_cancel = scan.run_library_scan(
                    [tmp],
                    cache_dir=tmp,
                    health_cache={},
                    game_names_cache={},
                    fast=True,
                    on_discovered=lambda _n: None,
                    on_clip=lambda row, _i, _t: emitted_cancel.append(row.full_path),
                    should_cancel=lambda: True,
                )
            self.assertEqual(stats_cancel.clip_count, 0)
            self.assertEqual(emitted_cancel, [])

    def test_begin_preview_switch_stop_player_flag(self):
        from steempeg.ui.player.trim_and_seek import PlayerTrimSeekMixin

        class _PlayerStub:
            def __init__(self) -> None:
                self.pause = False
                self.commands: list[str] = []

            def command(self, name: str) -> None:
                self.commands.append(name)

        class _HostStub(PlayerTrimSeekMixin):
            def __init__(self) -> None:
                self.player = _PlayerStub()
                self._media_switch_gen = 0

            def _stop_timeline_markers_worker(self) -> None:
                pass

            def _clear_timeline_clip_overlays(self) -> None:
                pass

        host = _HostStub()
        host._begin_preview_switch(stop_player=False)
        self.assertEqual(host.player.commands, [])
        self.assertFalse(host.player.pause)

        host._begin_preview_switch(stop_player=True)
        self.assertEqual(host.player.commands, ["stop"])
        self.assertTrue(host.player.pause)

    def test_scan_interaction_lock_clears_refresh_spinner_without_button_click(self):
        _app()
        btn = RefreshButton()
        host = _CombinedLibraryHost()
        host.btn_refresh = btn
        host._refresh_visual_active = False
        host._clips_scan_active = True
        host._rendered_scan_active = False
        host._schedule_filter_menu_prepare = lambda: None
        host._notify_update_center_library_ready = lambda: None
        host._library_folder_changes_locked = lambda: False

        host._sync_library_scan_interaction_lock(busy=True)
        self.assertTrue(btn.is_busy())

        host._clips_scan_active = False
        host._sync_library_scan_interaction_lock(busy=False)
        self.assertFalse(btn.is_busy())

    def test_pre_qt_initial_font_families_prefers_segoe_when_installed(self):
        from steempeg.ui import design_tokens as tok

        with (
            mock.patch.object(tok, "ui_font_preference_supported", return_value=True),
            mock.patch.object(tok, "peek_saved_ui_font", return_value=tok.UI_FONT_AUTO),
            mock.patch.object(tok, "_detect_linux_segoe_ui_pre_qt", return_value=tok.FAMILY_SEGOE),
        ):
            self.assertEqual(tok._initial_font_families()[0], tok.FAMILY_SEGOE)

        with (
            mock.patch.object(tok, "ui_font_preference_supported", return_value=True),
            mock.patch.object(tok, "peek_saved_ui_font", return_value=tok.UI_FONT_AUTO),
            mock.patch.object(tok, "_detect_linux_segoe_ui_pre_qt", return_value=None),
        ):
            self.assertEqual(tok._initial_font_families()[0], tok.FAMILY_SELAWIK)

        with (
            mock.patch.object(tok, "ui_font_preference_supported", return_value=True),
            mock.patch.object(tok, "peek_saved_ui_font", return_value=tok.UI_FONT_SELAWIK),
            mock.patch.object(tok, "_detect_linux_segoe_ui_pre_qt", return_value=tok.FAMILY_SEGOE),
        ):
            self.assertEqual(tok._initial_font_families()[0], tok.FAMILY_SELAWIK)

    def test_progressive_discover_resolves_local_steam_names(self):
        from steempeg.core import games
        from steempeg.ui.library.progressive_clips_discover import (
            ProgressiveClipsDiscoverWorker,
        )

        with tempfile.TemporaryDirectory() as tmp:
            clips_dir = os.path.join(tmp, "clips")
            cache_dir = os.path.join(tmp, "cache")
            clip_path = os.path.join(clips_dir, "clip_730_20261126_222647")
            os.makedirs(clip_path)
            os.makedirs(cache_dir)

            worker = ProgressiveClipsDiscoverWorker(
                [clips_dir],
                cache_dir,
                {},
                {},
                prefer_session=False,
            )
            with mock.patch.object(
                games,
                "find_local_steam_game_name",
                side_effect=lambda aid: "Counter-Strike 2" if str(aid) == "730" else None,
            ):
                rows = worker._collect_rows()

            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].game_name.strip(), "Counter-Strike 2")
            self.assertEqual(worker.game_names_cache.get("730"), "Counter-Strike 2")

    def test_on_progressive_clips_finished_merges_names_and_schedules_steam_meta(self):
        from PySide6.QtCore import QTimer

        _app()
        host = _CombinedLibraryHost()
        saved_cache = []
        scheduled_meta = []
        host.game_names_cache = {}
        host.save_json_cache = lambda: saved_cache.append(dict(host.game_names_cache))
        host._progressive_clips_worker = types.SimpleNamespace(
            _health_cache={},
            _game_names_cache={"730": "Counter-Strike 2"},
        )
        host._ensure_clip_health_cache = lambda: None
        host._clip_health_cache = {}
        host._save_clip_health_cache = lambda: None
        host._notify_update_center_library_ready = lambda: None
        host._clips_progressive_active = True
        host._progressive_seeded_keys = set()
        host._progressive_live_keys = set()
        host._progressive_new_rows_added = False
        host.fast_sync_grid = lambda: None
        host._purge_inferior_session_siblings = lambda: None
        host._progressive_clips_post_settle = lambda: None
        host.sync_clip_card_edge_roles = lambda: None
        host._schedule_clip_duration_backfill = lambda: None
        host._start_startup_steam_meta_refresh = lambda: scheduled_meta.append("go")
        host.update_status_indicator = lambda *_a, **_kw: None

        shots: list[tuple[int, object]] = []
        with mock.patch.object(
            QTimer, "singleShot", side_effect=lambda ms, fn: shots.append((ms, fn))
        ):
            host._on_progressive_clips_finished(1)

        self.assertEqual(host.game_names_cache, {"730": "Counter-Strike 2"})
        self.assertEqual(saved_cache, [{"730": "Counter-Strike 2"}])
        meta_calls = [fn for ms, fn in shots if ms == 250 and fn == host._start_startup_steam_meta_refresh]
        self.assertEqual(len(meta_calls), 1)
        meta_calls[0]()
        self.assertEqual(scheduled_meta, ["go"])

    def test_steam_names_refresh_worker_falls_back_to_local_manifest(self):
        from steempeg.core import games
        from steempeg.ui.library.refresh_workers import SteamNamesRefreshWorker

        results: list[dict] = []
        worker = SteamNamesRefreshWorker(["730", "774171"], prefer_network=True)
        worker.finished_names.connect(results.append)
        with (
            mock.patch.object(
                games,
                "fetch_game_name",
                side_effect=lambda aid: "Muse Dash" if aid == "774171" else None,
            ),
            mock.patch.object(
                games,
                "find_local_steam_game_name",
                side_effect=lambda aid: "Counter-Strike 2" if aid == "730" else None,
            ),
        ):
            worker.run()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["names"], {"730": "Counter-Strike 2", "774171": "Muse Dash"})
        self.assertEqual(results[0]["updated"], 2)

    def test_health_recheck_finished_resets_status_to_ready(self):
        host = _CombinedLibraryHost()
        status_calls: list[tuple[str, str]] = []
        host.ui = types.SimpleNamespace(table_clips=types.SimpleNamespace(rowCount=lambda: 0))
        host._is_rendering = False
        host.set_status = lambda _msg: None
        host.update_clip_health_button = lambda: None
        host.update_status_indicator = lambda text, state: status_calls.append((text, state))
        host._save_rendered_health_cache = lambda: None
        host._save_clip_health_cache = lambda: None

        with mock.patch("steempeg.ui.library.controller.steempeg_information") as info_mock:
            host._on_health_recheck_finished({"results": {}, "counts": {}})
            self.assertEqual(info_mock.call_count, 1)
            self.assertEqual(status_calls[-1], ("Ready", "ready"))

            host._on_rendered_health_recheck_finished({"results": {}, "counts": {}, "total": 0})
            self.assertEqual(info_mock.call_count, 2)
            self.assertEqual(status_calls[-1], ("Ready", "ready"))


if __name__ == "__main__":
    unittest.main()
