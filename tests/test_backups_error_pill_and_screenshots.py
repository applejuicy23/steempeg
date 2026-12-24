"""Tests for Update Center backup deletion, Error pill clearing, and Steam screenshot lookup."""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from PySide6.QtWidgets import QApplication

from steempeg.core.steam_screenshots import (
    _VDF_CACHE,
    expected_screenshot_hints,
    find_steam_screenshot_files,
    steam_root_from_clip_path,
)
from steempeg.render.queue import JobStatus, RenderJob, RenderJobSettings, RenderQueue
from steempeg.services.release_catalog import (
    backup_folder_size_bytes,
    delete_local_backup,
    find_local_backups,
)
from steempeg.ui.render_controller import RenderMixin
from steempeg.ui.update_center import UpdateCenterDialog


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class LocalBackupManagementTests(unittest.TestCase):
    def test_find_backups_supports_hotfix_suffix_and_sorts_desc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "old_version_v62"))
            os.makedirs(os.path.join(tmp, "old_version_v63"))
            os.makedirs(os.path.join(tmp, "old_version_v63f"))
            os.makedirs(os.path.join(tmp, "rendered_videos"))
            os.makedirs(os.path.join(tmp, "not_a_backup"))

            backups = find_local_backups(tmp)
            self.assertEqual([b.version_str for b in backups], ["63f", "63", "62"])

    def test_delete_local_backup_removes_valid_and_rejects_unsafe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            valid_dir = os.path.join(tmp, "old_version_v63")
            os.makedirs(valid_dir)
            payload = os.path.join(valid_dir, "data.bin")
            with open(payload, "wb") as handle:
                handle.write(b"x" * 2048)

            self.assertEqual(backup_folder_size_bytes(valid_dir), 2048)
            backups = find_local_backups(tmp)
            self.assertEqual(len(backups), 1)

            non_backup = os.path.join(tmp, "rendered_videos")
            os.makedirs(non_backup)
            ok, _err = delete_local_backup(
                mock.Mock(path=non_backup, folder_name="rendered_videos", version_str="1"),
                tmp,
            )
            self.assertFalse(ok)
            self.assertTrue(os.path.isdir(non_backup))

            outside_dir = os.path.join(outside, "old_version_v60")
            os.makedirs(outside_dir)
            ok, _err = delete_local_backup(
                mock.Mock(path=outside_dir, folder_name="old_version_v60", version_str="60"),
                tmp,
            )
            self.assertFalse(ok)
            self.assertTrue(os.path.isdir(outside_dir))

            ok, err = delete_local_backup(backups[0], tmp)
            self.assertTrue(ok, err)
            self.assertFalse(os.path.exists(valid_dir))

    def test_update_center_delete_button_lifecycle(self) -> None:
        _ensure_qapp()
        with tempfile.TemporaryDirectory() as tmp:
            b1 = os.path.join(tmp, "old_version_v62")
            b2 = os.path.join(tmp, "old_version_v63")
            os.makedirs(b1)
            os.makedirs(b2)
            backups = find_local_backups(tmp)

            dlg = UpdateCenterDialog(
                local_backups=backups,
                defer_fetch=True,
                install_root=tmp,
            )
            self.addCleanup(dlg.close)
            self.assertTrue(dlg._btn_delete_backup.isEnabled())
            self.assertFalse(dlg._btn_delete_backup.isHidden())
            self.assertEqual(dlg._btn_delete_backup.text(), "")
            self.assertIsNotNone(dlg._backup_combo)

            with mock.patch("steempeg.ui.update_center.steempeg_question", return_value=True):
                dlg._on_delete_backup_clicked()
            self.assertFalse(os.path.exists(b2))
            self.assertTrue(os.path.exists(b1))
            self.assertIsNone(dlg._backup_combo)
            self.assertEqual(dlg._backup_version_label.text(), "v62")
            self.assertTrue(dlg._btn_delete_backup.isEnabled())
            self.assertFalse(dlg._btn_delete_backup.isHidden())

            with mock.patch("steempeg.ui.update_center.steempeg_question", return_value=True):
                dlg._on_delete_backup_clicked()
            self.assertFalse(os.path.exists(b1))
            self.assertEqual(dlg._backup_version_label.text(), "No local backup")
            self.assertFalse(dlg._btn_delete_backup.isEnabled())
            self.assertTrue(dlg._btn_delete_backup.isHidden())
            self.assertFalse(dlg._btn_restore.isEnabled())


class _ErrorHost(RenderMixin):
    def __init__(self) -> None:
        self.render_queue = RenderQueue()
        self.ui = mock.Mock()
        self.render_thread = None
        self._queue_batch_active = False
        self._is_rendering = True
        self._encode_paused = False
        self._active_render_job = RenderJob(
            clip_path="C:/clips/clip_730_20261222_120000",
            game_name="Game",
            clip_date="",
            clip_time="",
            game_icon_path="",
            settings=RenderJobSettings(),
        )
        self._error_plaque_clip_path = None
        self._completed_plaque_clip_path = None
        self._workspace_session = None
        self.badge_calls = 0
        self.status_calls: list[tuple[str, str]] = []
        self.dialog_saw_error_latch: list[str | None] = []

    def _sync_queue_job_render_status(self, *_args, **_kwargs) -> None:
        pass

    def refresh_render_queue_panel(self) -> None:
        pass

    def update_playback_badge(self) -> None:
        self.badge_calls += 1

    def _persist_render_queue_async(self) -> None:
        pass

    def _restore_render_performance_prefs(self) -> None:
        pass

    def _set_desktop_pause_label(self, _label: str) -> None:
        pass

    def _repaint_render_status_frame(self) -> None:
        pass

    def update_status_indicator(self, text: str, state: str, *_args, **_kwargs) -> None:
        self.status_calls.append((text, state))

    def _notify_render_outcome(self, **_kwargs) -> None:
        pass

    def _show_steempeg_render_error_dialog(self, _msg: str) -> None:
        self.dialog_saw_error_latch.append(self._error_plaque_clip_path)

    def update_final_setup(self) -> None:
        pass

    def _sync_start_render_enabled(self) -> None:
        pass


class ErrorPillClearTests(unittest.TestCase):
    def test_single_render_error_clears_plaque_after_dialog_closes(self) -> None:
        host = _ErrorHost()
        with mock.patch("steempeg.ui.render_controller.set_settings_panel_locked"):
            host.on_render_finished(False, "FFmpeg exited with code 1", "")
        self.assertEqual(
            host.dialog_saw_error_latch,
            ["C:/clips/clip_730_20261222_120000"],
        )
        self.assertIsNone(host._error_plaque_clip_path)
        self.assertGreaterEqual(host.badge_calls, 3)
        self.assertEqual(host.status_calls[-1], ("Ready", "ready"))


class SteamScreenshotLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        _VDF_CACHE.clear()

    def tearDown(self) -> None:
        _VDF_CACHE.clear()

    def test_steam_root_from_clip_path(self) -> None:
        p = os.path.join(
            "D:" + os.sep if os.name == "nt" else "/home/deck/.local/share",
            "Steam",
            "userdata",
            "1077964895",
            "gamerecordings",
            "clips",
            "clip_3513350_20261222_120000",
        )
        root = steam_root_from_clip_path(p)
        self.assertIsNotNone(root)
        self.assertTrue(root.endswith("Steam"))

    def test_vdf_timeline_match_and_utc_creation_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as steam_root:
            steam_id = "1077964895"
            app_id = "3513350"
            shots_dir = Path(steam_root) / "userdata" / steam_id / "760" / "remote" / app_id / "screenshots"
            shots_dir.mkdir(parents=True)
            clip_dir = (
                Path(steam_root)
                / "userdata"
                / steam_id
                / "gamerecordings"
                / "clips"
                / "clip_3513350_20261222_190000"
            )
            clip_dir.mkdir(parents=True)

            # Intentionally unusual filename timestamp that would fail naive filename matching.
            shot_file = shots_dir / "20261222220800_1.jpg"
            shot_file.write_bytes(b"\xff\xd8\xff\xd9")

            vdf_path = Path(steam_root) / "userdata" / steam_id / "760" / "screenshots.vdf"
            creation_dt = datetime(2026, 12, 22, 19, 8, 0, tzinfo=timezone.utc)
            vdf_path.write_text(
                '"Screenshots"\n'
                "{\n"
                f'    "{app_id}"\n'
                "    {\n"
                '        "0"\n'
                "        {\n"
                f'            "filename" "{app_id}/screenshots/20261222220800_1.jpg"\n'
                '            "timelineid" "timeline_3513350_20261222_190000"\n'
                '            "timelinetime" "480200"\n'
                f'            "creation" "{int(creation_dt.timestamp())}"\n'
                "        }\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )

            # 1) Exact timeline_id + timelinetime match
            found = find_steam_screenshot_files(
                steam_id=steam_id,
                app_id=app_id,
                clip_path=str(clip_dir),
                raw_time_ms=480000.0,
                timeline_id="timeline_3513350_20261222_190000",
            )
            self.assertEqual(found, [str(shot_file)])

            # 2) UTC creation fallback (no timeline_id supplied)
            json_start = datetime(2026, 12, 22, 19, 0, 0, tzinfo=timezone.utc)
            found_epoch = find_steam_screenshot_files(
                steam_id=steam_id,
                app_id=app_id,
                clip_path=str(clip_dir),
                json_start_utc=json_start,
                raw_time_ms=480000.0,
            )
            self.assertEqual(found_epoch, [str(shot_file)])

    def test_expected_screenshot_hints_uses_real_timestamp(self) -> None:
        json_start = datetime(2026, 12, 22, 19, 0, 0, tzinfo=timezone.utc)
        hints = expected_screenshot_hints(
            json_start_utc=json_start,
            raw_time_ms=120_000.0,
        )
        self.assertTrue(hints)
        self.assertNotIn("20260711", hints[0])
        self.assertTrue(hints[0].endswith("_1.jpg"))


if __name__ == "__main__":
    unittest.main()
