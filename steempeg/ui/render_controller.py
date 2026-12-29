"""Rendering controls and the export pipeline, mixed into the main application.

These methods drive the render tab: probing clip media, building quality and
bitrate options, validating custom input, running the export thread and reporting
results. They run on the application instance and reach its widgets and state
through self.
"""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import json
import logging
import math
import os
import re
import sys
import time
from datetime import timedelta
from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QFontMetrics, QIcon, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from steempeg.core import capabilities
from steempeg.core.games import game_icon_cache_path
from steempeg.infra.paths import format_display_path, is_frozen_build
from steempeg.infra.render_priority import load_render_priority
from steempeg.ui.design_tokens import ACCENT_PRIMARY
from steempeg.ui.cq_size_estimator import cq_size_text
from steempeg.render.quality_presets import (
    is_direct_copy_text,
    is_original_reencode_text,
    original_quality_label,
    original_reencode_label,
)
from steempeg.ui.render_pro_controls import (
    pro_summary_tags,
    sync_bitrate_lock as sync_pro_bitrate_lock,
)
from steempeg.core.dash import discovery, health, mpd, repair
from steempeg.core.rendered_media import resolve_ffmpeg_exe
from steempeg.infra.paths import (
    get_resource_path,
    open_path_with_default_app,
    open_text_file,
)
from steempeg.ui.icon_assets import (
    LOADING_WAVE_PHASE_STEP,
    LOADING_WAVE_TICK_MS,
    UPDATE_ARROWS_DEG_PER_TICK,
    UPDATE_ARROWS_TICK_MS,
    canceled_badge_icon,
    render_status_circle_frame,
    completed_badge_icon,
    encoder_combo_icon,
    error_badge_icon,
    loading_wave_frame,
    paused_badge_icon,
    rendering_badge_icon,
    update_arrows_spin_frame,
)
from steempeg.render import bitrate
from steempeg.render.output_formats import (
    AUDIO_FORMATS,
    CONTAINERS,
    KNOWN_OUTPUT_EXTENSIONS,
    OUTPUT_PRESETS,
    VIDEO_CODEC_ITEMS,
    audio_needs_bitrate,
    is_original_video_export,
    is_valid_output_combo,
    normalize_container,
    output_extension,
    resolve_video_encoder,
)
from steempeg.render.encode_speed import (
    ENCODE_SPEED_OPTIONS,
    encode_speed_hint,
    encoder_family,
    normalize_encode_speed,
)
from steempeg.ui.pro_appearance import (
    accent_color, render_status_color, themed_asset_path,
)
from steempeg.render.queue import (
    JobStatus,
    PREVIEW_BADGE_COLOR,
    PREVIEW_BADGE_TEXT,
    STATUS_COLORS,
    STATUS_HEADER_LABELS,
    load_queue_from_file,
    resolve_job_game_icon_path,
    save_queue_payload_to_file,
    save_queue_to_file,
)
from steempeg.core.trim_model import snapshot_from_settings
from steempeg.render.queue_display import (
    dash_job_summary_parts,
    encoder_vendor_logo_key,
    format_dash_job_summary,
    format_direct_quality_fps,
)
from steempeg.render.queue_history import (
    _utc_now_iso,
    append_batch,
    clear_history,
    load_history,
    snapshot_queue_batch,
)
from steempeg.ui.widgets.combo_chrome import (
    find_enabled_combo_text,
    set_combo_index_if_enabled,
    set_combo_item_enabled,
)
from steempeg.ui.render_panel import set_settings_panel_locked
from steempeg.ui.render_job_builder import (
    DIRECT_COPY_ENCODER_DATA,
    DIRECT_COPY_ENCODER_LABEL,
    _real_encoder_from_combo,
    apply_job_settings_to_ui,
    build_render_job_from_ui,
    collect_queue_add_payload,
    resolve_render_params,
    snapshot_settings_from_ui,
)
from steempeg.ui.render_thread import RenderThread
from steempeg.ui.message_dialog import (
    steempeg_critical,
    steempeg_information,
    steempeg_information_dont_ask,
    steempeg_question,
    steempeg_warning,
)
from steempeg.ui.render_control.quality_and_target import _fmt_mbps, _format_mbit, _source_vbitrate_label
from steempeg.ui.render_control.format_controls import RenderFormatControlsMixin
from steempeg.ui.render_control.quality_and_target import RenderQualityTargetMixin
from steempeg.ui.render_control.export_presets import RenderExportPresetsMixin


from steempeg.ui.render_control.constants import (
    CANCELED_BADGE_COLOR,
    CANCELED_BADGE_TEXT,
    PAUSED_BADGE_COLOR,
    PAUSED_BADGE_TEXT,
    _DEFAULT_CLIP_SESSION,
    _TRANSIENT_STATUS_MS,
    _render_history_file_has_batches,
)


class RenderSettingsInputFilter(QObject):
    """Resolve the active clip before its quality or FPS control handles input."""

    def __init__(self, app):
        super().__init__(app)
        self._app = app

    def eventFilter(self, combo, event):  # noqa: N802
        if event.type() == QEvent.Type.Show:
            if combo is self._app.ui.combo_quality:
                self._app._schedule_visible_render_settings_populate()
        elif event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.KeyPress,
            QEvent.Type.Wheel,
        ):
            self._app._prepare_pending_render_settings()
            # Preparing the new clip may lock FPS when its preset is Original.
            return not combo.isEnabled()
        return False





if is_frozen_build():
    _base_dir = os.path.dirname(sys.executable)
else:
    _base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


_bin_dir = os.path.join(_base_dir, "bin")





from steempeg.ui.render_control.status_chrome import RenderStatusChromeMixin
from steempeg.ui.render_control.desktop_layout import RenderDesktopLayoutMixin
from steempeg.ui.render_control.queue_ops import RenderQueueOpsMixin


class RenderMixin(RenderFormatControlsMixin, RenderStatusChromeMixin, RenderDesktopLayoutMixin, RenderQualityTargetMixin, RenderExportPresetsMixin, RenderQueueOpsMixin):
    def start_render_thread(self):
        """Prepares parameters and starts rendering (single clip or full queue)."""
        requested = time.monotonic()
        if getattr(self, '_is_rendering', False):
            return

        if self._queue_drives_start_cta():
            self.start_queue_batch_render()
            return

        clip_path = self._resolve_export_clip_path()
        if not clip_path:
            if (
                hasattr(self, "_is_previewing_rendered_media")
                and self._is_previewing_rendered_media()
            ):
                steempeg_warning(
                    self.ui,
                    "Cannot render file",
                    "This media file is damaged or unreadable and cannot be re-rendered.",
                )
            else:
                steempeg_warning(self.ui, "Error", "Please select a clip from the list first!")
            return
        if not self._is_export_source_path(clip_path):
            steempeg_warning(
                self.ui,
                "Cannot render source",
                "Select a valid Steam clip folder or playable media file.",
            )
            return

        job = build_render_job_from_ui(self, clip_path)
        if job is None:
            msg = (
                "This file has no readable video or audio stream."
                if os.path.isfile(clip_path)
                else "session.mpd files not found inside this clip!"
            )
            steempeg_warning(self.ui, "Error", msg)
            return
        logging.debug("Render job preparation took %.3fs", time.monotonic() - requested)
        self._start_render_job(job)

    def start_queue_batch_render(self) -> None:
        pending = self.render_queue.pending_count()
        if pending <= 0:
            steempeg_information(self.ui, "Render Queue", "No queued clips to render.")
            return

        self._queue_batch_active = True
        self._batch_total = pending
        self._batch_current = 0
        self._batch_started_at = _utc_now_iso()
        self._batch_started_monotonic = time.monotonic()
        self._batch_pause_elapsed_sec = 0.0
        self._last_batch_elapsed_sec = None
        self._last_batch_pause_sec = None
        self._flush_current_trim_state()
        self._sync_ui_to_selected_job()
        set_settings_panel_locked(self, True)
        self.ui.btn_start.setEnabled(False)
        if hasattr(self.ui, 'btn_cancel'):
            self.ui.btn_cancel.setEnabled(True)
        if hasattr(self.ui, 'btn_pause'):
            self.ui.btn_pause.setEnabled(True)
        self._repaint_render_status_frame()
        self.process_next_in_queue()

    def process_next_in_queue(self) -> None:
        if not getattr(self, '_queue_batch_active', False):
            return
        job = self.render_queue.next_queued()
        if job is None:
            self._finish_queue_batch()
            return
        self._batch_current += 1
        self._selected_queue_job_id = job.id
        # Only bind preview path when a clip is actually open. Stamping the path
        # on an idle player made Clips Manager treat the card as «already
        # previewing» and refuse to open anything until a queue card was clicked.
        # Rendering / Completed plaques use ``_active_render_job`` /
        # ``_completed_plaque_clip_path`` instead.
        if self._player_has_open_clip():
            self._preview_clip_path = job.clip_path
            self._apply_header_from_job(job)
        else:
            self._apply_player_idle_chrome()
            self._sync_dash_queue_status_chrome()
        self.refresh_render_queue_panel()
        self.update_playback_badge()
        job.refresh_output_path()
        self._start_render_job(job, batch_mode=True)

    def _apply_render_performance_prefs(self) -> None:
        """Pause preview & defer background batch thumbnails during render."""
        from steempeg.ui.settings_dialog import (
            KEY_PAUSE_PREVIEW_DURING_RENDER,
        )

        thread = getattr(self, "thumb_thread", None)
        if (
            thread is not None
            and thread.isRunning()
            and not getattr(thread, "_cancelled", False)
            and hasattr(self, "_stop_timeline_thumb_batch")
        ):
            self._deferred_thumb_batch_after_render = (
                thread.mpd_path,
                float(thread.duration_sec),
            )
            self._stop_timeline_thumb_batch()

        settings = {}
        if hasattr(self, "load_user_settings"):
            try:
                settings = self.load_user_settings() or {}
            except Exception:
                settings = {}

        if bool(settings.get(KEY_PAUSE_PREVIEW_DURING_RENDER, False)):
            player = getattr(self, "player", None)
            if player is not None:
                try:
                    was_paused = bool(player.pause)
                except Exception:
                    was_paused = True
                self._preview_paused_for_render = not was_paused
                if not was_paused:
                    try:
                        player.pause = True
                    except Exception:
                        self._preview_paused_for_render = False
            else:
                self._preview_paused_for_render = False
        else:
            self._preview_paused_for_render = False

    def _restore_render_performance_prefs(self) -> None:
        if getattr(self, "_preview_paused_for_render", False):
            player = getattr(self, "player", None)
            if player is not None:
                try:
                    player.pause = False
                except Exception:
                    pass
            self._preview_paused_for_render = False

        deferred = getattr(self, "_deferred_thumb_batch_after_render", None)
        self._deferred_thumb_batch_after_render = None
        if (
            deferred
            and not getattr(self, "_is_rendering", False)
            and not getattr(self, "_queue_batch_active", False)
            and hasattr(self, "_start_timeline_thumb_batch")
        ):
            deferred_path, deferred_dur = deferred
            try:
                from steempeg.ui.player.thumbnails import PreviewSniperWorker
                norm_fn = PreviewSniperWorker._norm_media_path
            except Exception:
                norm_fn = lambda p: os.path.normcase(os.path.abspath(p)) if p else ""

            target_norm = norm_fn(deferred_path)
            active_candidates = [
                getattr(self, "_current_play_abs_path", None),
                getattr(self, "_current_mpd_abs_path", None),
            ]
            timeline = getattr(self, "custom_timeline", None)
            if timeline is not None:
                active_candidates.append(getattr(timeline, "current_video_path", None))
                active_candidates.append(getattr(timeline, "sniper_source_path", None))

            if target_norm and any(norm_fn(c) == target_norm for c in active_candidates if c):
                self._start_timeline_thumb_batch(deferred_path, deferred_dur)

    def _start_render_job(self, job, batch_mode: bool = False) -> None:
        from steempeg.ui.settings_prefs import resolve_app_export_folder

        preparing = time.monotonic()
        clip_path = getattr(job, "clip_path", None) or ""
        if not self._is_export_source_path(clip_path):
            steempeg_warning(
                self.ui,
                "Cannot render source",
                "This source clip or media file is unavailable or unplayable.",
            )
            if batch_mode:
                # Drop the bad job and continue the batch if anything remains.
                job_id = getattr(job, "id", None)
                if job_id and hasattr(self, "render_queue"):
                    self.render_queue.remove(job_id)
                    self._persist_render_queue_async()
                self.process_next_in_queue()
            return

        unavailable = self._queue_source_unavailable_reason(clip_path)
        if unavailable:
            self._fail_queue_job(job, unavailable, batch_mode=batch_mode)
            return

        # Catch deleted / unwritable destinations before ffmpeg opens the output.
        safe_dir = resolve_app_export_folder(
            self,
            getattr(job.settings, "save_dir", None) or getattr(self, "custom_destination", ""),
            notify=True,
        )
        if getattr(job.settings, "save_dir", None) != safe_dir:
            job.settings.save_dir = safe_dir
        job.refresh_output_path()
        from shutil import which

        self._apply_render_performance_prefs()

        ffmpeg_exe = resolve_ffmpeg_exe()
        if not os.path.isfile(ffmpeg_exe):
            ffmpeg_exe = which(ffmpeg_exe) or which("ffmpeg") or ""
        if not ffmpeg_exe:
            steempeg_critical(self.ui, "Error", "ffmpeg not found!")
            if batch_mode:
                self._stop_queue_batch()
            return

        from dataclasses import replace
        from steempeg.ui.preset_compat import preset_settings_for_plan

        effective_settings = preset_settings_for_plan(
            self, job.settings, (job.settings.output_preset or "").removeprefix("User: ") or job.game_name
        )
        params = resolve_render_params(replace(job, settings=effective_settings), ffmpeg_exe)
        if params is None:
            self._fail_queue_job(
                job,
                "No playable session.mpd found for this clip.",
                batch_mode=batch_mode,
            )
            return

        if not batch_mode:
            set_settings_panel_locked(self, True)
            self.ui.btn_start.setEnabled(False)
            if hasattr(self.ui, 'btn_cancel'):
                self.ui.btn_cancel.setEnabled(True)
            if hasattr(self.ui, 'btn_pause'):
                self.ui.btn_pause.setEnabled(True)
            self._repaint_render_status_frame()

        if batch_mode:
            label = f"Rendering ({self._batch_current}/{self._batch_total})"
        else:
            label = "Initializing..."
        # Bind strip context before the Ready cluster paints so name + badge agree.
        self._is_rendering = True
        self._encode_paused = False
        self._active_render_job = job
        self._last_render_progress_text = None
        self._render_cancelling = False
        self._pending_render_error_override = None
        # New encode supersedes any prior Completed / Error plaque for this session.
        self._completed_plaque_clip_path = None
        self._error_plaque_clip_path = None
        # Mark this job only — find_by_clip_path would hit an earlier duplicate of the same clip.
        live = self.render_queue.get(getattr(job, "id", "")) or job
        live.status = JobStatus.RENDERING
        live.error_message = ""
        self._apply_status_strip_summary(live)
        self.update_status_indicator(label, "rendering" if batch_mode else "preparing")
        logging.info("--- RENDER STARTED ---")

        self.refresh_render_queue_panel()
        self.update_playback_badge()
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()

        logging.info(f"Source: {job.clip_path}")
        logging.info(f"Saving in: {params.output_file}")

        from steempeg.render.gpu_decode import job_uses_nvdec

        copying = is_original_video_export(params.quality_text, params.fps_text, params.audio_only)
        gpu_decode = not copying and job_uses_nvdec(
            self,
            job,
            params.selected_encoder,
            audio_only=params.audio_only,
        )
        try:
            self.render_thread = RenderThread(
                params.all_mpds,
                params.quality_text,
                params.output_file,
                params.ffmpeg_exe,
                params.save_dir,
                params.selected_encoder,
                params.video_bitrate,
                params.fps_text,
                params.audio_only,
                params.mute_audio,
                params.audio_format,
                params.audio_bitrate_kbps,
                params.target_scale_h,
                params.trim_start_sec,
                params.trim_duration_sec,
                params.encode_speed,
                trim_ranges=params.trim_ranges,
                trim_export_mode=params.trim_export_mode,
                rate_control=params.rate_control,
                quality_value=params.quality_value,
                two_pass=params.two_pass,
                ten_bit=params.ten_bit,
                preset=params.preset,
                tune=params.tune,
                keyint_frames=params.keyint_frames,
                gpu_decode=gpu_decode,
                process_priority=load_render_priority(self),
                smart_renderer=params.smart_renderer,
                deep_verify=params.deep_verify,
                encoder_device_id=params.encoder_device_id,
            )
            logging.info(
                "PRO encode: rate=%s quality=%s two_pass=%s ten_bit=%s preset=%s tune=%s keyint=%s",
                params.rate_control,
                params.quality_value,
                params.two_pass,
                params.ten_bit,
                params.preset or "-",
                params.tune or "-",
                params.keyint_frames,
            )
            self.render_thread.progress_signal.connect(self._on_render_progress)
            self.render_thread.finished_signal.connect(self.on_render_finished)
            self._render_started_monotonic = preparing
            logging.info(
                "Render setup took %.3fs (preset=%s, fps=%s, trims=%d, sources=%d, smart=%s)",
                time.monotonic() - preparing, params.quality_text, params.fps_text,
                len(params.trim_ranges), len(params.all_mpds), params.smart_renderer,
            )
            self._last_render_elapsed_sec = None
            self._last_render_pause_sec = None
            self.render_thread.start()
            workspace = getattr(self, "_workspace_session", None)
            if workspace is not None:
                QTimer.singleShot(0, workspace.render_changed)
        except Exception as e:
            logging.error(f"Thread Start Error: {e}")
            self._render_started_monotonic = None
            self._last_render_pause_sec = None
            self._is_rendering = False
            self._active_render_job = None
            if not getattr(self, '_queue_batch_active', False):
                set_settings_panel_locked(self, False)
            self.update_status_indicator("Error!", "error")
            self.ui.btn_start.setEnabled(True)
            if hasattr(self.ui, 'btn_cancel'):
                self.ui.btn_cancel.setEnabled(False)
            if hasattr(self.ui, 'btn_pause'):
                self.ui.btn_pause.setEnabled(False)
            self._repaint_render_status_frame()
            if batch_mode:
                self._stop_queue_batch()
            else:
                steempeg_critical(self.ui, "Thread Error", f"Could not start render:\n{e}")

    def _notify_render_outcome(
        self,
        *,
        success: bool,
        title: str,
        body: str,
    ) -> None:
        """OS toast + system sound when Steempeg is in the background.

        Honours Settings → «Notify when render finishes». Errors also beep
        when the window is focused (dialog is already on screen).
        """
        from steempeg.infra.os_notify import (
            NotifyKind,
            app_is_in_background,
            notify_render_event,
        )
        from steempeg.infra.system_sound import SystemSound, play_system_sound
        from steempeg.ui.settings_dialog import KEY_NOTIFY_ON_RENDER_COMPLETE

        enabled = True
        if hasattr(self, "load_user_settings"):
            try:
                enabled = bool(
                    self.load_user_settings().get(KEY_NOTIFY_ON_RENDER_COMPLETE, True)
                )
            except Exception:
                enabled = True
        if not enabled:
            return

        parent = getattr(self, "ui", None)
        kind = NotifyKind.SUCCESS if success else NotifyKind.ERROR
        if app_is_in_background(parent):
            notify_render_event(
                title, body, kind=kind, parent=parent, force=True, play_sound=True
            )
        elif not success:
            play_system_sound(SystemSound.ERROR)

    def _release_idle_queue_preview_stamp(self) -> None:
        """Drop queue-only preview binding when the player never opened a clip.

        Batch encode may leave ``_selected_queue_job_id`` / a stale
        ``_preview_clip_path`` without media on screen — that blocked library
        opens via the same-clip click guard.
        """
        if self._player_has_open_clip():
            return
        self._preview_clip_path = None
        if hasattr(self, "_opening_clip_path"):
            self._opening_clip_path = None
        self._clear_queue_selection()

    def _finish_queue_batch(self) -> None:
        started = getattr(self, "_batch_started_monotonic", None)
        batch_pause = max(0.0, float(getattr(self, "_batch_pause_elapsed_sec", 0.0) or 0.0))
        if started is not None:
            total_wall = max(0.0, time.monotonic() - started)
            self._last_batch_elapsed_sec = max(0.0, total_wall - batch_pause)
        else:
            self._last_batch_elapsed_sec = None
        self._last_batch_pause_sec = batch_pause if batch_pause > 0.0 else None
        self._batch_started_monotonic = None
        self._batch_pause_elapsed_sec = 0.0
        self._queue_batch_active = False
        self._restore_render_performance_prefs()
        set_settings_panel_locked(self, False)
        if hasattr(self.ui, 'btn_start'):
            self.ui.btn_start.setEnabled(True)
        if hasattr(self.ui, 'btn_cancel'):
            self.ui.btn_cancel.setEnabled(False)
        if hasattr(self.ui, 'btn_pause'):
            self.ui.btn_pause.setEnabled(False)
            self._set_desktop_pause_label("Pause")
        self._repaint_render_status_frame()
        self._update_start_button_label()
        self._release_idle_queue_preview_stamp()
        self.refresh_render_queue_panel()
        self._queue_library_preview_diversion = False
        self._sync_queue_player_and_dash_chrome()
        self.update_playback_badge()
        self._persist_render_queue()
        self._archive_batch_to_history(cancelled=False)
        self.update_status_indicator("Ready", "ready")
        if hasattr(self, "update_final_setup"):
            try:
                self.update_final_setup()
            except Exception:
                pass
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()

        jobs = list(self.render_queue.jobs)
        try:
            from steempeg.render.queue import JobStatus

            done = sum(1 for j in jobs if j.status == JobStatus.COMPLETED)
            failed = sum(1 for j in jobs if j.status == JobStatus.ERROR)
        except Exception:
            done, failed = 0, 0
        if failed == 0 and done > 0:
            self._notify_render_outcome(
                success=True,
                title="Videos are ready",
                body=f"{done} exported",
            )
        elif failed:
            self._notify_render_outcome(
                success=False,
                title="Render failed",
                body=f"{done} ok · {failed} failed",
            )

        self._show_batch_complete_dialog(jobs=jobs)

    def _stop_queue_batch(self, cancelled: bool = False) -> None:
        self._batch_started_monotonic = None
        self._batch_pause_elapsed_sec = 0.0
        self._last_batch_elapsed_sec = None
        self._last_batch_pause_sec = None
        self._archive_batch_to_history(cancelled=cancelled)
        self._queue_batch_active = False
        self._restore_render_performance_prefs()
        set_settings_panel_locked(self, False)
        if hasattr(self.ui, 'btn_start'):
            self.ui.btn_start.setEnabled(True)
        if hasattr(self.ui, 'btn_cancel'):
            self.ui.btn_cancel.setEnabled(False)
        if hasattr(self.ui, 'btn_pause'):
            self.ui.btn_pause.setEnabled(False)
            self._set_desktop_pause_label("Pause")
        self._repaint_render_status_frame()
        self._update_start_button_label()
        self._release_idle_queue_preview_stamp()
        self.refresh_render_queue_panel()
        self._queue_library_preview_diversion = False
        self._sync_queue_player_and_dash_chrome()
        self.update_playback_badge()
        if cancelled:
            self.update_status_indicator("Cancelled", "cancelled")
            self._show_canceled_information(
                "Cancelled", "Queue render was cancelled."
            )
        self.update_status_indicator("Ready", "ready")
        if hasattr(self, "update_final_setup"):
            try:
                self.update_final_setup()
            except Exception:
                pass
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()

    def _show_canceled_information(self, title: str, message: str) -> None:
        """Show cancel dialog with Canceled plaque until OK."""
        self._canceled_plaque_active = True
        try:
            self.update_playback_badge()
            steempeg_information(self.ui, title, message, presentation="render_cancelled")
        finally:
            self._canceled_plaque_active = False
            self.update_playback_badge()

    def _show_steempeg_render_error_dialog(
        self,
        error_msg: str,
        *,
        batch_continue: bool = False,
        auto_continue_seconds: int = 10,
    ) -> bool:
        """Frameless FFmpeg error dialog. Returns True to continue queue, False to stop."""
        from steempeg.render.ffmpeg_error_hints import classify_ffmpeg_error
        from steempeg.ui import ui_theme as ut

        dialog = QDialog(self.ui)
        dialog.setObjectName("SteempegRenderErrorDialog")
        dialog.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        dialog.setFixedSize(780, 460)

        shell = QWidget(dialog)
        shell.setObjectName("RenderErrorShell")
        shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        shell.setStyleSheet(ut.render_error_dialog_stylesheet())

        root = QVBoxLayout(dialog)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(shell)

        main_layout = QHBoxLayout(shell)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(20)
        main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        pic_label = QLabel()
        err_path = get_resource_path("saderror2.png")
        if not os.path.isfile(err_path):
            err_path = get_resource_path("saderror.png")
        pixmap = QPixmap(err_path)
        if not pixmap.isNull():
            pic_label.setPixmap(pixmap.scaledToWidth(240, Qt.TransformationMode.SmoothTransformation))
        else:
            pic_label.setText("Sad pic\nnot found =(")
            pic_label.setStyleSheet("color: gray; font-size: 12px;")
        pic_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        main_layout.addWidget(pic_label, 0, Qt.AlignmentFlag.AlignTop)

        content_layout = QVBoxLayout()
        content_layout.setSpacing(12)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title_layout = QVBoxLayout()
        title_layout.setSpacing(4)

        hint = classify_ffmpeg_error(error_msg)
        title_lbl = QLabel("Render Failed")
        title_lbl.setObjectName("ErrorTitle")
        hint_lbl = QLabel(hint.message)
        hint_lbl.setObjectName("ErrorHint")
        hint_lbl.setWordWrap(True)
        title_layout.addWidget(title_lbl)
        title_layout.addWidget(hint_lbl)

        desc_lbl = None
        if batch_continue:
            desc_lbl = QLabel(
                "FFmpeg crashed while processing this clip. "
                f"Auto-continuing in {auto_continue_seconds} s..."
            )
            desc_lbl.setObjectName("ErrorDesc")
            desc_lbl.setWordWrap(True)
            title_layout.addWidget(desc_lbl)
        content_layout.addLayout(title_layout)

        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        short_error = (error_msg or "Unknown error")[-2000:]
        text_edit.setText(short_error)
        from steempeg.ui.widgets.vertical_scrollbar import (
            ensure_steempg_vertical_scrollbar,
            error_dialog_scrollbar_chrome,
        )

        ensure_steempg_vertical_scrollbar(
            text_edit, chrome=error_dialog_scrollbar_chrome()
        )

        log_toggle = QPushButton("Hide FFmpeg log")
        log_toggle.setObjectName("ErrorLogToggle")
        log_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        log_toggle.setFlat(True)
        log_visible = [True]

        # Stretch host keeps the button row pinned to the same baseline whether
        # the log is shown or hidden (only the log pane empties).
        log_host = QWidget()
        log_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        log_host_layout = QVBoxLayout(log_host)
        log_host_layout.setContentsMargins(0, 0, 0, 0)
        log_host_layout.setSpacing(0)
        log_host_layout.addWidget(text_edit)

        def toggle_log() -> None:
            log_visible[0] = not log_visible[0]
            text_edit.setVisible(log_visible[0])
            log_toggle.setText(
                "Hide FFmpeg log" if log_visible[0] else "Show FFmpeg log"
            )

        log_toggle.clicked.connect(toggle_log)
        content_layout.addWidget(log_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        content_layout.addWidget(log_host, 1)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        btn_log = QPushButton("📄 Open Log File")
        btn_log.setObjectName("LogBtn")
        btn_log.setCursor(Qt.CursorShape.PointingHandCursor)

        result = {"continue": True}
        timer = QTimer(dialog)
        remaining = [auto_continue_seconds]

        def open_log_file():
            if hasattr(self, "current_log_file") and os.path.exists(self.current_log_file):
                open_text_file(self.current_log_file)

        if batch_continue:
            btn_log.clicked.connect(open_log_file)
        else:
            btn_log.clicked.connect(lambda: (open_log_file(), dialog.accept()))
        btn_layout.addWidget(btn_log)

        if batch_continue:
            btn_stop = QPushButton("Stop Queue")
            btn_stop.setObjectName("StopBtn")
            btn_stop.setCursor(Qt.CursorShape.PointingHandCursor)

            btn_continue = QPushButton("Continue")
            btn_continue.setCursor(Qt.CursorShape.PointingHandCursor)

            def tick():
                if desc_lbl is None:
                    return
                remaining[0] -= 1
                if remaining[0] > 0:
                    desc_lbl.setText(
                        "FFmpeg crashed while processing this clip. "
                        f"Auto-continuing in {remaining[0]} s..."
                    )
                else:
                    desc_lbl.setText("Continuing queue...")
                    timer.stop()
                    dialog.accept()

            timer.timeout.connect(tick)
            timer.start(1000)

            def stop_queue():
                result["continue"] = False
                timer.stop()
                dialog.reject()

            btn_continue.clicked.connect(dialog.accept)
            btn_stop.clicked.connect(stop_queue)
            btn_layout.addWidget(btn_stop)
            btn_layout.addWidget(btn_continue)
        else:
            btn_ok = QPushButton("Close")
            btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_ok.clicked.connect(dialog.accept)
            btn_layout.addWidget(btn_ok)

        content_layout.addLayout(btn_layout)
        main_layout.addLayout(content_layout, 1)

        # Soft rounding via stylesheet only — QRegion masks look jagged.
        dialog.setStyleSheet(
            (dialog.styleSheet() or "")
            + "QDialog { border-radius: 10px; }"
        )

        def apply_ui_theme_chrome() -> None:
            """Live-retint if Settings switches theme while this dialog is open."""
            shell.setStyleSheet(ut.render_error_dialog_stylesheet())
            ensure_steempg_vertical_scrollbar(
                text_edit, chrome=error_dialog_scrollbar_chrome()
            )

        dialog.apply_ui_theme_chrome = apply_ui_theme_chrome  # type: ignore[attr-defined]
        dialog._live_scale_keep_centered = True
        from steempeg.ui.widgets.dialog_chrome import center_dialog_on_host

        center_dialog_on_host(dialog, self.ui)

        if batch_continue:
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            timer.stop()
            return accepted and result["continue"]

        dialog.exec()
        return True

    def _prompt_batch_continue_after_error(self, error_msg: str) -> bool:
        return self._show_steempeg_render_error_dialog(
            error_msg,
            batch_continue=True,
            auto_continue_seconds=10,
        )

    def cancel_render(self):
        """ Cancel Button Handler """
        logging.warning("User cancelled rendering (Cancel)")
        if getattr(self, "render_thread", None) and self.render_thread.isRunning():
            self._render_cancelling = True
            self.update_status_indicator("Cancelling... Please wait", "cancelling")
            if hasattr(self.ui, 'btn_cancel'): self.ui.btn_cancel.setEnabled(False)
            if hasattr(self.ui, 'btn_pause'): self.ui.btn_pause.setEnabled(False)
            self._repaint_render_status_frame()
            self.render_thread.cancel()
            if getattr(self, '_queue_batch_active', False):
                self._batch_cancel_requested = True

    def toggle_pause(self):
        """ Pause button handler """
        logging.info("User Paused/Resumed rendering")
        if getattr(self, "render_thread", None) and self.render_thread.isRunning():
            is_paused = self.render_thread.toggle_pause()
            self._encode_paused = bool(is_paused)

            # Change the button text depending on the status
            if is_paused:
                if hasattr(self.ui, 'btn_pause'): self._set_desktop_pause_label("Resume")
                self.update_status_indicator("Paused...", "paused")
            else:
                if hasattr(self.ui, 'btn_pause'): self._set_desktop_pause_label("Pause")
                last = getattr(self, "_last_render_progress_text", None)
                if last:
                    self.update_status_indicator(last, "rendering")
                elif getattr(self, "_queue_batch_active", False):
                    self.update_status_indicator("Rendering", "rendering")
                else:
                    self.update_status_indicator("Initializing...", "preparing")
            self.update_playback_badge()

    def on_render_finished(self, success, error_msg, output_file):
        """ Fires when the background rendering thread exits. """
        received = time.monotonic()
        started = getattr(self, "_render_started_monotonic", None)
        thread = getattr(self, "render_thread", None)
        pause_sec = (
            float(thread.paused_seconds())
            if (thread is not None and hasattr(thread, "paused_seconds"))
            else 0.0
        )
        pause_sec = max(0.0, pause_sec) if math.isfinite(pause_sec) else 0.0
        if started is not None:
            total_wall = max(0.0, received - started)
            self._last_render_elapsed_sec = max(0.0, total_wall - pause_sec)
            if pause_sec > 0.0:
                logging.info(
                    "Render worker finished in %.3fs (pause=%.3fs)",
                    self._last_render_elapsed_sec,
                    pause_sec,
                )
            else:
                logging.info("Render worker finished in %.3fs", self._last_render_elapsed_sec)
        else:
            self._last_render_elapsed_sec = None
        self._last_render_pause_sec = pause_sec if pause_sec > 0.0 else None
        if getattr(self, "_queue_batch_active", False):
            prev_pause = float(getattr(self, "_batch_pause_elapsed_sec", 0.0) or 0.0)
            self._batch_pause_elapsed_sec = prev_pause + pause_sec
        self._render_started_monotonic = None
        # Source-gone abort kills FFmpeg via cancel(); remap to ERROR so the job
        # is not quietly put back to QUEUED like a user Cancel.
        override = getattr(self, "_pending_render_error_override", None)
        if override:
            self._pending_render_error_override = None
            if not success:
                success = False
                error_msg = override

        active_job = getattr(self, "_active_render_job", None)
        if active_job:
            self._sync_queue_job_render_status(
                active_job, success, error_msg, output_file or ""
            )

        if success and active_job is not None:
            # Remember for normal-mode / deferred Completed plaque (job may not
            # live in render_queue after a single Start Render).
            self._completed_plaque_clip_path = getattr(active_job, "clip_path", None)
            self._error_plaque_clip_path = None
        elif not success:
            # Cancel / error: drop a stale Completed from a prior export.
            self._completed_plaque_clip_path = None
            if "cancelled by user" not in (error_msg or "").lower():
                self._error_plaque_clip_path = getattr(active_job, "clip_path", None)

        self._is_rendering = False
        self._encode_paused = False
        self._active_render_job = None
        self.refresh_render_queue_panel()
        self.update_playback_badge()
        self._persist_render_queue_async()
        workspace = getattr(self, "_workspace_session", None)
        if workspace is not None:
            QTimer.singleShot(0, workspace.render_changed)

        if getattr(self, "_queue_batch_active", False):
            if success:
                logging.info("=== BATCH RENDER SUCCESS === %s", output_file)
                if active_job and output_file:
                    produced = list(getattr(thread, "produced_output_durations", None) or [])
                    if len(produced) > 1:
                        for out_p, out_dur in produced:
                            self._save_render_companion_meta(
                                active_job, out_p, expected_duration_override=out_dur
                            )
                            if hasattr(self, "register_new_rendered_output"):
                                self.register_new_rendered_output(out_p)
                    else:
                        self._save_render_companion_meta(active_job, output_file)
                        if hasattr(self, "register_new_rendered_output"):
                            self.register_new_rendered_output(output_file)
                self.process_next_in_queue()
                return
            if "cancelled by user" in (error_msg or "").lower():
                self._error_plaque_clip_path = None
                self._stop_queue_batch(cancelled=True)
                return
            short = (error_msg or "FFmpeg error").strip().splitlines()[0][:80]
            game = getattr(active_job, "game_name", None) or "Clip"
            self._notify_render_outcome(
                success=False,
                title="Render failed",
                body=f"{game}: {short}",
            )
            if self._prompt_batch_continue_after_error(error_msg or ""):
                # Continue → drop Error plaque; failed job stays ERROR in the list.
                self._error_plaque_clip_path = None
                self.update_playback_badge()
                self.process_next_in_queue()
            else:
                # Stop queue → keep Error plaque on the failed clip.
                self._stop_queue_batch()
            return

        self._restore_render_performance_prefs()

        set_settings_panel_locked(self, False)

        if hasattr(self.ui, 'btn_start'): self.ui.btn_start.setEnabled(True)
        if hasattr(self.ui, 'btn_cancel'): self.ui.btn_cancel.setEnabled(False)
        if hasattr(self.ui, 'btn_pause'):
            self.ui.btn_pause.setEnabled(False)
            self._set_desktop_pause_label("Pause")
        self._repaint_render_status_frame()

        if success:
            logging.info("=== RENDER SUCCESS ===")
            if output_file and active_job:
                produced = list(getattr(thread, "produced_output_durations", None) or [])
                if len(produced) > 1:
                    for out_p, out_dur in produced:
                        self._save_render_companion_meta(
                            active_job, out_p, expected_duration_override=out_dur
                        )
                        if hasattr(self, "register_new_rendered_output"):
                            self.register_new_rendered_output(out_p)
                else:
                    self._save_render_companion_meta(active_job, output_file)
                    if hasattr(self, "register_new_rendered_output"):
                        self.register_new_rendered_output(output_file)

            self.update_status_indicator("Success!", "success")

            if active_job and output_file:
                game = getattr(active_job, "game_name", None) or "Clip"
                self._notify_render_outcome(
                    success=True,
                    title="Video is ready",
                    body=game,
                )
                if not getattr(self, "_queue_batch_active", False):
                    self._archive_single_render_to_history(active_job, output_file)
                logging.info("Render completion processing took %.3fs", time.monotonic() - received)
                self._show_render_complete_dialog(active_job, output_file)
                # The finished result is archived and its queue rows removed;
                # the temporary header plaque leaves with the dialog.
                if not getattr(self, "_queue_batch_active", False):
                    self._completed_plaque_clip_path = None
                    self.update_playback_badge()

            self.update_status_indicator("Ready", "ready")

        elif "cancelled by user" in error_msg.lower():
            logging.warning("=== RENDER CANCELED ===")
            self._error_plaque_clip_path = None
            self.update_status_indicator("Cancelled", "cancelled")
            self._show_canceled_information("Cancelled", "Render was cancelled.")
            self.update_status_indicator("Ready", "ready")

        else:
            logging.error(f"=== RENDER ERROR === \n{error_msg}")
            self.update_status_indicator("Error!", "error")
            short = (error_msg or "FFmpeg error").strip().splitlines()[0][:80]
            game = getattr(active_job, "game_name", None) or "Clip"
            self._notify_render_outcome(
                success=False,
                title="Render failed",
                body=f"{game}: {short}",
            )
            self.update_playback_badge()
            self._show_steempeg_render_error_dialog(error_msg or "")
            if not getattr(self, "_queue_batch_active", False):
                self._error_plaque_clip_path = None
                self.update_playback_badge()
            self.update_status_indicator("Ready", "ready")

        self.update_final_setup()
        self._sync_start_render_enabled()
        if hasattr(self, "_sync_portable_render_strip"):
            self._sync_portable_render_strip()
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()
