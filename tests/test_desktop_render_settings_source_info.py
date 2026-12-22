"""Regression tests for Render Settings context selection and Source Info freshness."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from steempeg.ui.desktop_render_settings import toggle_desktop_render_settings
from steempeg.ui.render_controller import RenderMixin


class _FakeQueue:
    def __init__(self, jobs: dict[str, object]):
        self._jobs = jobs
        self.jobs = list(jobs.values())

    def get(self, job_id: str):
        return self._jobs.get(job_id)

    def next_queued(self):
        return self.jobs[0] if self.jobs else None


class _FakeRenderHost(RenderMixin):
    def __init__(self, *, active: bool = False, diversion: bool = False, selected_id=None):
        self._active = active
        self._queue_library_preview_diversion = diversion
        self._selected_queue_job_id = selected_id
        self.job_a = SimpleNamespace(id="job-a", clip_path="clip_a")
        self.job_b = SimpleNamespace(id="job-b", clip_path="clip_b")
        self.render_queue = _FakeQueue({"job-a": self.job_a, "job-b": self.job_b})
        self.ui = SimpleNamespace()

    def _queue_is_active(self) -> bool:
        return self._active

    def _dash_ready_queue_job(self):
        return self.job_a if self._active else None


class DesktopRenderSettingsSourceInfoTests(unittest.TestCase):
    def test_context_job_is_none_when_queue_inactive(self):
        host = _FakeRenderHost(active=False, selected_id="job-b")
        self.assertIsNone(host._desktop_render_settings_context_job())

    def test_context_job_is_none_during_library_preview_diversion(self):
        host = _FakeRenderHost(active=True, diversion=True, selected_id="job-b")
        self.assertIsNone(host._desktop_render_settings_context_job())

    def test_context_job_prefers_selected_queue_job_over_ready_head(self):
        host = _FakeRenderHost(active=True, diversion=False, selected_id="job-b")
        self.assertIs(host._desktop_render_settings_context_job(), host.job_b)

    def test_context_job_falls_back_to_status_strip_job(self):
        host = _FakeRenderHost(active=True, diversion=False, selected_id=None)
        self.assertIs(host._desktop_render_settings_context_job(), host.job_a)

    def test_panel_visible_when_settings_tabs_visible_even_if_combo_hidden(self):
        host = _FakeRenderHost()
        host.ui.settings_tabs = SimpleNamespace(isVisible=lambda: True)
        host.ui.combo_quality = SimpleNamespace(isVisible=lambda: False)
        self.assertTrue(host._is_render_settings_panel_visible())

    def test_panel_not_visible_when_tabs_and_combo_hidden(self):
        host = _FakeRenderHost()
        host.ui.settings_tabs = SimpleNamespace(isVisible=lambda: False)
        host.ui.combo_quality = SimpleNamespace(isVisible=lambda: False)
        self.assertFalse(host._is_render_settings_panel_visible())

    def test_toggle_flushes_pending_render_settings_when_no_context_job(self):
        app = SimpleNamespace(
            _portable_shell=False,
            _desktop_render_settings_dlg=None,
            _clips_scan_active=False,
            ui=SimpleNamespace(),
            _desktop_render_settings_context_job=MagicMock(return_value=None),
            _status_strip_context_job=MagicMock(return_value=SimpleNamespace(id="stale")),
            _prepare_pending_render_settings=MagicMock(),
            _begin_desktop_queue_settings=MagicMock(),
            update_final_setup=MagicMock(),
        )
        fake_dlg = MagicMock()
        with (
            patch(
                "steempeg.ui.desktop_render_settings.DesktopRenderSettingsDialog",
                return_value=fake_dlg,
            ) as dlg_cls,
            patch("steempeg.ui.desktop_render_settings.QTimer.singleShot"),
        ):
            toggle_desktop_render_settings(app)

        app._prepare_pending_render_settings.assert_called_once_with()
        app._begin_desktop_queue_settings.assert_not_called()
        dlg_cls.assert_called_once_with(app, parent=app.ui, queue_job_id=None)

    def test_toggle_opens_selected_context_job(self):
        selected_job = SimpleNamespace(id="job-b")
        app = SimpleNamespace(
            _portable_shell=False,
            _desktop_render_settings_dlg=None,
            _clips_scan_active=False,
            ui=SimpleNamespace(),
            _desktop_render_settings_context_job=MagicMock(return_value=selected_job),
            _status_strip_context_job=MagicMock(return_value=SimpleNamespace(id="job-a")),
            _prepare_pending_render_settings=MagicMock(),
            _begin_desktop_queue_settings=MagicMock(),
            update_final_setup=MagicMock(),
        )
        fake_dlg = MagicMock()
        with (
            patch(
                "steempeg.ui.desktop_render_settings.DesktopRenderSettingsDialog",
                return_value=fake_dlg,
            ) as dlg_cls,
            patch("steempeg.ui.desktop_render_settings.QTimer.singleShot"),
        ):
            toggle_desktop_render_settings(app)

        app._begin_desktop_queue_settings.assert_called_once_with(selected_job)
        app._prepare_pending_render_settings.assert_not_called()
        dlg_cls.assert_called_once_with(app, parent=app.ui, queue_job_id="job-b")


if __name__ == "__main__":
    unittest.main()
