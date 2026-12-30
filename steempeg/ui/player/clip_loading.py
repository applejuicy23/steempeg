"""Clip/media opening, remux scheduling, loading indicators, and MPV UI sync tick."""
from __future__ import annotations

import logging
import os
import sys
import time
from PySide6.QtCore import Qt, QTimer
from steempeg.core.dash import health
from steempeg.core.rendered_media import is_sane_media_duration, probe_media_duration_sec
from steempeg.ui.message_dialog import steempeg_warning


class PlayerClipLoadingMixin:
    """Mixin slice extracted from ``steempeg.ui.player.controller.PlayerMixin``."""

    def schedule_play_media_file(
        self,
        file_path: str,
        delay_ms: int = 60,
        *,
        trim_restore=None,
        remount: bool = False,
    ):
        """Debounce rendered-file preview so rapid grid clicks don't wedge MPV."""
        if not file_path:
            return
        # Paint % immediately (debounce still delays MPV) — same energy as Clips.
        if hasattr(self, "set_clip_open_loading"):
            self.set_clip_open_loading(file_path, percent=12)
            grid = getattr(self, "grid_rendered", None)
            if grid is not None:
                try:
                    grid.viewport().repaint()
                except RuntimeError:
                    pass
        if not hasattr(self, "_rendered_play_timer"):
            self._rendered_play_timer = QTimer(self.ui)
            self._rendered_play_timer.setSingleShot(True)
            self._rendered_play_timer.timeout.connect(self._flush_scheduled_media_play)
        self._pending_rendered_play_path = file_path
        self._pending_rendered_play_options = (trim_restore, bool(remount))
        self._rendered_play_timer.start(delay_ms)

    def _flush_scheduled_media_play(self):
        path = getattr(self, "_pending_rendered_play_path", None)
        trim_restore, remount = getattr(self, "_pending_rendered_play_options", (None, False))
        if path and os.path.isfile(path):
            self.play_media_file(path, trim_restore=trim_restore, remount=remount)

    def play_media_file(
        self,
        file_path: str,
        *,
        trim_restore=None,
        remount: bool = False,
    ):
        """Play a plain exported media file (mp4, mp3, etc.) in the preview player."""
        if not file_path or not os.path.isfile(file_path):
            return
        pending_salvage = getattr(self, "_salvage_verify_pending", None)
        if pending_salvage and os.path.normpath(str(pending_salvage)) != os.path.normpath(file_path):
            if hasattr(self, "_cancel_salvage_verification_timer"):
                self._cancel_salvage_verification_timer(clear_pending=True)

        # Same export already on screen — keep position (tab restore / re-select).
        # A Steam clip in between clears the rendered path, so this must not
        # trust a leftover ``_active_play_media_path``.
        if not remount and self._rendered_export_is_current(file_path):
            logging.debug(
                "Rendered play skipped (already open): %s", file_path
            )
            self._preview_clip_path = file_path
            self._rendered_media_path = file_path
            if hasattr(self, "clear_clip_open_loading"):
                self.clear_clip_open_loading()
            return
        self._close_desktop_queue_settings()

        if hasattr(self, "get_rendered_health_report"):
            report = self.get_rendered_health_report(file_path)
            if report.level == health.ClipHealth.DEAD:
                logging.warning(
                    "Blocked dead rendered file playback: %s — %s",
                    file_path,
                    report.issues,
                )
                if hasattr(self, "clear_clip_open_loading"):
                    self.clear_clip_open_loading()
                self._preview_clip_path = file_path
                self._rendered_media_path = file_path
                self._active_play_media_path = None
                # Stuck open-gates must not swallow Close on the next click.
                self._is_switching = False
                self._awaiting_first_frame = False
                self._clear_player_surface()
                if hasattr(self, "_reset_player_placeholder_default"):
                    self._reset_player_placeholder_default()
                # Keep header close (X) — poster is idle but this export is still selected.
                if hasattr(self, "set_player_header_clip_controls_visible"):
                    self.set_player_header_clip_controls_visible(True)
                if hasattr(self, "update_clip_health_button"):
                    self.update_clip_health_button()
                detail = (
                    "; ".join(report.issues[:3])
                    if report.issues
                    else "File cannot be opened."
                )
                steempeg_warning(
                    self.ui,
                    "Unplayable export",
                    "This rendered file is damaged or incomplete and cannot be played.",
                    detail=f"{detail}\n\nRe-render from the source clip, or delete this file.",
                )
                return

        from steempeg.core.rendered_media import load_markers_sidecar, markers_to_canvas

        switch_gen = self._begin_preview_switch(stop_player=False)
        self._preview_switch_gen = switch_gen
        self._is_switching = True
        self._force_pause = False
        self.current_clip_duration_sec = 0
        self._active_play_media_path = file_path
        self._preview_clip_path = file_path
        self._rendered_media_path = file_path
        try:
            from steempeg.ui.player_zoom_chrome import reset_preview_zoom

            reset_preview_zoom(self)
        except Exception:
            pass
        self._rendered_duration_cache = None
        self._pending_trim_restore = trim_restore if isinstance(trim_restore, dict) else None
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()
        self._current_mpd_abs_path = None
        self._eof_rewind_pending = 0
        self._restart_from_eof = False

        if hasattr(self, "custom_timeline"):
            canvas = self.custom_timeline.canvas
            if self._pending_trim_restore is None:
                canvas.disable_trim_mode(record_undo=False, clear_history=True)
                if hasattr(self, "_set_trim_button_active"):
                    self._set_trim_button_active(False)
                if hasattr(self, "_loading_queue_job"):
                    self._loading_queue_job = False
            canvas.rendered_media_path = file_path
            if hasattr(self, "cache_dir"):
                canvas._markers_cache_dir = self.cache_dir
                sniper = getattr(canvas, "sniper", None)
                if sniper is not None:
                    sniper.cache_dir = self.cache_dir
                sidecar_entries = load_markers_sidecar(self.cache_dir, file_path)
                canvas.markers.extend(markers_to_canvas(sidecar_entries))
            if hasattr(canvas, "notify_markers_changed"):
                canvas.notify_markers_changed(reveal=True)
            else:
                canvas.update()

        self.ui.video_container.setStyleSheet("background-color: transparent;")
        self._awaiting_first_frame = True
        if hasattr(self, "video_stack") and hasattr(self, "video_blank_frame"):
            self.video_stack.setCurrentWidget(self.video_blank_frame)
        if hasattr(self, "set_player_header_clip_controls_visible"):
            self.set_player_header_clip_controls_visible(True)
        if hasattr(self, "custom_timeline"):
            self.custom_timeline.setEnabled(True)

        abs_path = os.path.abspath(file_path).replace("\\", "/")

        if hasattr(self, "custom_timeline"):
            # Drop any DASH sniper override from a prior Steam clip preview.
            self.custom_timeline.sniper_source_path = ""
            self.custom_timeline.current_video_path = abs_path
            self.custom_timeline.thumb_dir = None
            self.custom_timeline.set_duration(0)

        logging.info("MPV play file: %s", abs_path)
        self._playback_last_time_pos = None
        self._playback_stall_since = None
        self._ignore_playback_stall(0.35)

        # Open-% on the Rendered card (DASH remux path doesn't run for flat MP4).
        if hasattr(self, "set_clip_open_loading"):
            self.set_clip_open_loading(file_path, percent=28)
        if hasattr(self, "_nudge_clip_open_loading"):
            self._nudge_clip_open_loading(48)

        try:
            self._ensure_linux_mpv_vo()
            self.player.play(abs_path)
            self.player.pause = False
        except Exception as exc:
            logging.error("MPV play file failed for %s: %s", abs_path, exc)
            if hasattr(self, "clear_clip_open_loading"):
                self.clear_clip_open_loading()
            self._clear_preview_switch_gates()
            return

        # Probe file duration off the GUI thread so playback begins immediately.
        import threading

        def _probe_duration_bg(path: str = file_path, sg: int = switch_gen) -> None:
            seed_dur = probe_media_duration_sec(path)
            if not is_sane_media_duration(seed_dur):
                return
            ui_obj = getattr(self, "ui", None)

            def _apply(dur: float = float(seed_dur), p: str = path, g: int = sg) -> None:
                if g != getattr(self, "_media_switch_gen", 0):
                    return
                if self._norm_clip_path_key(getattr(self, "_active_play_media_path", None)) != self._norm_clip_path_key(p):
                    return
                if float(getattr(self, "current_clip_duration_sec", 0) or 0) <= 0:
                    self._apply_playback_duration(dur)
                    if self._pending_trim_restore is not None:
                        QTimer.singleShot(0, self._deferred_apply_trim_restore)
                self._rendered_duration_cache = (os.path.normpath(p), dur)
                if hasattr(self, "_nudge_clip_open_loading"):
                    self._nudge_clip_open_loading(60)

            if ui_obj is not None:
                QTimer.singleShot(0, ui_obj, _apply)
            else:
                QTimer.singleShot(0, _apply)

        threading.Thread(
            target=_probe_duration_bg, name="steempeg-media-dur", daemon=True
        ).start()

        try:
            from steempeg.ui.player import preview_quality as pq

            pq.reset_source_height_cache()
        except Exception:
            pass
        QTimer.singleShot(
            80, lambda g=switch_gen: self._apply_saved_preview_quality_to_player(switch_gen=g)
        )

        if hasattr(self, "custom_timeline") and hasattr(self.custom_timeline, "canvas"):
            self.custom_timeline.canvas.playback_speed = float(getattr(self.player, "speed", 1.0) or 1.0)

        self._clip_open_play_t0 = time.time()
        if hasattr(self, "_nudge_clip_open_loading"):
            self._nudge_clip_open_loading(70)
        self._first_frame_deadline = time.time() + 0.6
        self._start_first_frame_probe(switch_gen)
        QTimer.singleShot(16, self._reveal_video_when_ready)
        # Soft finish + hard watchdog — rendered path previously lacked both, so a
        # stale _preview_switch_gen from a prior Steam open could leave awaiting stuck.
        QTimer.singleShot(800, lambda g=switch_gen: self._finish_preview_switch(g))
        self._arm_preview_switch_watchdog(switch_gen)

        if hasattr(self, "thumb_thread") and self.thumb_thread and self.thumb_thread.isRunning():
            self._stop_timeline_thumb_batch()

        QTimer.singleShot(40, lambda: self._poll_rendered_media_duration(file_path, switch_gen))

        if hasattr(self.ui, "btn_play"):
            self._sync_play_button_icon(paused=False)

        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()

    def _rendered_export_is_current(self, file_path: str | None) -> bool:
        """True when this export is the file the player is actually showing.

        ``_active_play_media_path`` can outlive the export: opening a Steam clip
        clears ``_rendered_media_path`` and used to leave the old file stamped,
        so the first rendered card looked already open and ignored the click.
        """
        if not file_path:
            return False
        current = getattr(self, "_rendered_media_path", None)
        if not current:
            return False
        if getattr(self, "_is_switching", False) or getattr(
            self, "_awaiting_first_frame", False
        ):
            return False
        return self._norm_clip_path_key(file_path) == self._norm_clip_path_key(current)

    def _norm_clip_path_key(self, path: str | None) -> str:
        if not path:
            return ""
        try:
            return os.path.normcase(os.path.abspath(str(path)))
        except Exception:
            return str(path)

    def _is_clip_actively_previewing(self, clip_path: str) -> bool:
        """True when this Steam clip folder is already loaded and seekable.

        ``_active_play_media_path`` is only stamped for flat rendered exports —
        Steam/DASH previews never set it, so do not require it here (that made
        every Clips / Queue re-click look «idle» and remount).
        """
        if not clip_path:
            return False
        if getattr(self, "_rendered_media_path", None):
            return False
        if getattr(self, "_is_switching", False) or getattr(
            self, "_awaiting_first_frame", False
        ):
            return False
        want = self._norm_clip_path_key(clip_path)
        have = self._norm_clip_path_key(getattr(self, "_preview_clip_path", None))
        if not want or want != have:
            return False
        return bool(self._mpv_has_media())

    def _stash_pending_open_seek(self, clip_path: str, seek_sec: float | None) -> None:
        """Queue a related-clip seek for after the next preview first-frame."""
        if seek_sec is None or float(seek_sec) <= 0:
            self._pending_open_seek = None
            self._open_seek_timer_armed = False
            return
        key = self._norm_clip_path_key(clip_path)
        gen = int(getattr(self, "_open_seek_gen", 0)) + 1
        self._open_seek_gen = gen
        self._pending_open_seek = (key, float(seek_sec), gen)
        self._open_seek_timer_armed = False

    def _seek_active_clip_to_sec(self, seek_sec: float) -> bool:
        """Seek the already-loaded preview without remounting MPV (second Open related)."""
        if seek_sec is None or float(seek_sec) <= 0:
            return False
        if not self._mpv_has_media():
            return False
        if getattr(self, "_is_switching", False) or getattr(
            self, "_awaiting_first_frame", False
        ):
            return False
        dur = self._playback_duration_sec()
        target = float(seek_sec)
        if dur is not None and dur > 0:
            if target > float(dur) + 2.0:
                as_sec = target / 1000.0
                if 0.0 <= as_sec <= float(dur) + 1.0:
                    target = as_sec
                else:
                    logging.warning(
                        "Active-clip seek %.2fs past duration %.2fs — skipped",
                        target,
                        dur,
                    )
                    return False
            target = min(target, max(0.0, float(dur) - 0.05))
        if target <= 0:
            return False
        if hasattr(self, "custom_timeline") and dur and dur > 0:
            try:
                self.custom_timeline.set_duration(int(float(dur) * 1000))
            except Exception:
                pass
        self._ignore_playback_stall(1.0)
        timeline = getattr(self, "custom_timeline", None)
        if timeline is not None and hasattr(timeline, "force_jump"):
            timeline.force_jump(int(target * 1000))
            logging.info("Related-clip seek (active) to %.2fs", target)
            return True
        ok = self._safe_mpv_seek(target)
        if ok:
            logging.info("Related-clip seek (active) to %.2fs", target)
        return ok

    def clear_clip_open_loading(self) -> None:
        """Hide open-spinner on library cards and queue rows."""
        self._clip_open_completion_gen = None
        self._opening_clip_path = None
        self._clip_open_play_t0 = None
        self._clip_open_load_pct = -1
        self._hide_clip_open_loading_hosts()

    def _complete_clip_open_loading(self) -> None:
        """Show completion briefly without delaying playback or the next selection."""
        gen = getattr(self, "_media_switch_gen", 0)
        if getattr(self, "_clip_open_completion_gen", None) == gen:
            return
        if not getattr(self, "_clip_open_loading_hosts", None):
            return
        self._clip_open_completion_gen = gen
        self.update_clip_open_loading_progress(100)

        def hide_if_current():
            if (
                gen == getattr(self, "_media_switch_gen", 0)
                and getattr(self, "_clip_open_completion_gen", None) == gen
            ):
                self.clear_clip_open_loading()

        QTimer.singleShot(140, hide_if_current)

    def _hide_clip_open_loading_hosts(self) -> None:
        """Drop card/queue spinners without clearing the in-flight open path."""
        hosts = getattr(self, "_clip_open_loading_hosts", None)
        self._clip_open_loading_hosts = None
        if hosts:
            for host in hosts:
                try:
                    if hasattr(host, "set_loading"):
                        host.set_loading(False)
                except RuntimeError:
                    pass
            return
        grid = getattr(self, "grid_clips", None)
        if grid is not None:
            try:
                for i in range(grid.count()):
                    item = grid.item(i)
                    if item is None:
                        continue
                    card = grid.itemWidget(item)
                    if card is not None and hasattr(card, "set_loading"):
                        card.set_loading(False)
            except RuntimeError:
                pass
        grid_r = getattr(self, "grid_rendered", None)
        if grid_r is not None:
            try:
                for i in range(grid_r.count()):
                    item = grid_r.item(i)
                    if item is None:
                        continue
                    card = grid_r.itemWidget(item)
                    if card is not None and hasattr(card, "set_loading"):
                        card.set_loading(False)
            except RuntimeError:
                pass
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None:
            for card in getattr(panel, "_card_widgets", None) or ():
                if hasattr(card, "set_loading"):
                    try:
                        card.set_loading(False)
                    except RuntimeError:
                        pass
        sidebar = getattr(self, "_portable_queue_sidebar", None)
        if sidebar is not None:
            for row in getattr(sidebar, "_rows", {}).values():
                if hasattr(row, "set_loading"):
                    try:
                        row.set_loading(False)
                    except RuntimeError:
                        pass

    def _job_id_for_clip_open_loading(
        self, clip_path: str | None, job_id: str | None = None
    ) -> str | None:
        """Queue job id for open-spinner hosts — never reuse a stale selection.

        Explicit ``job_id=""`` / ``None`` with a non-queued path must not fall
        back to ``_selected_queue_job_id`` from a previous queue card.
        """
        if job_id is not None:
            jid = str(job_id).strip()
            if not jid:
                return None
            if clip_path and hasattr(self, "render_queue"):
                job = self.render_queue.get(jid)
                if job is None:
                    return None
                if os.path.normpath(job.clip_path or "") != os.path.normpath(
                    str(clip_path)
                ):
                    return None
            return jid
        if not clip_path:
            return None
        if hasattr(self, "_resolve_queue_job_for_library_clip"):
            job = self._resolve_queue_job_for_library_clip(clip_path)
            return str(job.id) if job is not None else None
        return None

    def _attach_library_open_loading_host(
        self, clip_path: str | None, *, percent: int | None, hosts: list
    ) -> None:
        """Ensure the Clips / Rendered ClipCard for ``clip_path`` is a loading host."""
        key = self._norm_clip_path_key(clip_path)
        if not key:
            return
        # Already bound and spinning.
        for host in hosts:
            if getattr(host, "_job_id", None):
                continue
            try:
                if hasattr(host, "is_loading") and host.is_loading():
                    return
            except RuntimeError:
                continue
        pct = 0 if percent is None else percent
        # Prefer current progress if the open is mid-flight.
        last = int(getattr(self, "_clip_open_load_pct", -1) or -1)
        if last >= 0:
            pct = last
        for grid_name in ("grid_clips", "grid_rendered"):
            grid = getattr(self, grid_name, None)
            if grid is None:
                continue
            try:
                for i in range(grid.count()):
                    item = grid.item(i)
                    if item is None:
                        continue
                    path = item.data(Qt.UserRole + 1)
                    if self._norm_clip_path_key(path) != key:
                        continue
                    card = grid.itemWidget(item)
                    if card is not None and hasattr(card, "set_loading"):
                        card.set_loading(True, percent=pct)
                        if card not in hosts:
                            hosts.insert(0, card)
                    return
            except RuntimeError:
                pass

    def _attach_queue_open_loading_hosts(
        self, jid: str, *, percent: int | None, hosts: list
    ) -> None:
        """Append Render Queue / Portable sidebar hosts for ``jid`` into ``hosts``."""
        pct = 0 if percent is None else percent
        last = int(getattr(self, "_clip_open_load_pct", -1) or -1)
        if last >= 0:
            pct = last
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None:
            for card in getattr(panel, "_card_widgets", None) or ():
                if getattr(card, "_job_id", None) == jid and hasattr(card, "set_loading"):
                    try:
                        card.set_loading(True, percent=pct)
                        hosts.append(card)
                    except RuntimeError:
                        pass
        sidebar = getattr(self, "_portable_queue_sidebar", None)
        if sidebar is not None:
            row = getattr(sidebar, "_rows", {}).get(jid)
            if row is not None and hasattr(row, "set_loading"):
                try:
                    row.set_loading(True, percent=pct)
                    hosts.append(row)
                except RuntimeError:
                    pass

    def _reconcile_clip_open_loading_hosts(
        self,
        *,
        job_id: str | None,
        percent: int | None = None,
        clip_path: str | None = None,
    ) -> None:
        """Re-bind library + queue hosts after highlight / panel rebuild."""
        jid = str(job_id).strip() if job_id else ""
        hosts = list(getattr(self, "_clip_open_loading_hosts", None) or [])
        kept: list = []
        for host in hosts:
            hid = getattr(host, "_job_id", None)
            if hid:
                if not jid or str(hid) != jid:
                    try:
                        if hasattr(host, "set_loading"):
                            host.set_loading(False)
                    except RuntimeError:
                        pass
                    continue
            kept.append(host)
        path = clip_path or getattr(self, "_opening_clip_path", None)
        self._attach_library_open_loading_host(path, percent=percent, hosts=kept)
        if jid and not any(getattr(h, "_job_id", None) == jid for h in kept):
            self._attach_queue_open_loading_hosts(jid, percent=percent, hosts=kept)
        self._clip_open_loading_hosts = kept or None

    def set_clip_open_loading(
        self,
        clip_path: str | None = None,
        *,
        job_id: str | None = None,
        percent: int | None = None,
    ) -> None:
        """Show spinner on the clip/queue banner that is opening into the player."""
        key = self._norm_clip_path_key(clip_path)
        jid = self._job_id_for_clip_open_loading(clip_path, job_id)
        # Same clip already spinning (deferred preview painted early) — keep it,
        # but still re-bind library + queue hosts (highlight / rebuild can drop them).
        if (
            key
            and key == self._norm_clip_path_key(getattr(self, "_opening_clip_path", None))
        ):
            if percent is not None and hasattr(self, "update_clip_open_loading_progress"):
                self.update_clip_open_loading_progress(percent)
            self._reconcile_clip_open_loading_hosts(
                job_id=jid, percent=percent, clip_path=clip_path
            )
            return

        self.clear_clip_open_loading()
        # clear_clip_open_loading nulls this — restore so in-flight open is trackable.
        if clip_path:
            self._opening_clip_path = clip_path
        hosts: list = []
        if key:
            self._attach_library_open_loading_host(
                clip_path, percent=percent, hosts=hosts
            )

        if jid:
            self._attach_queue_open_loading_hosts(jid, percent=percent, hosts=hosts)
        self._clip_open_loading_hosts = hosts or None

    def update_clip_open_loading_progress(self, percent: int | None) -> None:
        """Update % on whichever card is currently showing the open spinner."""
        if percent is None:
            return
        pct = max(0, min(100, int(percent)))
        last = int(getattr(self, "_clip_open_load_pct", -1) or -1)
        if pct < last:
            return
        self._clip_open_load_pct = pct
        hosts = getattr(self, "_clip_open_loading_hosts", None)
        if hosts:
            alive = []
            for host in hosts:
                try:
                    if hasattr(host, "is_loading") and not host.is_loading():
                        continue
                    if hasattr(host, "set_loading_progress"):
                        host.set_loading_progress(pct)
                    alive.append(host)
                except RuntimeError:
                    continue
            self._clip_open_loading_hosts = alive or None
            return
        # Fallback: full scan (hosts unset / rebuilt mid-open).
        for grid_name in ("grid_clips", "grid_rendered"):
            grid = getattr(self, grid_name, None)
            if grid is None:
                continue
            try:
                for i in range(grid.count()):
                    item = grid.item(i)
                    if item is None:
                        continue
                    card = grid.itemWidget(item)
                    if card is not None and getattr(card, "is_loading", lambda: False)():
                        if hasattr(card, "set_loading_progress"):
                            card.set_loading_progress(pct)
            except RuntimeError:
                pass
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None:
            for card in getattr(panel, "_card_widgets", None) or ():
                if getattr(card, "is_loading", lambda: False)():
                    if hasattr(card, "set_loading_progress"):
                        try:
                            card.set_loading_progress(pct)
                        except RuntimeError:
                            pass
        sidebar = getattr(self, "_portable_queue_sidebar", None)
        if sidebar is not None:
            for row in getattr(sidebar, "_rows", {}).values():
                if getattr(row, "is_loading", lambda: False)():
                    if hasattr(row, "set_loading_progress"):
                        try:
                            row.set_loading_progress(pct)
                        except RuntimeError:
                            pass

    def _nudge_clip_open_loading(self, percent: int) -> None:
        if hasattr(self, "update_clip_open_loading_progress"):
            self.update_clip_open_loading_progress(percent)

    def generate_and_play_preview(
        self, clip_path=None, trim_restore=None, force=False, mpd_override=None,
        remount=False,
    ):
        """ Instantly loads and plays the Steam .mpd playlist using MPV. No proxy needed!

        force=True bypasses the dead-clip guard for a best-effort "salvage" preview
        (may show corrupted video, audio only, or nothing — entirely on the user).
        remount=True restarts MPV even if the same folder is already opening.
        mpd_override plays a specific manifest directly (used for salvage manifests
        that the health/discovery scanners intentionally ignore)."""
        self._close_desktop_queue_settings()
        self._rendered_media_path = None
        # A previous export leaves this set. The rendered-grid click guard treats
        # it as «already playing», so that file would not open again.
        self._active_play_media_path = None
        if clip_path is None:
            if not hasattr(self.ui, 'table_clips') or self.ui.table_clips.currentRow() < 0:
                return
            clip_path = self.ui.table_clips.item(self.ui.table_clips.currentRow(), 0).data(Qt.UserRole)

        if not clip_path or not os.path.isdir(clip_path):
            return
        pending_salvage = getattr(self, "_salvage_verify_pending", None)
        if pending_salvage and os.path.normpath(str(pending_salvage)) != os.path.normpath(clip_path):
            if hasattr(self, "_cancel_salvage_verification_timer"):
                self._cancel_salvage_verification_timer(clear_pending=True)

        if hasattr(self, "_is_valid_clip_path") and not self._is_valid_clip_path(clip_path):
            logging.warning("Ignored invalid clip preview path: %s", clip_path)
            return

        # Drop a stale related-clip seek if this open is for a different folder.
        pending_seek = getattr(self, "_pending_open_seek", None)
        if pending_seek:
            want_key = self._norm_clip_path_key(clip_path)
            try:
                if pending_seek[0] != want_key:
                    self._pending_open_seek = None
                    self._open_seek_timer_armed = False
            except (TypeError, IndexError):
                self._pending_open_seek = None
                self._open_seek_timer_armed = False

        # Spam-click while this same open is already in flight — don't restart MPV/remux.
        # Pending related-clip seek (if any) is kept and applied when finish fires.
        want = self._norm_clip_path_key(clip_path)
        opening = self._norm_clip_path_key(getattr(self, "_opening_clip_path", None))
        if (
            want
            and want == opening
            and not mpd_override
            and not force
            and not remount
            and (
                getattr(self, "_is_switching", False)
                or getattr(self, "_awaiting_first_frame", False)
            )
        ):
            logging.info(
                "Preview skipped (open already in flight): %s "
                "(switching=%s awaiting=%s)",
                clip_path,
                bool(getattr(self, "_is_switching", False)),
                bool(getattr(self, "_awaiting_first_frame", False)),
            )
            return

        self._opening_clip_path = clip_path
        self._preview_clip_path = clip_path
        try:
            from steempeg.ui.player_zoom_chrome import reset_preview_zoom

            reset_preview_zoom(self)
        except Exception:
            pass
        # Raw clip is active now — re-show dash/settings only when dock was hidden
        # (Screenshots / rendered-only). Skip geometry churn while already open.
        if hasattr(self, "_sync_library_mode_chrome"):
            if not getattr(self, "_render_dock_visible", False):
                self._sync_library_mode_chrome()
        self.set_clip_open_loading(clip_path, job_id=None)

        if hasattr(self, "get_clip_health_report"):
            report = self.get_clip_health_report(clip_path)
            logging.info(
                "Preview request: %s — health=%s issues=%s",
                clip_path,
                report.level.name,
                report.issues,
            )
            already_salvaged = (
                hasattr(self, "_is_salvaged_clip") and self._is_salvaged_clip(clip_path)
            )
            if report.level == health.ClipHealth.DEAD and not force and not already_salvaged:
                if (
                    hasattr(self, "_is_clip_cured")
                    and self._is_clip_cured(clip_path)
                    and hasattr(self, "_is_salvage_auto_play")
                    and self._is_salvage_auto_play(clip_path)
                    and hasattr(self, "force_play_dead_clip")
                ):
                    self.force_play_dead_clip(clip_path, skip_confirm=True, skip_verify=True)
                    return
                logging.warning("Blocked dead clip preview: %s", clip_path)
                self._preview_clip_path = clip_path
                self._selected_queue_job_id = None
                if hasattr(self, "clear_clip_open_loading"):
                    self.clear_clip_open_loading()
                self._is_switching = False
                self._awaiting_first_frame = False
                self._clear_player_surface()
                if hasattr(self, '_reset_player_placeholder_default'):
                    self._reset_player_placeholder_default()
                # Keep Close — user must be able to dismiss a Dead / blocked clip.
                if hasattr(self, "set_player_header_clip_controls_visible"):
                    self.set_player_header_clip_controls_visible(True)
                if hasattr(self.ui, 'btn_start'):
                    if hasattr(self, "_sync_start_render_enabled"):
                        self._sync_start_render_enabled()
                    else:
                        self.ui.btn_start.setEnabled(False)
                if hasattr(self, 'update_playback_badge'):
                    self.update_playback_badge()
                if hasattr(self, 'update_clip_health_button'):
                    self.update_clip_health_button()

                # Dead, but not necessarily hopeless: offer a salvage attempt instead
                # of a dead-end warning. Yes -> force_play_dead_clip (shows its own
                # disclaimer + rebuilds a manifest). No -> stay blocked.
                issues = report.issues[:6]
                from steempeg.ui.dead_clip_dialogs import DeadClipOfferDialog, dialog_theme

                offer = DeadClipOfferDialog(issues, parent=self.ui, **dialog_theme(self))
                try:
                    accepted = bool(offer.exec() and offer.accepted_yes)
                finally:
                    offer.deleteLater()
                if accepted and hasattr(self, "force_play_dead_clip"):
                    self.force_play_dead_clip(clip_path)
                return

        self._pending_trim_restore = trim_restore

        # Clear previous clip chrome immediately (trim/markers/last frame).
        switch_gen = self._begin_preview_switch(stop_player=False)
        self._preview_switch_gen = switch_gen
        self._is_switching = True
        self._force_pause = False

        # Blank page before open so the old picture cannot linger.
        self.ui.video_container.setStyleSheet("background-color: transparent;")
        self._awaiting_first_frame = True
        if hasattr(self, "video_stack") and hasattr(self, "video_blank_frame"):
            self.video_stack.setCurrentWidget(self.video_blank_frame)

        # Markers first — find+parse off-thread while UI still walks MPD / health.
        # Waiting until after play left pins 1–2s behind an already-running video.
        self._start_timeline_markers_load_early(switch_gen, clip_path, "")

        # 2. GET THE CLIP FOLDER PATH
        
        # STEP 1: FIND THE VIDEO FOLDER
        all_mpds = [mpd_override] if mpd_override else self.get_all_mpd_paths(clip_path)
        if not all_mpds:
            logging.warning("No MPD found for clip: %s", clip_path)
            self._stop_player_if_active()
            self._clear_preview_switch_gates()
            self._pending_open_seek = None
            self._open_seek_timer_armed = False
            if hasattr(self, "clear_clip_open_loading"):
                self.clear_clip_open_loading()
            return

        mpd_path = all_mpds[0]
        abs_path = os.path.abspath(mpd_path).replace("\\", "/")

        # Linux: remux Steam .mpd when demux is missing (or quality gear needs encode).
        from steempeg.core.dash.mpd_playback import (
            existing_playback_cache_for_play,
            should_remux_mpd_for_playback,
        )

        pending_remux = False
        early_play_path = abs_path
        remux_qid, remux_h = self._remux_preview_quality_args()
        if should_remux_mpd_for_playback(remux_qid) and abs_path.lower().endswith(".mpd"):
            cached = existing_playback_cache_for_play(abs_path, quality_id=remux_qid)
            if cached:
                early_play_path = cached.replace("\\", "/")
                self._current_remux_quality_id = remux_qid
            else:
                pending_remux = True
                # Remux in background; play as soon as the file grows. Banner % tracks bytes.
                self._start_clip_remux_async(
                    switch_gen,
                    abs_path,
                    clip_path,
                    quality_id=remux_qid,
                    max_height=remux_h,
                )
        else:
            self._current_remux_quality_id = None
        if not pending_remux:
            self._nudge_clip_open_loading(48)

        # Cheap chrome before play — markers already loading above; health after reveal.
        if hasattr(self, "set_player_header_clip_controls_visible"):
            self.set_player_header_clip_controls_visible(True)
        if hasattr(self, 'custom_timeline'):
            self.custom_timeline.setEnabled(True)

        # 3. Open media ASAP — timeline parse already running in parallel.
        logging.info("MPV play: %s (clip=%s)", mpd_path, clip_path)
        if pending_remux:
            self._stop_player_if_active()
            self._defer_preview_post_open_work(switch_gen, clip_path, mpd_path)
            return

        play_path = early_play_path
        if play_path != abs_path:
            logging.info("MPV play via DASH remux cache: %s", play_path)
        self._start_clip_playback(switch_gen, abs_path, play_path, clip_path)
        # Health badge after first frame — markers already loading above.
        self._defer_preview_post_open_work(switch_gen, clip_path, mpd_path)

    def _defer_preview_post_open_work(
        self, switch_gen: int, clip_path: str, mpd_path: str
    ) -> None:
        """Queue health badge / quality work until the open surface is revealed."""
        self._preview_post_open_gen = getattr(self, "_preview_post_open_gen", 0) + 1
        self._pending_preview_post_open = (
            self._preview_post_open_gen,
            switch_gen,
            clip_path,
            mpd_path,
        )
        # Remux path may already have revealed; flush on next tick if idle.
        if not getattr(self, "_awaiting_first_frame", False) and not getattr(
            self, "_is_switching", False
        ):
            QTimer.singleShot(0, lambda g=switch_gen: self._flush_deferred_clip_open_work(g))

    def _stop_timeline_markers_worker(self, *, invalidate: bool = True) -> None:
        """Cancel an in-flight timeline JSON discovery for a superseded clip open."""
        if invalidate:
            self._timeline_markers_load_gen = getattr(self, "_timeline_markers_load_gen", 0) + 1
        worker = getattr(self, "_timeline_markers_worker", None)
        if worker is None:
            return
        try:
            worker.requestInterruption()
        except Exception:
            pass
        # Keep the QThread alive until finished, without waiting on the UI.
        retired = getattr(self, "_retired_timeline_markers_workers", None)
        if retired is None:
            retired = self._retired_timeline_markers_workers = []
        if worker.isRunning() and worker not in retired:
            retired.append(worker)
        self._timeline_markers_worker = None

    def _start_timeline_markers_load_early(
        self, switch_gen: int, clip_path: str, mpd_path: str
    ) -> None:
        """Discover timeline JSON in parallel with MPV open — apply as soon as ready."""
        self._stop_timeline_markers_worker(invalidate=True)
        load_gen = getattr(self, "_timeline_markers_load_gen", 0)

        # Kick markers.svg fetch NOW (app id is in the clip folder name). Waiting
        # until after JSON parse left Steam-style pins on legacy PNGs while CDN ran.
        if hasattr(self, "custom_timeline"):
            try:
                from steempeg.services.steam_markers import app_id_from_clip_paths

                app_id = app_id_from_clip_paths(clip_path=clip_path)
                canvas = self.custom_timeline.canvas
                if app_id and hasattr(canvas, "marker_store"):
                    store = canvas.marker_store
                    want_cache = getattr(self, "cache_dir", None)
                    if (
                        want_cache
                        and hasattr(store, "set_cache_dir")
                        and getattr(store, "_cache_dir", None) != want_cache
                    ):
                        store.set_cache_dir(want_cache)
                    store.prefetch(app_id, on_ready=canvas.update)
            except Exception:
                logging.debug(
                    "Early markers.svg prefetch failed", exc_info=True
                )

        from steempeg.ui.player.timeline_markers_worker import TimelineMarkersLoadWorker

        worker = TimelineMarkersLoadWorker(
            clip_path,
            mpd_path,
            getattr(self, "cache_dir", None),
        )
        self._timeline_markers_worker = worker

        def _on_done(result: object, lg=load_gen, sg=switch_gen) -> None:
            if lg != getattr(self, "_timeline_markers_load_gen", 0):
                return
            if sg != getattr(self, "_media_switch_gen", 0):
                return
            self._apply_timeline_markers_load_result(result, switch_gen=sg)

        def _release(w=worker) -> None:
            if getattr(self, "_timeline_markers_worker", None) is w:
                self._timeline_markers_worker = None
            retired = getattr(self, "_retired_timeline_markers_workers", [])
            if w in retired:
                retired.remove(w)

        worker.finished_load.connect(_on_done)
        worker.finished.connect(_release)
        worker.start()

    def _apply_timeline_markers_load_result(
        self, result: object, *, switch_gen: int
    ) -> None:
        if not isinstance(result, dict):
            return
        if switch_gen != getattr(self, "_media_switch_gen", 0):
            return
        clip_path = result.get("clip_path")
        if self._norm_clip_path_key(clip_path) != self._norm_clip_path_key(
            getattr(self, "_preview_clip_path", None)
        ):
            return
        if not hasattr(self, "custom_timeline"):
            return

        canvas = self.custom_timeline.canvas
        canvas.rendered_media_path = None
        cache_dir = getattr(self, "cache_dir", None)
        json_path = result.get("json_path")
        offset_ms = int(result.get("offset_ms") or 0)
        markers = result.get("markers")

        if markers is not None:
            # Worker already read+parsed — paint only (was re-parsing on UI).
            use_cache = bool(result.get("use_cache"))
            if hasattr(canvas, "apply_preparsed_timeline"):
                canvas.apply_preparsed_timeline(
                    json_path=json_path,
                    offset_ms=offset_ms,
                    clip_path=clip_path,
                    cache_dir=cache_dir if use_cache else None,
                    markers=markers,
                    mode_segments=result.get("mode_segments"),
                    clip_ranges=result.get("clip_ranges"),
                    remembered_ids=result.get("remembered_ids"),
                    json_start_utc=result.get("json_start_utc"),
                    app_id=result.get("app_id"),
                    reveal=True,
                )
            else:
                canvas.load_timeline_json(
                    json_path,
                    offset_ms,
                    clip_path=clip_path,
                    cache_dir=cache_dir if use_cache else None,
                    merge_marker_cache=use_cache,
                )
            app_id = canvas.current_app_id or result.get("app_id")
            if app_id:
                canvas.marker_store.prefetch(
                    app_id,
                    on_ready=canvas.update,
                )
            return

        if json_path:
            logging.debug("Timeline JSON: %s", json_path)
            logging.debug("Timeline offset: %d ms", offset_ms)
            use_cache = bool(result.get("use_cache"))
            canvas.load_timeline_json(
                json_path,
                offset_ms,
                clip_path=clip_path,
                cache_dir=cache_dir if use_cache else None,
                merge_marker_cache=use_cache,
            )
            app_id = canvas.current_app_id
            if app_id:
                canvas.marker_store.prefetch(
                    app_id,
                    on_ready=canvas.update,
                )
        else:
            logging.debug("No timeline JSON for clip: %s", clip_path)
            canvas.load_steempeg_markers_only(
                clip_path=clip_path,
                cache_dir=cache_dir,
            )

    def _flush_deferred_clip_open_work(self, switch_gen: int | None = None) -> None:
        """Run health badge / quality populate after first paint (keeps open responsive)."""
        if switch_gen is not None and switch_gen != getattr(self, "_media_switch_gen", 0):
            return
        pending_post = getattr(self, "_pending_preview_post_open", None)
        if pending_post:
            self._pending_preview_post_open = None
            post_gen, sg, clip_path, mpd_path = pending_post
            QTimer.singleShot(
                0,
                lambda g=post_gen, s=sg, p=clip_path, m=mpd_path: self._run_preview_post_open_work(
                    g, s, p, m
                ),
            )
        pending_quality = getattr(self, "_pending_quality_populate", None)
        if pending_quality and hasattr(self, "_run_quality_populate_after_open"):
            self._pending_quality_populate = None
            preserve = False
            if len(pending_quality) >= 4:
                q_gen, clip_path, session, preserve = pending_quality[:4]
            else:
                q_gen, clip_path, session = pending_quality[:3]
            self._defer_quality_populate_after_open(q_gen, clip_path, session, bool(preserve))
        pending_thumbs = getattr(self, "_pending_timeline_thumbs", None)
        if pending_thumbs:
            self._pending_timeline_thumbs = None
            sg, thumb_src, clip_dur = pending_thumbs
            if sg == getattr(self, "_media_switch_gen", 0):
                QTimer.singleShot(
                    0,
                    lambda g=sg, src=thumb_src, dur=clip_dur: (
                        self._start_timeline_thumb_batch(src, dur)
                        if g == getattr(self, "_media_switch_gen", 0) else None
                    ),
                )

    def _run_preview_post_open_work(
        self, post_gen: int, switch_gen: int, clip_path: str, mpd_path: str
    ) -> None:
        if post_gen != getattr(self, "_preview_post_open_gen", 0):
            return
        if switch_gen != getattr(self, "_media_switch_gen", 0):
            return
        if self._norm_clip_path_key(clip_path) != self._norm_clip_path_key(
            getattr(self, "_preview_clip_path", None)
        ):
            return

        if hasattr(self, "update_playback_badge"):
            self.update_playback_badge()
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()

    def _remux_preview_quality_args(self) -> tuple[str, int | None]:
        """Current player-gear quality for Linux remux cache keying."""
        from steempeg.core.dash.mpd_playback import (
            max_height_for_quality,
            normalize_remux_quality_id,
        )
        from steempeg.ui.player import preview_quality as pq

        raw = getattr(self, "_preview_quality_id", None)
        if not raw:
            try:
                raw = self.load_user_settings().get(pq.SETTINGS_KEY, pq.DEFAULT_QUALITY)
            except Exception:
                raw = pq.DEFAULT_QUALITY
        qid = normalize_remux_quality_id(pq.normalize_quality_id(raw))
        return qid, max_height_for_quality(qid)

    def _prefetch_clip_playback_media(self, clip_path: str) -> None:
        """Warm Linux DASH remux cache early without starting playback."""
        if sys.platform == "win32" or not clip_path:
            return
        try:
            from steempeg.core.dash.mpd_playback import (
                estimate_remux_bytes,
                existing_playback_cache_for_play,
                remux_mpd_for_playback,
                should_remux_mpd_for_playback,
            )
        except Exception:
            return
        try:
            mpds = self.get_all_mpd_paths(clip_path)
        except Exception:
            return
        if not mpds:
            return
        abs_path = os.path.abspath(mpds[0]).replace("\\", "/")
        qid, max_h = self._remux_preview_quality_args()
        if not should_remux_mpd_for_playback(qid):
            return
        if existing_playback_cache_for_play(abs_path, quality_id=qid):
            return
        try:
            from steempeg.infra.disk_space import should_skip_linux_remux_prefetch

            if should_skip_linux_remux_prefetch(
                estimate_remux_bytes(abs_path, quality_id=qid, max_height=max_h)
            ):
                logging.info("Prefetch remux skipped: low disk space (%s)", abs_path)
                return
        except Exception:
            pass
        inflight = getattr(self, "_prefetch_remux_paths", None)
        if inflight is None:
            inflight = set()
            self._prefetch_remux_paths = inflight
        inflight_key = f"{abs_path}|{qid}"
        if inflight_key in inflight:
            return
        inflight.add(inflight_key)

        import threading

        def _worker():
            try:
                remux_mpd_for_playback(abs_path, quality_id=qid, max_height=max_h)
            except Exception as exc:
                logging.debug("Prefetch remux failed for %s: %s", abs_path, exc)
            finally:
                inflight.discard(inflight_key)

        threading.Thread(target=_worker, name="steempeg-mpd-prefetch", daemon=True).start()

    def _start_clip_remux_async(
        self,
        switch_gen: int,
        abs_path: str,
        clip_path: str,
        *,
        quality_id: str | None = None,
        max_height: int | None = None,
        seek_after: float | None = None,
    ) -> None:
        """Cold remux without a loader: play the growing file as soon as it has data."""
        import threading

        from steempeg.core.dash.mpd_playback import (
            RemuxJob,
            normalize_remux_quality_id,
            start_remux_job,
        )

        qid = normalize_remux_quality_id(
            quality_id if quality_id is not None else self._remux_preview_quality_args()[0]
        )
        if max_height is None and qid != "source":
            max_height = self._remux_preview_quality_args()[1]
        self._current_remux_quality_id = qid

        prev = getattr(self, "_progressive_remux", None)
        if prev is not None:
            old_gen, old_job = prev
            # Abort superseded clip opens *or* an in-flight remux for a different quality.
            should_abort = False
            if old_gen != switch_gen and isinstance(old_job, RemuxJob):
                should_abort = True
            elif isinstance(old_job, RemuxJob) and getattr(old_job, "quality_id", "source") != qid:
                should_abort = True
            if should_abort and isinstance(old_job, RemuxJob):
                try:
                    old_job.abort()
                except Exception:
                    pass
            self._progressive_remux = None

        if sys.platform != "win32":
            try:
                from steempeg.core.dash.mpd_playback import remux_disk_plan
                from steempeg.ui.disk_space_warning import ensure_linux_disk_for_remux

                need, _free = remux_disk_plan(
                    abs_path, quality_id=qid, max_height=max_height
                )
                if not ensure_linux_disk_for_remux(self.ui, need_bytes=need):
                    self._clear_remux_quality_hold()
                    self._clear_preview_switch_gates()
                    if hasattr(self, "clear_clip_open_loading"):
                        self.clear_clip_open_loading()
                    return
            except Exception:
                logging.exception("Linux remux disk-space check failed")

        try:
            started = start_remux_job(abs_path, quality_id=qid, max_height=max_height)
        except Exception as exc:
            logging.error("DASH remux start failed for %s: %s", abs_path, exc)
            self._clear_remux_quality_hold()
            self._clear_preview_switch_gates()
            if hasattr(self, "clear_clip_open_loading"):
                self.clear_clip_open_loading()
            try:
                from steempeg.infra.disk_space import looks_like_disk_full_error
                from steempeg.ui.disk_space_warning import warn_linux_disk_remux_blocked

                if sys.platform != "win32" and looks_like_disk_full_error(exc):
                    warn_linux_disk_remux_blocked(self.ui, exc)
                else:
                    steempeg_warning(self.ui, "Clip prepare failed", str(exc)[:400])
            except Exception:
                pass
            return

        if isinstance(started, str):
            logging.info(
                "MPV play via DASH remux cache (%s): %s", qid, started
            )
            self._current_remux_quality_id = qid
            self._start_clip_playback(
                switch_gen,
                abs_path,
                started.replace("\\", "/"),
                clip_path,
                seek_after=seek_after,
            )
            return

        job: RemuxJob = started
        self._progressive_remux = (switch_gen, job)
        early_started = {"done": False}
        # Quality-gear restore into a growing libx264 .tmp.mkv is not seek-safe:
        # early-play at ~4 MiB (~6% of estimate) leaves mpv paused_for_cache /
        # eternal Buffering. Wait for finalize when a restore seek is needed.
        # Source -c copy (no height) may still early-play for cold opens.
        want_restore = seek_after is not None and float(seek_after) > 0.05
        is_encode = bool(getattr(job, "max_height", None))
        block_early_play = want_restore and is_encode

        def _on_ui(play_path: str = "", err_text: str = "", finished: bool = False) -> None:
            # Always drop a dead remux hold when this job ends, even if a newer
            # switch_gen won the race (otherwise Preparing sticks forever).
            if err_text and getattr(self, "_progressive_remux", None) == (switch_gen, job):
                self._progressive_remux = None
            if err_text:
                self._clear_remux_quality_hold()
                try:
                    if hasattr(self, "player") and self.player:
                        self.player.pause = False
                except Exception:
                    pass
            if switch_gen != getattr(self, "_media_switch_gen", 0):
                return
            if err_text:
                self._clear_preview_switch_gates()
                try:
                    from steempeg.infra.disk_space import looks_like_disk_full_error
                    from steempeg.ui.disk_space_warning import warn_linux_disk_remux_blocked

                    if sys.platform != "win32" and looks_like_disk_full_error(err_text):
                        warn_linux_disk_remux_blocked(self.ui, err_text)
                    else:
                        steempeg_warning(self.ui, "Clip prepare failed", err_text[:400])
                except Exception:
                    pass
                return
            if not play_path:
                return
            if finished:
                if getattr(self, "_progressive_remux", None) == (switch_gen, job):
                    self._progressive_remux = None
                if early_started["done"]:
                    self._current_play_abs_path = play_path
                    self._current_remux_quality_id = qid
                    if hasattr(self, "custom_timeline"):
                        self.custom_timeline.sniper_source_path = abs_path
                        self.custom_timeline.current_video_path = play_path
                    logging.info(
                        "DASH remux finished (already playing, %s): %s", qid, play_path
                    )
                    # Re-open finalized file so demuxer sees a complete mkv, then restore.
                    if want_restore:
                        self._start_clip_playback(
                            switch_gen,
                            abs_path,
                            play_path,
                            clip_path,
                            seek_after=seek_after,
                        )
                    elif getattr(self, "_remux_quality_hold_active", False):
                        self._clear_remux_quality_hold()
                        try:
                            self.player.pause = False
                        except Exception:
                            pass
                    else:
                        self._set_playback_loading(False)
                    return
                logging.info("MPV play via DASH remux cache (%s): %s", qid, play_path)
                self._current_remux_quality_id = qid
                self._start_clip_playback(
                    switch_gen,
                    abs_path,
                    play_path,
                    clip_path,
                    seek_after=seek_after,
                )
                return
            if early_started["done"]:
                return
            early_started["done"] = True
            logging.info("MPV play via growing remux (%s): %s", qid, play_path)
            self._current_remux_quality_id = qid
            self._start_clip_playback(
                switch_gen,
                abs_path,
                play_path,
                clip_path,
                seek_after=seek_after,
            )

        def _tick() -> None:
            if switch_gen != getattr(self, "_media_switch_gen", 0):
                try:
                    job.abort()
                except Exception:
                    pass
                return
            # Estimated remux progress for the clip banner + Preparing pill (%).
            # Keep Preparing for the whole encode (incl. after seek restore /
            # early-play) so stall detection cannot pin eternal Buffering.
            remux_still_running = job.poll() is None
            try:
                need = int(getattr(job, "need", 0) or 0)
                written = int(job.bytes_written() or 0)
                if need > 0:
                    pct = min(99, max(0, int(written * 100 / need)))
                    if hasattr(self, "update_clip_open_loading_progress"):
                        self.update_clip_open_loading_progress(pct)
                    show_prep = remux_still_running or getattr(
                        self, "_remux_quality_hold_active", False
                    )
                    if show_prep:
                        label = getattr(job, "quality_id", None) or qid
                        if label and label != "source":
                            msg = f"Preparing {label}… {pct}%"
                        else:
                            msg = f"Preparing… {pct}%"
                        self._remux_quality_hold_message = msg
                        self._set_playback_loading(True, msg)
            except Exception:
                pass
            if not early_started["done"] and not block_early_play:
                early = job.early_play_path()
                if early:
                    _on_ui(play_path=early.replace("\\", "/"))
            if remux_still_running:
                QTimer.singleShot(120, _tick)
                return

            def _finish_worker() -> None:
                play_path = ""
                err_text = ""
                try:
                    from steempeg.core.dash.mpd_playback import RemuxAborted

                    play_path = job.finalize().replace("\\", "/")
                except RemuxAborted:
                    return
                except Exception as abs_exc:
                    # Already playing the growing file — don't nuke UI / sniper path.
                    if early_started["done"]:
                        logging.debug(
                            "DASH remux finalize after early play: %s (%s)", abs_path, abs_exc
                        )
                        if switch_gen == getattr(self, "_media_switch_gen", 0):
                            QTimer.singleShot(0, lambda: self._set_playback_loading(False))
                        return
                    err_text = str(abs_exc)
                    logging.error("DASH playback remux failed for %s: %s", abs_path, abs_exc)
                if switch_gen != getattr(self, "_media_switch_gen", 0):
                    return
                QTimer.singleShot(
                    0,
                    lambda: _on_ui(play_path=play_path, err_text=err_text, finished=True),
                )

            threading.Thread(
                target=_finish_worker, name="steempeg-mpd-remux-fin", daemon=True
            ).start()

        QTimer.singleShot(80, _tick)

    def _start_clip_playback(
        self,
        switch_gen: int,
        abs_path: str,
        play_path: str,
        clip_path: str,
        *,
        seek_after: float | None = None,
    ) -> None:
        """Open *play_path* in mpv after switch/remux. No-op if a newer switch won."""
        if switch_gen != getattr(self, "_media_switch_gen", 0):
            return

        if hasattr(self, 'custom_timeline'):
            from steempeg.core.dash.mpd_playback import host_libmpv_needs_mpd_bridge

            sniper_src = play_path
            if host_libmpv_needs_mpd_bridge() and abs_path.lower().endswith(".mpd"):
                sniper_src = abs_path
            self.custom_timeline.sniper_source_path = sniper_src
            self.custom_timeline.current_video_path = play_path
            self.custom_timeline.thumb_dir = None

        self._current_mpd_abs_path = abs_path
        self._current_play_abs_path = play_path
        from steempeg.core.dash.clip_playback import saved_clip_playback_url

        playback_url = saved_clip_playback_url(abs_path, play_path, clip_path)
        self._current_clip_playback_url = playback_url if playback_url != play_path else None
        self._eof_rewind_pending = 0
        self._restart_from_eof = False

        self._playback_last_time_pos = None
        self._playback_stall_since = None
        self._ignore_playback_stall(0.35)

        try:
            if not self._ensure_linux_mpv_vo():
                self._clear_preview_switch_gates()
                self._clear_remux_quality_hold()
                return
            self.player.play(playback_url)
            # Quality-switch restore: stay paused at t=0 until seek lands (avoids
            # audible restart-from-start while Buffering is shown).
            want_seek = seek_after is not None and float(seek_after) > 0.05
            self.player.pause = bool(want_seek) or bool(
                getattr(self, "_remux_quality_hold_active", False)
            )
        except Exception as exc:
            logging.warning("MPV play failed (%s); recreating core once", exc)
            self._discard_dead_linux_mpv()
            try:
                if not self._ensure_linux_mpv_vo():
                    self._clear_preview_switch_gates()
                    self._clear_remux_quality_hold()
                    return
                self.player.play(playback_url)
                want_seek = seek_after is not None and float(seek_after) > 0.05
                self.player.pause = bool(want_seek) or bool(
                    getattr(self, "_remux_quality_hold_active", False)
                )
            except Exception as exc2:
                logging.error("MPV play failed for %s: %s", play_path, exc2)
                self._discard_dead_linux_mpv()
                self._clear_preview_switch_gates()
                self._clear_remux_quality_hold()
                return

        if seek_after is not None and seek_after > 0.05:
            # Growing / just-opened remux often cannot seek yet — retry until PTS lands.
            self._schedule_remux_seek_restore(float(seek_after), switch_gen)
        elif getattr(self, "_remux_quality_hold_active", False):
            self._clear_remux_quality_hold()
            try:
                self.player.pause = False
            except Exception:
                pass

        self._clip_open_play_t0 = time.time()
        self._nudge_clip_open_loading(70)

        try:
            from steempeg.ui.player import preview_quality as pq

            pq.reset_source_height_cache()
        except Exception:
            pass
        QTimer.singleShot(
            80, lambda g=switch_gen: self._apply_saved_preview_quality_to_player(switch_gen=g)
        )

        # Keep the timeline interpolation in sync with mpv's current rate from the start
        # (the speed setting persists across clips), so the playhead doesn't jitter.
        if hasattr(self, 'custom_timeline') and hasattr(self.custom_timeline, 'canvas'):
            self.custom_timeline.canvas.playback_speed = float(getattr(self.player, 'speed', 1.0) or 1.0)

        # Reveal the live video only once the first frame is ready (see step 3).
        self._first_frame_deadline = time.time() + 0.6
        self._start_first_frame_probe(switch_gen)
        QTimer.singleShot(16, self._reveal_video_when_ready)

        # Timeline thumbs after first paint — never wait on ffmpeg batch stop here.
        clip_dur = float(getattr(self, 'current_clip_duration_sec', 0) or 0)
        if clip_dur < 1.0 and abs_path.lower().endswith(".mpd"):
            try:
                from steempeg.core.dash import mpd

                with open(abs_path, "r", encoding="utf-8") as mpd_file:
                    seeded = mpd.parse_duration_seconds(mpd_file.read())
                if is_sane_media_duration(seeded) and float(seeded) >= 1.0:
                    clip_dur = float(seeded)
                    self.current_clip_duration_sec = clip_dur
                    if hasattr(self, "custom_timeline"):
                        self.custom_timeline.set_duration(int(clip_dur * 1000))
            except OSError:
                pass
            except Exception as exc:
                logging.debug("MPD duration seed failed for %s: %s", abs_path, exc)
        if clip_dur >= 1.0:
            from steempeg.core.dash.mpd_playback import host_libmpv_needs_mpd_bridge

            thumb_src = play_path
            if host_libmpv_needs_mpd_bridge() and abs_path.lower().endswith(".mpd"):
                thumb_src = abs_path
            self._pending_timeline_thumbs = (switch_gen, thumb_src, clip_dur)
        elif hasattr(self, 'custom_timeline'):
            self.custom_timeline.thumb_dir = None
            self._pending_timeline_thumbs = None
        
        # Soft finish clears switching; finish now also clears awaiting.
        QTimer.singleShot(800, lambda g=switch_gen: self._finish_preview_switch(g))
        # Hard watchdog — Linux remux-cache opens have left both gates stuck.
        self._arm_preview_switch_watchdog(switch_gen)

        if hasattr(self, "_schedule_salvage_verification"):
            self._schedule_salvage_verification()

        # --- IMMEDIATELY UPDATE PLAY BUTTON ICON TO PAUSE ---
        if hasattr(self.ui, 'btn_play'):
            self._sync_play_button_icon(paused=False)

    def _stop_player_if_active(self) -> None:
        """Stop MPV when a clip open aborts or defers to an async Linux remux."""
        player = getattr(self, "player", None)
        if not player:
            return
        try:
            player.pause = True
        except Exception:
            pass
        try:
            player.command("stop")
        except Exception:
            try:
                player.stop()
            except Exception:
                pass

    def _mpv_trim_ring(self):
        """Lazily create the mpv-drawn yellow trim ring (Windows)."""
        ring = getattr(self, "_mpv_trim_ring_obj", None)
        if ring is None:
            from steempeg.ui.player.mpv_osd import MpvTrimRing

            ring = MpvTrimRing(lambda: getattr(self, "player", None), self.mpv_screen)
            self._mpv_trim_ring_obj = ring
        return ring

    def _apply_video_border(self, active):
        """Toggle the yellow trim border only when it actually changes.

        aspect_frame is the MPVWrapper: setStyleSheet there repositions the native
        mpv surface, so we cache the last state and no-op when nothing changed to
        avoid moving native windows 60x/sec during playback.
        """
        if getattr(self, '_video_border_active', None) == active:
            return
        self._video_border_active = active
        if sys.platform == "win32":
            self._mpv_trim_ring().set_active(bool(active))
            return
        if not hasattr(self, 'aspect_frame'):
            return
        color = "#ffcc00" if active else "transparent"
        self.aspect_frame.setStyleSheet(f"border: 3px solid {color}; background-color: transparent;")

    def update_ui_from_vlc(self):
        """ Updates UI and Timeline from MPV engine """
        # A synchronous property query can wait for demux/decoder initialization.
        # The reveal path owns readiness; leave the GUI timer free during open.
        if (getattr(self, "_is_switching", False)
                or getattr(self, "_awaiting_first_frame", False)):
            return
        if not hasattr(self, 'player') or not self.player:
            return
        if sys.platform != "win32" and not self._mpv_core_alive():
            self._discard_dead_linux_mpv()
            return
            
        # If the strip is off, prevent the timer from toggling it!
        if hasattr(self, 'custom_timeline') and not self.custom_timeline.isEnabled():
            return

        # Ignore an EOF sample left over from before a seek or clip switch.
        ignoring_stale = time.time() < getattr(self, '_ignore_vlc_until', 0)

        try:
            if self.player.seeking:
                canvas = getattr(getattr(self, "custom_timeline", None), "canvas", None)
                if canvas is not None and hasattr(canvas, "notify_player_seeking"):
                    canvas.notify_player_seeking()
                if (
                    canvas is not None
                    and hasattr(canvas, "is_user_holding_playhead")
                    and canvas.is_user_holding_playhead()
                    and getattr(canvas, "duration_ms", 0) > 0
                ):
                    self._update_time_label(canvas.visual_ms, canvas.duration_ms)
                return
            at_end = bool(self.player.eof_reached)
            if ignoring_stale and at_end:
                return
            duration_sec = self._playback_duration_sec()
            if duration_sec is None or duration_sec <= 0:
                return

            time_sec = self.player.time_pos
            if ignoring_stale and getattr(self, "_restart_from_eof", False):
                if time_sec is None:
                    return
                target_sec = (
                    float(getattr(self, "_restart_from_eof_target_ms", 0.0) or 0.0) / 1000.0
                )
                if (
                    duration_sec > 0.8
                    and target_sec < duration_sec - 0.5
                    and float(time_sec) >= duration_sec - 0.35
                ):
                    return
                self._restart_from_eof = False
            canvas = getattr(getattr(self, "custom_timeline", None), "canvas", None)
            if canvas is not None:
                if not getattr(self, "_pending_trim_restore", None) and canvas.set_repeat_clip(
                    getattr(self, "_preview_clip_path", None)
                ):
                    canvas.set_duration(round(duration_sec * 1000))
                    self._set_trim_button_active(True)
                    self.update_final_setup(trim_only=True)
                if not canvas.sync_repeat_player(self.player, time_sec):
                    if (
                        canvas.trim_controller.has_multi_step_sequence
                        and canvas.repeat_bounds is None
                        and canvas.trim_controller.ordered_segments
                    ):
                        self._get_trim_preview_controller().notify_restart_preview(
                            float(canvas.trim_controller.ordered_segments[0].start_ms), 0
                        )
                    self._ignore_playback_stall(0.6)
                    return
            

            current_dw = getattr(self.player, 'dwidth', None)
            if current_dw != getattr(self, '_last_video_width', None):
                self._last_video_width = current_dw
                if hasattr(self, 'recalculate_video_geometry'):
                    self.recalculate_video_geometry()
            
            # If duration is missing, the video is not fully loaded yet
            if duration_sec is None:
                return
                
            duration_ms = int(duration_sec * 1000)
            max_ms = 48 * 3600 * 1000
            duration_ms = max(0, min(duration_ms, max_ms))
            
            # If EOF arrives without a position, retain the last timeline position.
            if time_sec is None:
                if not at_end or canvas is None:
                    return
                time_sec = canvas.visual_ms / 1000.0
                    
            # Keep sub-ms for smooth extrapolation (int trunc made 16ms polls stair-step).
            current_ms = float(time_sec) * 1000.0
            current_ms = max(0.0, min(current_ms, float(duration_ms) if duration_ms > 0 else float(max_ms)))

            if hasattr(self, "_record_salvage_playback_evidence"):
                self._record_salvage_playback_evidence()

            user_scrubbing = canvas is not None and canvas.drag_state == 'playhead'
            preview_ctrl = self._get_trim_preview_controller()
            use_multi_preview = (
                canvas is not None
                and canvas.trim_controller.has_multi_step_sequence
                and canvas.repeat_bounds is None
            )
            multi_repeat_eof = (
                use_multi_preview
                and canvas.repeat_enabled
                and not preview_ctrl.in_manual_gap_mode
            )
            if at_end:
                self._restart_from_eof = False
                if not user_scrubbing and not multi_repeat_eof:
                    # keep_open="yes" auto-pauses mpv once audio finishes draining;
                    # synchronous pause=True here blocks the Qt GUI thread (~60-170ms) on
                    # WASAPI drain/reset and makes the playhead freeze then teleport at EOF.
                    self._sync_play_button_icon(paused=True)
                    if duration_ms > 0:
                        current_ms = float(duration_ms)
            else:
                self._eof_rewind_pending = 0
                self._restart_from_eof = False

            is_playing = not self.player.pause and not at_end

            # Remux quality switch: keep stick + clock pinned until seek lands.
            # Buffering overlay: freeze wall-clock extrapolation (scroller must not
            # crawl while video is not actually advancing).
            hold_active = bool(getattr(self, "_remux_quality_hold_active", False))
            buffering_ui = bool(getattr(self, "_playback_loading_active", False))
            if hold_active:
                hold_sec = float(getattr(self, "_remux_quality_hold_seek", 0.0) or 0.0)
                current_ms = max(0.0, hold_sec * 1000.0)
                is_playing = False
            elif buffering_ui:
                canvas = getattr(getattr(self, "custom_timeline", None), "canvas", None)
                if canvas is not None:
                    current_ms = float(getattr(canvas, "visual_ms", current_ms) or current_ms)
                is_playing = False
            elif use_multi_preview:
                if not canvas.repeat_enabled:
                    preview_ctrl.reset()
                else:
                    action = preview_ctrl.evaluate(
                        pos_ms=current_ms,
                        segments=canvas.trim_controller.ordered_segments,
                        is_playing=is_playing,
                        at_eof=at_end,
                        repeat_enabled=True,
                        user_scrubbing=user_scrubbing,
                    )
                    if action.kind == "seek" and action.target_ms is not None:
                        self._safe_mpv_seek(action.target_ms / 1000.0)
                        if at_end:
                            if self.player.pause:
                                self.player.pause = False
                            self._restart_from_eof = True
                            self._sync_play_button_icon(paused=False)
                        self._ignore_playback_stall(0.6)
                        canvas.set_duration(duration_ms)
                        canvas.force_jump(action.target_ms, seek=False)
                        return
                    if action.kind == "finish" and action.target_ms is not None:
                        if not self.player.pause:
                            self.player.pause = True
                        if abs(current_ms - action.target_ms) > 120.0:
                            self._safe_mpv_seek(action.target_ms / 1000.0)
                        canvas.set_duration(duration_ms)
                        canvas.force_jump(action.target_ms, seek=False)
                        canvas.is_playing = False
                        self._sync_play_button_icon(paused=True)
                        current_ms = float(action.target_ms)
                        is_playing = False

            # Send the data to our smooth custom timeline (even during seek grace —
            # freezing here left the stick at 0 until grace ended, then teleported).
            if hasattr(self, 'custom_timeline'):
                self.custom_timeline.set_duration(duration_ms)
                self.custom_timeline.set_vlc_time(
                    current_ms,
                    is_playing,
                    at_eof=bool(at_end and not user_scrubbing and not multi_repeat_eof),
                )

            # --- YELLOW BORDER INDICATOR ---
            # aspect_frame is the MPVWrapper; its setStyleSheet repositions the native
            # mpv window. Calling it every 16ms tick while playing is what makes a
            # splitter drag stutter during playback, so only restyle on state change.
            want_yellow = False
            if not getattr(self, 'is_fullscreen', False):
                tl = getattr(self, 'custom_timeline', None)
                if tl is not None and tl.is_trim_mode:
                    if tl.trim_model.segments:
                        want_yellow = tl.trim_model.segment_at(current_ms) is not None
                    else:
                        want_yellow = tl.trim_start_ms <= current_ms <= tl.trim_end_ms
            self._apply_video_border(want_yellow)

            # --- BUFFERING INDICATOR (native mpv OSD, no Qt overlay) ---
            self._update_playback_loading_state()

            # --- UPDATE TEXT TIMERS (00:00 / 00:00) ---
            # Keep showing the playhead position while scrubbing or waiting for a seek.
            display_ms = (
                float(canvas.visual_ms)
                if (
                    canvas is not None
                    and hasattr(canvas, "is_user_holding_playhead")
                    and canvas.is_user_holding_playhead()
                )
                else current_ms
            )
            self._update_time_label(display_ms, duration_ms)
        except Exception:
            pass # Ignore random missing property errors during video switching
