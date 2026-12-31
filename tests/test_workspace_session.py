import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QEvent, QObject, QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QListWidget, QListWidgetItem, QWidget

from steempeg.render.queue import JobStatus, RenderJob, RenderJobSettings, load_queue_from_file
from steempeg.render.queue import save_queue_to_file
from steempeg.ui.settings_prefs import KEY_STARTUP_LIBRARY_SCAN, SCAN_CACHE
from steempeg.ui.workspace_session import RESTORE_WORKSPACE, WorkspaceSession
from steempeg.ui.workspace_session import restore_workspace_enabled


class SessionHost(QObject):
    def __init__(self, directory):
        super().__init__()
        self.cache_dir = directory
        self.ui = SimpleNamespace()
        self.queue_path = str(Path(directory) / "queue.json")
        self.render_queue = load_queue_from_file(self.queue_path)
        self.settings = {}
        self._clip_session_memory = {}
        self._startup_library_scan_active = True
        self.grid_clips = QListWidget()
        self.grid_clips.resize(190, 150)
        for i in range(40):
            item = QListWidgetItem(f"Clip {i}")
            item.setData(Qt.ItemDataRole.UserRole, f"clip-{i}")
            self.grid_clips.addItem(item)
        self.grid_clips.show()
        QApplication.processEvents()

    def _flush_clip_session_state(self):
        pass

    def load_user_settings(self):
        return self.settings

    def _persist_render_queue(self):
        save_queue_to_file(self.queue_path, self.render_queue)
        return True

    def refresh_render_queue_panel(self, **kwargs):
        pass

    def _ensure_startup_queue_open(self):
        pass

    def open_library_panel(self, panel):
        self._library_panel_mode = panel

    def _capture_preview_seek_sec(self):
        return 42.5

    def _library_has_clip_row(self, path):
        return path == "clip-6"

    _is_valid_clip_path = _library_has_clip_row

    def open_source_clip(self, path, *, seek_sec):
        self._preview_clip_path = path
        self.restored_seek = seek_sec


class WorkspaceSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = tmp.name

    def _host(self):
        host = SessionHost(self.directory)
        self.addCleanup(host.grid_clips.close)
        return host

    def test_only_skip_is_enabled_by_default_and_each_mode_accepts_an_override(self):
        for mode in ("progressive", "quick", "full", SCAN_CACHE):
            with self.subTest(mode=mode):
                settings = {KEY_STARTUP_LIBRARY_SCAN: mode}
                self.assertEqual(restore_workspace_enabled(settings), mode == SCAN_CACHE)
                settings[RESTORE_WORKSPACE] = False
                self.assertFalse(restore_workspace_enabled(settings))
                settings[RESTORE_WORKSPACE] = True
                self.assertTrue(restore_workspace_enabled(settings))

    def test_advanced_checkbox_follows_startup_default_until_explicitly_changed(self):
        from steempeg.ui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(app=None, prepared_settings={"restore_workspace_session": True})
        self.addCleanup(dialog.close)
        dialog.finish_preparation()
        checkbox = dialog._chk_workspace_session
        advanced = next(page for name, page, _ in dialog._settings_pages if name == "Advanced")
        self.assertTrue(advanced.isAncestorOf(checkbox))
        self.assertFalse(checkbox.isChecked())
        startup = dialog._combo_startup_scan
        startup.setCurrentIndex(startup.findData(SCAN_CACHE))
        self.assertTrue(checkbox.isChecked())
        self.assertIsNone(dialog._workspace_session_override)
        checkbox.click()
        self.assertFalse(checkbox.isChecked())
        self.assertIs(dialog._workspace_session_override, False)
        startup.setCurrentIndex(startup.findData("quick"))
        startup.setCurrentIndex(startup.findData(SCAN_CACHE))
        self.assertFalse(checkbox.isChecked())

    def test_drafts_seek_and_scroll_restore_after_library_is_ready(self):
        first = self._host()
        first._clip_session_memory = {
            "clip-6": {"trim_ranges": [{"id": "a"}, {"id": "b"}], "trim_sequence": ["a", "b"]},
            "clip-7": {"trim_start_ms": 500, "trim_end_ms": 1500},
        }
        first._preview_clip_path = "clip-6"
        first._library_panel_mode = "clips"
        first.grid_clips.verticalScrollBar().setValue(12)
        writer = WorkspaceSession(first, {RESTORE_WORKSPACE: True})
        writer.save(manual=True)
        first._clip_session_memory["clip-7"]["trim_end_ms"] = 2000
        writer.close()

        fresh = self._host()
        reader = WorkspaceSession(fresh, {KEY_STARTUP_LIBRARY_SCAN: "quick", RESTORE_WORKSPACE: True})
        self.addCleanup(reader.close)
        reader._restore_when_ready()
        self.assertIsNotNone(reader.pending)
        self.assertFalse(hasattr(fresh, "restored_seek"))
        fresh._startup_library_scan_active = False
        reader._restore_when_ready()
        self.assertEqual(fresh._clip_session_memory, first._clip_session_memory)
        self.assertEqual(fresh._preview_clip_path, "clip-6")
        self.assertEqual(fresh.restored_seek, 42.5)
        self.assertEqual(fresh.grid_clips.verticalScrollBar().value(), 12)
        self.assertEqual(reader._read("manual")["drafts"]["clip-7"]["trim_end_ms"], 1500)

    def test_interrupted_standalone_render_recovers_once(self):
        first = self._host()
        active = RenderJob(
            clip_path="clip-6", game_name="Game", clip_date="", clip_time="",
            game_icon_path="", settings=RenderJobSettings(),
        )
        active.status = JobStatus.RENDERING
        active.settings.trim_ranges = [{"id": "a", "start_ms": 200, "end_ms": 3000}]
        first._active_render_job = active
        first._last_render_progress_text = "Rendering (50.0%)"
        first._is_rendering = True
        writer = WorkspaceSession(first, {KEY_STARTUP_LIBRARY_SCAN: SCAN_CACHE})
        writer.close()

        for _ in range(2):
            fresh = self._host()
            reader = WorkspaceSession(fresh, {KEY_STARTUP_LIBRARY_SCAN: SCAN_CACHE})
            reader.close()
            self.assertEqual(len(fresh.render_queue), 1)
            recovered = fresh.render_queue.get(active.id)
            self.assertEqual(recovered.status, JobStatus.QUEUED)
            self.assertEqual(recovered.settings.trim_ranges, active.settings.trim_ranges)
            self.assertIn("50.0%", recovered.error_message)

    def test_toggle_hides_controls_and_stops_saving_until_reenabled(self):
        host = self._host()
        title = QWidget()
        self.addCleanup(title.close)
        title.workspace_actions = QHBoxLayout(title)
        host.ui.title_bar = title
        session = WorkspaceSession(host, host.settings)
        self.addCleanup(session.close)
        self.assertFalse(session.timer.isActive())
        self.assertTrue(session.save_button.isHidden())
        self.assertTrue(session._title_widgets[0].isHidden())
        self.assertFalse(session.save_button.icon().isNull())
        session.save_button.click()
        session.save(manual=True)
        self.assertIsNone(session.popup)
        self.assertIsNone(session._read("manual"))

        host.settings[RESTORE_WORKSPACE] = True
        session.refresh_settings()
        self.assertTrue(session.timer.isActive())
        self.assertFalse(session.save_button.isHidden())
        session.save_button.click()
        self.assertIsNone(session._read("manual"))
        popup = session.popup
        self.assertIsNotNone(popup)
        self.addCleanup(popup.close)
        self.assertEqual(title.workspace_actions.count(), 1)
        self.assertFalse(popup._rows["auto"][1].isEnabled())
        self.assertFalse(popup._rows["manual"][1].isEnabled())
        popup.save_now.click()
        self.qt.processEvents()
        self.assertIsNotNone(session._read("manual"))
        self.assertIsNotNone(session._read("auto"))
        self.assertIn("Saved manually", session.save_button.accessibleDescription())
        self.assertLessEqual(popup._scroll.widget().width(), popup._scroll.viewport().width())
        self.assertTrue(popup._rows["manual"][1].isEnabled())
        with (
            patch("steempeg.ui.message_dialog.steempeg_question", return_value=True),
            patch.object(session, "_restore") as restore,
        ):
            popup._rows["manual"][1].click()
        restore.assert_called_once_with(session._read("manual"), startup=False)
        self.assertIsNone(session.popup)

        session.save_button.click()
        host.settings[RESTORE_WORKSPACE] = False
        session.refresh_settings()
        self.assertIsNone(session.popup)
        self.assertFalse(session.timer.isActive())
        self.assertTrue(session.save_button.isHidden())
        self.assertTrue(session._title_widgets[0].isHidden())

    def test_session_icon_matches_title_bar_buttons_and_shows_status_on_enter(self):
        from steempeg.ui.window_chrome import SteempegTitleBar

        host = self._host()
        window = QWidget()
        self.addCleanup(window.close)
        title = SteempegTitleBar(window, title="Steempeg")
        host.ui.title_bar = title
        session = WorkspaceSession(host, {RESTORE_WORKSPACE: True})
        self.addCleanup(session.close)
        from PySide6.QtCore import QSize

        save = session.save_button
        for button in (title.btn_about_info, title.btn_title_settings):
            self.assertEqual(save.size(), button.size())
        self.assertEqual(save.iconSize(), QSize(14, 14))
        self.assertEqual(title.workspace_actions.spacing(), 6)
        self.assertEqual(title.workspace_actions.count(), 1)
        scale_badge = getattr(title, "_scale_badge", None)
        if scale_badge is not None:
            parent_layout = title.workspace_actions.parent()
            idx_ws = -1
            idx_scale = -1
            for i in range(parent_layout.count()):
                item = parent_layout.itemAt(i)
                if item.layout() is title.workspace_actions:
                    idx_ws = i
                elif item.widget() is scale_badge:
                    idx_scale = i
            self.assertGreaterEqual(idx_ws, 0)
            self.assertGreater(idx_scale, idx_ws)
        session.save()
        with (
            patch("steempeg.ui.window_chrome.QToolTip.showText") as show,
            patch("steempeg.ui.window_chrome.QToolTip.hideText") as hide,
            patch("steempeg.ui.window_chrome.QToolTip.text", return_value=session.status_message),
        ):
            self.qt.sendEvent(save, QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10)))
            show.assert_called_once()
            self.assertIn("Autosaved at", show.call_args.args[1])
            self.assertIsNone(session.popup)
            self.qt.sendEvent(save, QEvent(QEvent.Type.Leave))
            hide.assert_called_once()

    def test_capture_flushes_rendered_preview_and_restore_applies_live_draft(self):
        rendered = Path(self.directory) / "clip_730_rendered.mp4"
        rendered.write_bytes(b"mp4")
        host = self._host()
        flushed = []
        applied = []
        populated = []
        finalized = []
        sought = []

        host._rendered_media_path = str(rendered)
        host._preview_clip_path = str(rendered)
        host._flush_clip_session_state = lambda: flushed.append(True)
        host._rendered_export_is_current = lambda p: os.path.normpath(p) == os.path.normpath(str(rendered))
        host._session_state_for_clip = lambda p: dict(host._clip_session_memory.get(p, {}))
        host._apply_clip_session_state = lambda d, **kw: applied.append((dict(d), kw))
        host._schedule_quality_populate_after_open = lambda p, d, **kw: populated.append((p, dict(d), kw))
        host.update_final_setup = lambda: finalized.append(True)
        host._safe_mpv_seek = lambda pos: sought.append(pos)
        host._clip_session_memory = {
            str(rendered): {
                "is_trim_mode": True,
                "trim_start_ms": 1000,
                "trim_end_ms": 5000,
                "render_settings": {"quality_text": "720p"},
            }
        }

        session = WorkspaceSession(host, {RESTORE_WORKSPACE: True})
        self.addCleanup(session.close)
        session.save(manual=True)
        self.assertEqual(flushed, [True])

        # Simulate user changing trim after saving, then restoring manual save.
        host._clip_session_memory[str(rendered)]["is_trim_mode"] = False
        snap = session._read("manual")
        session._restore(snap, startup=False)

        self.assertEqual(len(applied), 1)
        self.assertTrue(applied[0][0]["is_trim_mode"])
        self.assertEqual(applied[0][1], {"silent": True})
        self.assertEqual(len(populated), 1)
        self.assertEqual(populated[0][2], {"preserve_ui_selection": False})
        self.assertEqual(finalized, [True])
        self.assertEqual(sought, [42.5])

    def test_restore_already_open_clip_disables_preserve_ui_selection(self):
        host = self._host()
        populated = []
        applied = []
        finalized = []
        sought = []

        host._preview_clip_path = "clip-6"
        host._is_clip_actively_previewing = lambda p: p == "clip-6"
        host._session_state_for_clip = lambda p: dict(host._clip_session_memory.get(p, {}))
        host._apply_clip_session_state = lambda d: applied.append(dict(d))
        host._schedule_quality_populate_after_open = lambda p, d, **kw: populated.append((p, dict(d), kw))
        host.update_final_setup = lambda: finalized.append(True)
        host._safe_mpv_seek = lambda pos: sought.append(pos)
        host._clip_session_memory = {
            "clip-6": {"is_trim_mode": True, "trim_start_ms": 100, "trim_end_ms": 900}
        }

        session = WorkspaceSession(host, {RESTORE_WORKSPACE: True})
        self.addCleanup(session.close)
        session.save(manual=True)

        snap = session._read("manual")
        session._restore(snap, startup=False)
        self.assertEqual(len(applied), 1)
        self.assertEqual(len(populated), 1)
        self.assertEqual(populated[0][2], {"preserve_ui_selection": False})
        self.assertEqual(finalized, [True])
        self.assertEqual(sought, [42.5])

    def test_manual_save_and_restore_reverts_queue_and_clears_stale_selection(self):
        clip = Path(self.directory) / "clip_730_20260101_120000"
        clip.mkdir()
        host = self._host()
        refreshes = []
        host.refresh_render_queue_panel = lambda **kw: refreshes.append(kw)
        saved_job = RenderJob(
            clip_path=str(clip),
            game_name="CS2",
            clip_date="",
            clip_time="",
            game_icon_path="",
            settings=RenderJobSettings(),
        )
        host.render_queue.add(saved_job)
        host._selected_queue_job_id = saved_job.id

        session = WorkspaceSession(host, {RESTORE_WORKSPACE: True})
        self.addCleanup(session.close)
        session.save(manual=True)

        # Mutate queue & selection after manual save.
        extra_job = RenderJob(
            clip_path=str(clip),
            game_name="CS2 Extra",
            clip_date="",
            clip_time="",
            game_icon_path="",
            settings=RenderJobSettings(),
        )
        host.render_queue.clear()
        host.render_queue.add(extra_job)
        host._selected_queue_job_id = extra_job.id

        snap = session._read("manual")
        snap["queue_selection"] = "missing-job-id"
        session._restore(snap, startup=False)

        self.assertEqual([j.id for j in host.render_queue._jobs], [saved_job.id])
        self.assertIsNone(host._selected_queue_job_id)
        self.assertTrue(refreshes)

    def test_settings_pro_action_buttons_use_spaced_button_class(self):
        from steempeg.ui.settings_constants import _ProActionButton
        from steempeg.ui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(app=None, prepared_settings={})
        self.addCleanup(dialog.close)
        dialog.finish_preparation()
        btn_get = dialog.findChild(_ProActionButton, "ProPromoGetBtn")
        btn_off = dialog.findChild(_ProActionButton, "ProPromoOffBtn")
        self.assertIsNotNone(btn_get)
        self.assertIsNotNone(btn_off)
        self.assertGreaterEqual(btn_get._GAP, 7)
        self.assertGreaterEqual(btn_off._GAP, 7)
        self.assertEqual(btn_get.text(), "Get it now for free")
        self.assertEqual(btn_off.text(), "Turn off PRO")
