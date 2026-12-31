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

    def test_context_job_stays_on_queue_while_queue_is_active_even_with_diversion(self):
        host_selected = _FakeRenderHost(active=True, diversion=True, selected_id="job-b")
        self.assertIs(host_selected._desktop_render_settings_context_job(), host_selected.job_b)
        host_head = _FakeRenderHost(active=True, diversion=True, selected_id=None)
        self.assertIs(host_head._desktop_render_settings_context_job(), host_head.job_a)
        host_left = _FakeRenderHost(active=False, diversion=True, selected_id=None)
        self.assertIsNone(host_left._desktop_render_settings_context_job())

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

    def test_update_final_setup_refreshes_status_strip_after_queue_job_sync(self):
        from steempeg.ui.render_control.quality_and_target import RenderQualityTargetMixin

        strip_job = SimpleNamespace(id="job-a", game_name="CS2", settings=None, duration_label="10s")

        class _SetupHost(RenderQualityTargetMixin):
            pass

        host = _SetupHost()
        host._bulk_settings_apply = False
        host._is_rendering = False
        host._desktop_queue_settings_duration = 10.0
        host._current_source_video_codec = ""
        host._current_source_audio_codec = ""
        host._desktop_queue_settings_job = lambda: strip_job
        host._revalidate_active_custom_preset = lambda: None
        host._sync_start_render_icon = lambda: None
        host._render_settings_clip_path = lambda: "clip_a"
        host._player_has_open_clip = lambda: True
        host._status_strip_context_job = lambda: strip_job
        host._current_preview_clip_path = lambda: "clip_a"
        host._is_rendered_export_path = lambda _p: False
        host._sync_start_render_enabled = lambda **_kw: None
        host.update_status_indicator = lambda *_a, **_kw: None
        host._resolved_fps_from_ui = lambda: 60
        host._video_mbps_for_size_estimate = lambda *_a, **_kw: 16.0
        host._audio_kbps_from_ui = lambda: 192
        host._format_size_mb = lambda mb: f"{mb:.1f} MB"
        host._queue_is_active = lambda: True
        host._sync_active_queue_job_from_ui = lambda: True
        host.refresh_render_queue_panel = MagicMock()
        host._apply_status_strip_summary = MagicMock()
        host.bottom_text_label = SimpleNamespace()
        host.ui = SimpleNamespace(
            combo_quality=SimpleNamespace(currentText=lambda: "1080p (Good Quality)"),
            combo_fps=SimpleNamespace(currentText=lambda: "60 FPS"),
            combo_bitrate=SimpleNamespace(currentText=lambda: "High - 16 Mbps"),
            combo_codec=SimpleNamespace(currentText=lambda: "H.265 (HEVC)"),
            combo_encoder=SimpleNamespace(currentText=lambda: "CPU (Software)"),
            combo_encode_speed=SimpleNamespace(currentText=lambda: "Balanced"),
            check_audio_only=SimpleNamespace(isChecked=lambda: False),
            check_mute_audio=SimpleNamespace(isChecked=lambda: False),
            combo_audio_format=SimpleNamespace(currentText=lambda: "AAC"),
            combo_audio_bitrate=SimpleNamespace(currentText=lambda: "192 kbps"),
            combo_container=SimpleNamespace(currentText=lambda: "MP4"),
            input_filename=SimpleNamespace(text=lambda: "out"),
        )
        host.current_orig_fps = 60
        host.current_orig_height = 1080
        host.current_orig_bitrate = 20.0
        host.current_orig_audio_bitrate = 192
        host.current_clip_duration_sec = 10.0

        with (
            patch("steempeg.ui.render_control.quality_and_target.pro_summary_tags", return_value=[]),
            patch("steempeg.ui.render_control.quality_and_target.resolve_job_game_icon_path", return_value=""),
            patch("steempeg.ui.render_control.quality_and_target.is_valid_output_combo", return_value=True),
        ):
            host.update_final_setup()

        host.refresh_render_queue_panel.assert_called_once_with(sync_splitter=False)
        self.assertEqual(host._apply_status_strip_summary.call_count, 2)
        host._apply_status_strip_summary.assert_called_with(strip_job)


if __name__ == "__main__":
    unittest.main()
