"""Timeline keyboard shortcuts, trim state/undo/redo, seeking, and duration polling."""
from __future__ import annotations

import logging
import os
import sys
import time
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from steempeg.core.trim_preview import MultiTrimPreviewController
from steempeg.core.rendered_media import (
    duration_from_source_clip,
    is_sane_media_duration,
    load_rendered_companion_meta,
    probe_media_duration_sec,
)
from steempeg.infra.paths import get_resource_path


class PlayerTrimSeekMixin:
    """Mixin slice extracted from ``steempeg.ui.player.controller.PlayerMixin``."""

    def keyPressEvent(self, event):
        """ Captures keyboard events. Exits fullscreen seamlessly if Escape key is pressed. """
        if event.key() == Qt.Key_Escape and getattr(self, 'is_fullscreen', False):
            self.toggle_fullscreen()
            event.accept()
        else:
            super().keyPressEvent(event)

    def _set_trim_button_active(self, active: bool) -> None:
        """Sync the Trim / Cancel button and tools pill with trim mode."""
        self._trim_button_active_state = bool(active)
        if not hasattr(self, "btn_trim"):
            return
        if active:
            cancel_icon_path = get_resource_path("cancel.png")
            if os.path.exists(cancel_icon_path):
                self.btn_trim.setIcon(QIcon(cancel_icon_path))
                self.btn_trim.setText(" Cancel")
            else:
                self.btn_trim.setIcon(QIcon())
                self.btn_trim.setText("❌ Cancel")
            # Visibility animated in sync_trim_tools_placement.
        else:
            trim_icon_path = get_resource_path("trim_icon.png")
            if os.path.exists(trim_icon_path):
                self.btn_trim.setIcon(QIcon(trim_icon_path))
                self.btn_trim.setText(" Trim")
            else:
                self.btn_trim.setIcon(QIcon())
                self.btn_trim.setText("✂️ Trim")
            self._apply_video_border(False)
        self._apply_trim_button_scale(active)
        from steempeg.ui.player.controls.adaptive_trim_tools import (
            sync_trim_tools_placement,
        )

        sync_trim_tools_placement(self)

    def apply_trim_state(
        self,
        is_trim_mode: bool,
        trim_start_ms: int = 0,
        trim_end_ms: int = 0,
        *,
        trim_ranges: list[dict] | None = None,
        trim_sequence: list[str] | None = None,
        active_segment_id: str | None = None,
        silent: bool = False,
    ) -> None:
        """Restore per-clip trim handles and button state (does not toggle via enable_trim_mode)."""
        if not hasattr(self, "custom_timeline"):
            return
        canvas = self.custom_timeline.canvas
        duration = float(getattr(canvas, "duration_ms", 0) or 0)
        if duration <= 0:
            duration = float(getattr(self, "current_clip_duration_sec", 0) or 0) * 1000.0
        if duration > 0 and canvas.trim_controller.duration_ms <= 0:
            canvas.trim_controller.set_duration(duration)

        has_ranges = bool(trim_ranges)
        self._get_trim_preview_controller().reset()
        prev_suppress = getattr(self, "_suppress_trim_state_side_effects", False)
        self._suppress_trim_state_side_effects = bool(silent)
        try:
            if is_trim_mode and duration > 0 and (has_ranges or trim_end_ms > trim_start_ms):
                canvas._clear_legacy_trim_staging()
                if has_ranges:
                    canvas.trim_controller.load_dict(
                        {
                            "is_trim_mode": True,
                            "trim_start_ms": int(trim_start_ms),
                            "trim_end_ms": int(trim_end_ms),
                            "trim_ranges": trim_ranges,
                            "trim_sequence": trim_sequence or [],
                            "active_segment_id": active_segment_id,
                        },
                        record_undo=False,
                        clear_history=True,
                        silent_legacy=True,
                    )
                else:
                    canvas.trim_controller.clear_history()
                    canvas.trim_controller.set_single_range(
                        float(trim_start_ms),
                        float(trim_end_ms),
                        record_undo=False,
                        silent_legacy=True,
                    )
                if canvas.is_trim_mode:
                    self._set_trim_button_active(True)
                    if not silent:
                        self.custom_timeline.trim_changed.emit(
                            int(canvas.trim_start_ms), int(canvas.trim_end_ms)
                        )
                else:
                    self._set_trim_button_active(False)
            else:
                canvas.disable_trim_mode(record_undo=False, clear_history=True)
                self._set_trim_button_active(False)
        finally:
            self._suppress_trim_state_side_effects = prev_suppress
        canvas.update()

    def _deferred_apply_trim_restore(self) -> None:
        pending = getattr(self, "_pending_trim_restore", None)
        if not pending:
            if hasattr(self, "_loading_queue_job"):
                self._loading_queue_job = False
            return
        if pending.get("is_trim_mode") and hasattr(self, "custom_timeline"):
            duration = float(getattr(self.custom_timeline.canvas, "duration_ms", 0) or 0)
            if duration <= 0:
                QTimer.singleShot(300, self._deferred_apply_trim_restore)
                return
        self._pending_trim_restore = None
        if hasattr(self, "_apply_clip_session_state"):
            self._apply_clip_session_state(pending, silent=True)
        else:
            self.apply_trim_state(
                pending.get("is_trim_mode", False),
                pending.get("trim_start_ms", 0),
                pending.get("trim_end_ms", 0),
                trim_ranges=pending.get("trim_ranges"),
                trim_sequence=pending.get("trim_sequence"),
                active_segment_id=pending.get("active_segment_id"),
                silent=True,
            )
        if hasattr(self, "_loading_queue_job"):
            self._loading_queue_job = False
        if hasattr(self, "update_final_setup"):
            self.update_final_setup(trim_only=True)

    def _deferred_apply_open_seek(self, attempts: int = 0) -> None:
        """Seek after Open related clip once MPV has duration + a playable first frame.

        Waits for a known duration before clamping — seeking with duration 0 / stale
        canvas length was clamping huge offsets (or EOF latches) to the end on the
        second open of the same screenshot.
        """
        pending = getattr(self, "_pending_open_seek", None)
        if not pending:
            self._open_seek_timer_armed = False
            return
        try:
            want_key = pending[0]
            seek_sec = float(pending[1])
            seek_gen = pending[2] if len(pending) > 2 else None
        except (TypeError, ValueError, IndexError):
            self._pending_open_seek = None
            self._open_seek_timer_armed = False
            return
        if seek_gen is not None and seek_gen != getattr(self, "_open_seek_gen", 0):
            # Superseded by a newer Open related clip request.
            self._open_seek_timer_armed = False
            return
        preview_key = self._norm_clip_path_key(
            getattr(self, "_preview_clip_path", None)
        )
        if want_key != preview_key:
            self._pending_open_seek = None
            self._open_seek_timer_armed = False
            return
        if (
            getattr(self, "_is_switching", False)
            or getattr(self, "_awaiting_first_frame", False)
            or not self._mpv_has_media()
        ):
            if attempts < 60:
                QTimer.singleShot(
                    50, lambda a=attempts + 1: self._deferred_apply_open_seek(a)
                )
            else:
                logging.debug("Open seek abandoned (player not ready)")
                self._pending_open_seek = None
                self._open_seek_timer_armed = False
            return

        if seek_sec <= 0:
            self._pending_open_seek = None
            self._open_seek_timer_armed = False
            return

        # Prefer a known duration so we never slam to EOF on a bad/unknown length.
        dur = self._playback_duration_sec()
        if dur is None or dur <= 0:
            if attempts < 60:
                QTimer.singleShot(
                    50, lambda a=attempts + 1: self._deferred_apply_open_seek(a)
                )
            else:
                logging.debug("Open seek abandoned (duration unknown)")
                self._pending_open_seek = None
                self._open_seek_timer_armed = False
            return

        target = max(0.0, float(seek_sec))
        # Guard against ms-treated-as-sec (and wall-clock blowups): past EOF by a
        # wide margin is not a valid capture offset — skip instead of clamp-to-end.
        if target > float(dur) + 2.0:
            # Classic unit mixup: value looks like milliseconds of a short-ish clip.
            as_sec = target / 1000.0
            if 0.0 <= as_sec <= float(dur) + 1.0:
                logging.info(
                    "Open seek %.2f looked like ms — using %.2fs", target, as_sec
                )
                target = as_sec
            else:
                logging.warning(
                    "Open seek %.2fs past duration %.2fs — skipping (not clamping to end)",
                    target,
                    dur,
                )
                self._pending_open_seek = None
                self._open_seek_timer_armed = False
                return
        target = min(target, max(0.0, float(dur) - 0.05))
        if target <= 0:
            self._pending_open_seek = None
            self._open_seek_timer_armed = False
            return

        self._pending_open_seek = None
        self._open_seek_timer_armed = False
        # Keep timeline length in sync before force_jump (stale 0 / prior clip).
        if hasattr(self, "custom_timeline"):
            try:
                self.custom_timeline.set_duration(int(float(dur) * 1000))
            except Exception:
                pass
        self._ignore_playback_stall(1.0)
        target_ms = int(target * 1000)
        timeline = getattr(self, "custom_timeline", None)
        if timeline is not None and hasattr(timeline, "force_jump"):
            timeline.force_jump(target_ms)
            logging.info("Related-clip seek to %.2fs (dur=%.2fs)", target, dur)
            return
        if self._safe_mpv_seek(target):
            logging.info("Related-clip seek to %.2fs (dur=%.2fs)", target, dur)

    def _get_trim_preview_controller(self) -> MultiTrimPreviewController:
        """Lazily create the Multi-Trim playback preview coordinator."""
        ctrl = getattr(self, "_trim_preview_controller", None)
        if ctrl is None:
            ctrl = MultiTrimPreviewController()
            self._trim_preview_controller = ctrl
        return ctrl

    def on_trim_state_changed(self, snapshot) -> None:
        """Keep trim UI controls, repeat state, preview tracking, and render setup in sync."""
        if not hasattr(self, "custom_timeline"):
            return
        canvas = self.custom_timeline.canvas
        self._get_trim_preview_controller().notify_segments_changed(snapshot.segments)

        want_active = bool(snapshot.is_trim_mode)
        if getattr(self, "_trim_button_active_state", None) != want_active:
            self._set_trim_button_active(want_active)

        if not want_active:
            self._apply_video_border(False)
            if canvas.repeat_enabled:
                canvas.set_repeat_enabled(False)

        canvas._remember_repeat_range()
        if (
            not getattr(self, "_loading_queue_job", False)
            and not getattr(self, "_suppress_trim_state_side_effects", False)
            and not canvas.trim_model.in_edit_transaction
        ):
            self.on_trim_changed(int(canvas.trim_start_ms), int(canvas.trim_end_ms))

    def undo_trim(self) -> bool:
        """Undo the last Multi-Trim operation on the active clip timeline."""
        if not hasattr(self, "custom_timeline") or not self.custom_timeline.isEnabled():
            return False
        canvas = self.custom_timeline.canvas
        if canvas.duration_ms <= 0 or canvas.drag_state != "none":
            return False
        canvas._clear_legacy_trim_staging()
        return bool(canvas.trim_controller.undo())

    def redo_trim(self) -> bool:
        """Redo the previously undone Multi-Trim operation on the active clip timeline."""
        if not hasattr(self, "custom_timeline") or not self.custom_timeline.isEnabled():
            return False
        canvas = self.custom_timeline.canvas
        if canvas.duration_ms <= 0 or canvas.drag_state != "none":
            return False
        canvas._clear_legacy_trim_staging()
        return bool(canvas.trim_controller.redo())

    def _deactivate_trim_ui(self):
        """Turn off trim mode on the timeline and reset its button/border chrome."""
        if not hasattr(self, 'custom_timeline'):
            return
        self.custom_timeline.disable_trim_mode()
        if hasattr(self, 'video_overlay'):
            self.video_overlay.show_border = False
            self.video_overlay.update()
        if hasattr(self, 'border_overlay'):
            self.border_overlay.setStyleSheet("border: none; background-color: transparent;")
        self._set_trim_button_active(False)

    def cancel_trim_mode(self):
        """Exit trim mode if active (used when leaving the clip via a tab switch)."""
        if not hasattr(self, 'custom_timeline') or not self.custom_timeline.is_trim_mode:
            return
        self._deactivate_trim_ui()
        self.update_final_setup()
        if hasattr(self, '_persist_trim_for_current_clip'):
            self._persist_trim_for_current_clip()

    def toggle_trim_state(self):
        """ Toggles between Trim mode and Normal mode seamlessly without interrupting playback """
        if not hasattr(self, 'custom_timeline'): return

        # Spam-clicks on Trim↔Cancel used to hide the tools pill (fade/reparent
        # races). Ignore toggles inside a short window after the last one.
        now = time.monotonic()
        last = float(getattr(self, "_trim_toggle_mono", 0.0) or 0.0)
        if now - last < 0.28:
            return
        self._trim_toggle_mono = now

        if self.custom_timeline.is_trim_mode:
            self._deactivate_trim_ui()
            self._run_trim_side_effects()
        else:
            self.custom_timeline.enable_trim_mode()
            self._set_trim_button_active(True)

    def set_trim_start_to_playhead(self, *, auto_enable: bool = False) -> bool:
        """Sets the active segment's left handle to playhead with UNO reversal.

        When ``auto_enable`` is True and Trim Mode is off, starts Trim Mode
        from the playhead to the end of the clip.
        """
        if not hasattr(self, 'custom_timeline'):
            return False
        canvas = self.custom_timeline.canvas
        if not canvas.is_trim_mode:
            if not auto_enable:
                return False
            dur = float(getattr(canvas, "duration_ms", 0) or 0)
            if dur <= 0 or not self.custom_timeline.isEnabled():
                return False
            min_seg = float(canvas.trim_controller.effective_min_segment_ms)
            start_ms = min(max(0.0, float(canvas.visual_ms)), max(0.0, dur - min_seg))
            if start_ms >= dur:
                return False
            canvas._clear_legacy_trim_staging()
            seg = canvas.trim_controller.set_single_range(start_ms, dur, record_undo=True)
            if seg is None:
                return False
            self._set_trim_button_active(True)
            canvas.update()
            return True
        canvas._clear_legacy_trim_staging()
        canvas.trim_controller.set_active_start_to(canvas.visual_ms, uno_reverse=True)
        canvas.update()
        return True

    def set_trim_end_to_playhead(self, *, auto_enable: bool = False) -> bool:
        """Sets the active segment's right handle to playhead with a U-turn.

        When ``auto_enable`` is True and Trim Mode is off, starts Trim Mode
        from the clip start to the playhead.
        """
        if not hasattr(self, 'custom_timeline'):
            return False
        canvas = self.custom_timeline.canvas
        if not canvas.is_trim_mode:
            if not auto_enable:
                return False
            dur = float(getattr(canvas, "duration_ms", 0) or 0)
            if dur <= 0 or not self.custom_timeline.isEnabled():
                return False
            min_seg = float(canvas.trim_controller.effective_min_segment_ms)
            end_ms = max(min(dur, min_seg), min(dur, float(canvas.visual_ms)))
            if end_ms <= 0:
                return False
            canvas._clear_legacy_trim_staging()
            seg = canvas.trim_controller.set_single_range(0.0, end_ms, record_undo=True)
            if seg is None:
                return False
            self._set_trim_button_active(True)
            canvas.update()
            return True
        canvas._clear_legacy_trim_staging()
        canvas.trim_controller.set_active_end_to(canvas.visual_ms, uno_reverse=True)
        canvas.update()
        return True

    def add_trim_segment_at_playhead(self) -> bool:
        """Start Trim Mode or add a new Multi-Trim segment at the playhead."""
        if not hasattr(self, 'custom_timeline') or not self.custom_timeline.isEnabled():
            return False
        canvas = self.custom_timeline.canvas
        if float(getattr(canvas, "duration_ms", 0) or 0) <= 0:
            return False
        if not canvas.is_trim_mode:
            self.custom_timeline.enable_trim_mode()
            self._set_trim_button_active(bool(canvas.is_trim_mode))
            return bool(canvas.is_trim_mode)
        canvas._clear_legacy_trim_staging()
        slot = canvas.trim_controller.find_free_slot(canvas.visual_ms)
        if slot is None:
            return False
        seg = canvas.trim_controller.add_segment(
            slot[0], slot[1], activate=True, clamp=True, record_undo=True
        )
        if seg is None:
            return False
        canvas.update()
        return True

    def jump_to_trim_start(self):
        """Teleports the playhead back to the active trim segment's start."""
        if not hasattr(self, 'custom_timeline'):
            return
        self.custom_timeline.force_jump(self.custom_timeline.trim_start_ms)

    def dispatch_player_hotkey(self, action_id: str) -> bool:
        """Run a customizable NLE player/timeline hotkey action safely."""
        timeline = getattr(self, "custom_timeline", None)
        if action_id == "take_screenshot":
            if not self._mpv_has_media():
                return False
            handler = getattr(self, "take_screenshot", None)
            if callable(handler):
                handler()
                return True
            return False

        if timeline is None or not timeline.isEnabled():
            return False
        canvas = getattr(timeline, "canvas", None)
        if canvas is None or float(getattr(canvas, "duration_ms", 0) or 0) <= 0:
            return False

        if action_id == "trim_start":
            return bool(self.set_trim_start_to_playhead(auto_enable=True))
        if action_id == "trim_end":
            return bool(self.set_trim_end_to_playhead(auto_enable=True))
        if action_id == "jump_trim_start":
            if not canvas.is_trim_mode:
                return False
            self.jump_to_trim_start()
            return True
        if action_id == "add_marker":
            handler = getattr(self, "add_user_marker", None)
            if callable(handler):
                handler()
                return True
            return False
        if action_id == "add_trim_segment":
            return bool(self.add_trim_segment_at_playhead())
        return False

    def _mpv_has_media(self) -> bool:
        """True when mpv has a playable path (seek/pause are safe)."""
        player = getattr(self, "player", None)
        if not player:
            return False
        try:
            path = getattr(player, "path", None)
        except Exception:
            self._discard_dead_linux_mpv()
            return False
        return bool(path)

    def _safe_mpv_seek(self, position_sec: float, *, precision: str = "exact") -> bool:
        """Absolute seek that never raises — mpv COMMAND (-12) when idle/loading.

        Returns True if the seek was issued without error.
        """
        if not self._mpv_has_media():
            return False
        if getattr(self, "_is_switching", False) or getattr(self, "_awaiting_first_frame", False):
            return False
        player = self.player
        try:
            # On Windows and Linux the FFmpeg DASH demuxer latches in EOF once
            # playback finishes or once read-ahead consumes the final chunk
            # (demuxer_cache_state["eof"] == True, even before eof_reached).
            # A regular seek then raises MPV_ERROR or returns AVERROR_EOF and
            # teleports the playhead to the end. Re-open the MPD at target_sec.
            from steempeg.core.dash.mpd_playback import mpv_dash_demuxer_at_eof

            if mpv_dash_demuxer_at_eof(player):
                path = player.path
                target_sec = max(0.0, float(position_sec))
                player.loadfile(path, start=target_sec)
                self._restart_from_eof = True
                self._restart_from_eof_target_ms = target_sec * 1000.0
                until = time.time() + 0.75
                self._ignore_vlc_until = until
                canvas = getattr(getattr(self, "custom_timeline", None), "canvas", None)
                if canvas is not None:
                    lock_until = float(getattr(canvas, "user_seek_lock_time", 0.0) or 0.0)
                    canvas.user_seek_lock_time = max(lock_until, until)
                if sys.platform.startswith("linux"):
                    self._kick_linux_embed_surface()
                return True
            player.seek(float(position_sec), reference="absolute", precision=precision)
            return True
        except SystemError as exc:
            # libmpv MPV_ERROR_COMMAND (-12) — nothing loaded / demuxer not ready.
            logging.debug("mpv seek ignored: %s", exc)
            return False
        except Exception as exc:
            logging.debug("mpv seek failed: %s", exc)
            return False

    def on_timeline_press(self):
        """ Triggered when the user clicks on the timeline track. """
        if not self._mpv_has_media():
            self.was_playing_before_drag = False
            return
        try:
            self.was_playing_before_drag = (
                not self.player.pause
                and not bool(getattr(self.player, "eof_reached", False))
            )
            self.player.pause = True
        except Exception:
            self.was_playing_before_drag = False

    def _update_time_label(self, current_ms: float, duration_ms: float) -> None:
        """Update footer ``label_time`` immediately when the formatted text changes."""
        if not hasattr(self.ui, "label_time"):
            return
        max_ms = 48 * 3600 * 1000
        dur_ms = max(0, min(int(duration_ms), max_ms))

        def format_time(ms):
            ms = max(0, min(int(ms), max_ms))
            s = ms // 1000
            h = s // 3600
            m = (s % 3600) // 60
            s = s % 60
            if h > 0:
                return f"{h:02d}:{m:02d}:{s:02d}"
            return f"{m:02d}:{s:02d}"

        new_time_text = f"{format_time(current_ms)} / {format_time(dur_ms)}"
        if self.ui.label_time.text() != new_time_text:
            self.ui.label_time.setText(new_time_text)
            row = getattr(self, "_footer_controls_row", None)
            if row is not None and hasattr(row, "refresh_center"):
                row.refresh_center()

    def on_timeline_playhead_moved(self, position_ms: int) -> None:
        """Mirror playhead drag / jump onto ``label_time`` with zero MPV lag."""
        canvas = getattr(getattr(self, "custom_timeline", None), "canvas", None)
        duration_ms = int(getattr(canvas, "duration_ms", 0) or 0)
        if duration_ms <= 0 and hasattr(self, "_playback_duration_sec"):
            dur_sec = self._playback_duration_sec()
            if dur_sec is not None and dur_sec > 0:
                duration_ms = int(dur_sec * 1000)
        self._update_time_label(position_ms, duration_ms)

    def on_timeline_seek(self, position_ms):
        """ Commands MPV to jump. """
        if not hasattr(self, 'custom_timeline') or not self.custom_timeline.isEnabled():
            return
        canvas = getattr(self.custom_timeline, "canvas", None)
        if canvas is not None:
            ordered = (
                canvas.trim_controller.ordered_segments
                if canvas.trim_controller.has_multi_step_sequence
                else canvas.trim_controller.segments
            )
            self._get_trim_preview_controller().notify_manual_seek(
                float(position_ms), ordered
            )
        if self._safe_mpv_seek(position_ms / 1000.0):
            self._ignore_playback_stall(0.6)

    def on_timeline_release(self):
        """ Triggered when the user releases the mouse button after dragging. """
        if not self._mpv_has_media():
            return
        try:
            if getattr(self, 'was_playing_before_drag', False):
                self.player.pause = False
            if hasattr(self, 'is_muted'):
                self.player.mute = self.is_muted
        except Exception:
            pass

    def skip_backward(self):
        """ Rewind 15 seconds using the Independent Timeline Engine """
        if not hasattr(self, 'custom_timeline') or not self.custom_timeline.isEnabled(): return
        new_time = self.custom_timeline.visual_ms - 15000
        self.custom_timeline.force_jump(new_time)

    def skip_forward(self):
        """ Skips 15 seconds forward using the Independent Timeline Engine """
        if not hasattr(self, 'custom_timeline') or not self.custom_timeline.isEnabled(): return
        new_time = self.custom_timeline.visual_ms + 15000
        self.custom_timeline.force_jump(new_time)

    def get_effective_duration(self):
        """Calculates the real duration of the video (or sum of trim segments when Trim is active)."""
        if hasattr(self, 'custom_timeline') and self.custom_timeline.is_trim_mode:
            total_ms = self.custom_timeline.trim_model.total_duration_ms
            if total_ms > 0:
                return max(0.1, total_ms / 1000.0)
            return max(
                0.1,
                (self.custom_timeline.trim_end_ms - self.custom_timeline.trim_start_ms) / 1000.0,
            )
        return getattr(self, 'current_clip_duration_sec', 0)

    def on_trim_changed(self, start_ms, end_ms):
        """ Fires when trim handles move or trim mode toggles — defer heavy UI work. """
        if getattr(self, '_loading_queue_job', False):
            return
        timer = getattr(self, '_trim_side_effects_timer', None)
        if timer is None:
            timer = QTimer(self.ui)
            timer.setSingleShot(True)
            timer.timeout.connect(self._run_trim_side_effects)
            self._trim_side_effects_timer = timer
        timer.start(0)

    def _run_trim_side_effects(self) -> None:
        if getattr(self, '_loading_queue_job', False):
            return
        self.update_final_setup(trim_only=True)
        if hasattr(self, '_persist_trim_for_current_clip'):
            self._persist_trim_for_current_clip()
        if hasattr(self.ui, 'combo_quality') and "Target File Size" in self.ui.combo_quality.currentText():
            self.setup_dynamic_slider()

    def _clear_timeline_clip_overlays(self):
        """Drop clip-specific trim, markers, and hover preview when switching media."""
        if not hasattr(self, 'custom_timeline'):
            return
        tl = self.custom_timeline
        preview_ctrl = getattr(self, "_trim_preview_controller", None)
        if preview_ctrl is not None:
            preview_ctrl.reset()
        tl.canvas.set_repeat_clip(None)
        prev_suppress = getattr(self, "_suppress_trim_state_side_effects", False)
        self._suppress_trim_state_side_effects = True
        try:
            tl.disable_trim_mode(record_undo=False, clear_history=True)
        finally:
            self._suppress_trim_state_side_effects = prev_suppress
        if hasattr(tl, 'preview_widget'):
            tl.preview_widget.hide()
            tl.preview_widget.clear_for_new_media()
        canvas = tl.canvas
        canvas.markers.clear()
        canvas.mode_segments = []
        canvas.clip_ranges = []
        canvas.current_app_id = None
        canvas.current_json_path = None
        canvas.current_clip_path = None
        canvas.current_offset_ms = 0
        canvas.rendered_media_path = None
        canvas._hover_preview_bucket = -1
        if hasattr(canvas, "notify_markers_changed"):
            canvas.notify_markers_changed(animate=True)
        else:
            canvas.update()

    def _begin_preview_switch(self, *, stop_player: bool = True) -> int:
        """Pause MPV and stop background workers before loading another file."""
        self._media_switch_gen = getattr(self, "_media_switch_gen", 0) + 1
        self._preview_switch_finished_gen = None
        self._thumb_batch_started_key = None
        self._stop_timeline_markers_worker()
        self._clear_timeline_clip_overlays()

        if hasattr(self, "thumb_thread") and self.thumb_thread and self.thumb_thread.isRunning():
            self._stop_timeline_thumb_batch()

        if hasattr(self, "custom_timeline") and hasattr(self.custom_timeline, "canvas"):
            sniper = getattr(self.custom_timeline.canvas, "sniper", None)
            if sniper:
                sniper.kill_worker()

        if hasattr(self, "player") and self.player:
            try:
                if hasattr(self, "custom_timeline"):
                    self.custom_timeline.canvas.sync_repeat_player(self.player, None)
            except Exception:
                pass
            if stop_player:
                try:
                    self.player.pause = True
                except Exception:
                    pass
                # Drop the previous demuxer immediately so the last frame cannot linger
                # under the blank page while the next clip opens.
                try:
                    self.player.command("stop")
                except Exception:
                    try:
                        self.player.stop()
                    except Exception:
                        pass

        if hasattr(self, "custom_timeline"):
            try:
                # Drop stale length so deferred related-clip seek cannot force_jump
                # against the previous clip's duration (clamp-to-end on reopen).
                self.custom_timeline.set_duration(0)
                # Hard-reset the stick — set_vlc_time alone used to no-op while
                # paused (1 FPS pause fix) and left the playhead at the old end.
                canvas = getattr(self.custom_timeline, "canvas", None)
                if canvas is not None:
                    canvas.visual_ms = 0.0
                    canvas.target_ms = 0.0
                    canvas.is_playing = False
                    canvas.vlc_last_update_time = time.perf_counter()
                else:
                    self.custom_timeline.set_vlc_time(0, False)
            except Exception:
                pass
        # Duration will be re-applied when the new media reports length.
        if hasattr(self, "current_clip_duration_sec"):
            self.current_clip_duration_sec = 0.0

        return self._media_switch_gen

    def _finish_preview_switch(self, switch_gen: int | None = None) -> None:
        """Clear the switching gate and apply deferred trim once duration is ready."""
        current_gen = getattr(self, "_media_switch_gen", 0)
        if switch_gen is not None and switch_gen != current_gen:
            return
        if self._first_frame_probe_pending(current_gen):
            return  # The 800ms safety callback must not restart synchronous polling.
        if getattr(self, "_preview_switch_finished_gen", None) == current_gen:
            return
        self._preview_switch_finished_gen = current_gen
        was_awaiting = bool(getattr(self, "_awaiting_first_frame", False))
        # Soft 800ms finish (and watchdog) must clear BOTH gates — awaiting alone
        # still blocks seeks, same-clip spam guards, and related-clip open.
        self._awaiting_first_frame = False
        if hasattr(self, "custom_timeline"):
            self.custom_timeline.setEnabled(True)
        self._is_switching = False
        if was_awaiting:
            logging.debug(
                "Preview switch finished while first-frame still pending (gen=%s)",
                switch_gen,
            )
            if hasattr(self, "video_stack") and hasattr(self.ui, "video_container"):
                try:
                    self.video_stack.setCurrentWidget(self.ui.video_container)
                except Exception:
                    pass
            self._kick_linux_embed_surface()
            if sys.platform != "win32":
                QTimer.singleShot(0, self._kick_linux_embed_surface)
        if hasattr(self, "clear_clip_open_loading"):
            if getattr(self, "_clip_open_completion_gen", None) != getattr(self, "_media_switch_gen", 0):
                self.clear_clip_open_loading()
        has_trim = bool(getattr(self, "_pending_trim_restore", None))
        if has_trim:
            QTimer.singleShot(50, self._deferred_apply_trim_restore)
        elif hasattr(self, "_loading_queue_job"):
            self._loading_queue_job = False
        # Related-clip screenshot seek — after first frame (and after trim restore).
        # Arm once: reveal + 800ms safety both call finish; don't stack seek chains.
        if getattr(self, "_pending_open_seek", None) and not getattr(
            self, "_open_seek_timer_armed", False
        ):
            self._open_seek_timer_armed = True
            QTimer.singleShot(
                150 if has_trim else 50, self._deferred_apply_open_seek
            )
        # Re-push preview zoom — mpv may have reset pan/zoom on the new file.
        try:
            from steempeg.ui.player_zoom_chrome import apply_preview_zoom

            apply_preview_zoom(self)
        except Exception:
            pass
        # Health badge / quality populate after first paint — markers load in parallel.
        self._flush_deferred_clip_open_work(switch_gen)

    def _playback_duration_sec(self):
        """Clip length from MPD for DASH; MPV/ffprobe for exported rendered files."""
        if getattr(self, "_rendered_media_path", None):
            return self._resolved_rendered_duration_sec()

        clip_dur = getattr(self, "current_clip_duration_sec", None)
        if clip_dur and is_sane_media_duration(clip_dur):
            return float(clip_dur)
        try:
            dur = self.player.duration
            if is_sane_media_duration(dur):
                return float(dur)
        except Exception:
            pass
        return None

    def _resolved_rendered_duration_sec(self) -> float | None:
        """Duration for a flat export — trust the file, not trim/source sidecar guesses.

        Old companions often stored trim/source length as ``duration_sec``, which made
        the purple bar longer/shorter than playable media for every Rendered clip.
        """
        path = getattr(self, "_rendered_media_path", None)
        if not path:
            return None

        cache = getattr(self, "_rendered_duration_cache", None)
        if cache and cache[0] == os.path.normpath(path):
            return cache[1]

        meta = load_rendered_companion_meta(
            path, cache_dir=getattr(self, "cache_dir", None)
        ) or {}

        def _diverge(a: float, b: float) -> bool:
            diff = abs(a - b)
            if diff <= 0.75:
                return False
            return diff > max(0.75, min(a, b) * 0.02)

        # 1) Probe the file (stream first via ffprobe).
        probed = probe_media_duration_sec(path)

        # 2) MPV duration once ready — reject frozen-tail inflation vs probe.
        mpv_dur = None
        try:
            dur = self.player.duration
            if is_sane_media_duration(dur):
                mpv_dur = float(dur)
        except Exception:
            pass

        if probed is not None:
            if mpv_dur is not None and _diverge(probed, mpv_dur) and mpv_dur > probed:
                val = probed
            else:
                val = probed
            self._rendered_duration_cache = (os.path.normpath(path), val)
            return val

        if mpv_dur is not None:
            self._rendered_duration_cache = (os.path.normpath(path), mpv_dur)
            return mpv_dur

        # 3) Companion duration_sec only as last resort (may be a trim/source guess).
        meta_dur = meta.get("duration_sec")
        if is_sane_media_duration(meta_dur):
            val = float(meta_dur)
            self._rendered_duration_cache = (os.path.normpath(path), val)
            return val

        clip_path = (meta.get("clip_path") or "").strip()
        if clip_path:
            src_dur = duration_from_source_clip(clip_path)
            if src_dur is not None:
                self._rendered_duration_cache = (os.path.normpath(path), src_dur)
                return src_dur

        clip_dur = getattr(self, "current_clip_duration_sec", None)
        if is_sane_media_duration(clip_dur):
            return float(clip_dur)
        return None

    def _apply_playback_duration(self, duration_sec: float) -> None:
        if not is_sane_media_duration(duration_sec):
            return
        self.current_clip_duration_sec = float(duration_sec)
        if hasattr(self, "custom_timeline"):
            self.custom_timeline.set_duration(int(duration_sec * 1000))
        # Target File Size may have been picked before duration arrived — finish the plan.
        try:
            q = ""
            if hasattr(self, "ui") and hasattr(self.ui, "combo_quality"):
                q = self.ui.combo_quality.currentText() or ""
            if (
                "Target File Size" in q
                and self._desktop_queue_settings_job() is None
                and hasattr(self, "setup_dynamic_slider")
            ):
                self.setup_dynamic_slider()
        except Exception:
            pass
        # Steam clip: MPV/XML may report length after the open stack deferred thumbs.
        if not getattr(self, "_rendered_media_path", None):
            clip = getattr(self, "_preview_clip_path", None)
            if clip and hasattr(self, "_maybe_start_thumbs_after_quality"):
                self._maybe_start_thumbs_after_quality(clip)
            if clip and hasattr(self, "_fill_missing_clip_row_duration"):
                is_unverified_dead = (
                    hasattr(self, "_clip_is_dead")
                    and self._clip_is_dead(clip)
                    and not (hasattr(self, "_is_clip_cured") and self._is_clip_cured(clip))
                )
                if not is_unverified_dead:
                    self._fill_missing_clip_row_duration(clip, float(duration_sec))

    def _poll_rendered_media_duration(self, file_path: str, switch_gen: int, attempt: int = 0) -> None:
        """MPV often reports duration a few hundred ms after play — poll before hover preview."""
        if switch_gen != getattr(self, "_media_switch_gen", 0):
            return
        if getattr(self, "_active_play_media_path", None) != file_path:
            return

        from steempeg.ui.library.rendered_library import RENDERED_AUDIO_EXTS

        duration_sec = 0.0
        resolved = self._resolved_rendered_duration_sec()
        if resolved is not None:
            duration_sec = resolved
        else:
            try:
                dur = self.player.duration
                if is_sane_media_duration(dur):
                    duration_sec = float(dur)
            except Exception:
                pass

        if duration_sec >= 1.0:
            self._apply_playback_duration(duration_sec)
            if getattr(self, "_pending_trim_restore", None):
                QTimer.singleShot(0, self._deferred_apply_trim_restore)
            ext = os.path.splitext(file_path)[1].lower()
            if ext in RENDERED_AUDIO_EXTS:
                if hasattr(self, "custom_timeline"):
                    self.custom_timeline.thumb_dir = None
            else:
                abs_path = os.path.abspath(file_path).replace("\\", "/")
                self._start_timeline_thumb_batch(abs_path, duration_sec)
            if hasattr(self, "custom_timeline"):
                self.custom_timeline.setEnabled(True)
            # Duration can be known before a decoded frame. Clearing awaiting
            # here cancels the reveal timer and leaves the native embed parked
            # behind video_blank_frame. Reveal/finish own the switch gates.
            if hasattr(self.ui, "btn_play"):
                self._sync_play_button_icon()
            return

        if attempt < 10:
            QTimer.singleShot(120, lambda: self._poll_rendered_media_duration(file_path, switch_gen, attempt + 1))
        else:
            resolved = self._resolved_rendered_duration_sec()
            if resolved is not None and resolved >= 1.0:
                self._apply_playback_duration(resolved)
                if getattr(self, "_pending_trim_restore", None):
                    QTimer.singleShot(0, self._deferred_apply_trim_restore)
                ext = os.path.splitext(file_path)[1].lower()
                if ext not in RENDERED_AUDIO_EXTS:
                    abs_path = os.path.abspath(file_path).replace("\\", "/")
                    self._start_timeline_thumb_batch(abs_path, resolved)
