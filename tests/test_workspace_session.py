import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QObject, Qt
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

    def test_opt_out_is_available_except_in_skip(self):
        for mode in ("progressive", "quick", "full", SCAN_CACHE):
            with self.subTest(mode=mode):
                settings = {KEY_STARTUP_LIBRARY_SCAN: mode}
                self.assertTrue(restore_workspace_enabled(settings))
                settings[RESTORE_WORKSPACE] = False
                self.assertEqual(restore_workspace_enabled(settings), mode == SCAN_CACHE)

    def test_drafts_seek_and_scroll_restore_after_library_is_ready(self):
        first = self._host()
        first._clip_session_memory = {
            "clip-6": {"trim_ranges": [{"id": "a"}, {"id": "b"}], "trim_sequence": ["a", "b"]},
            "clip-7": {"trim_start_ms": 500, "trim_end_ms": 1500},
        }
        first._preview_clip_path = "clip-6"
        first._library_panel_mode = "clips"
        first.grid_clips.verticalScrollBar().setValue(12)
        writer = WorkspaceSession(first, {})
        writer.save(manual=True)
        first._clip_session_memory["clip-7"]["trim_end_ms"] = 2000
        writer.close()

        fresh = self._host()
        reader = WorkspaceSession(fresh, {KEY_STARTUP_LIBRARY_SCAN: "quick"})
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
        writer = WorkspaceSession(first, {})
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

    def test_title_bar_save_works_when_autosave_is_off(self):
        host = self._host()
        title = QWidget()
        self.addCleanup(title.close)
        title.workspace_actions = QHBoxLayout(title)
        host.ui.title_bar = title
        session = WorkspaceSession(host, {RESTORE_WORKSPACE: False})
        self.addCleanup(session.close)
        self.assertFalse(session.timer.isActive())
        layout = title.workspace_actions
        layout.itemAt(0).widget().click()
        self.assertIsNotNone(session._read("manual"))
        self.assertIsNone(session._read("auto"))
        self.assertIn("Saved manually", layout.itemAt(1).widget().toolTip())
