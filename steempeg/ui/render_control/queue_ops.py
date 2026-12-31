"""Render queue add/activate/remove/reorder operations, badges, and scheme chrome."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QAbstractItemView, QPushButton
from steempeg.core.dash import health
from steempeg.infra.paths import get_resource_path
from steempeg.ui.icon_assets import (
    canceled_badge_icon,
    completed_badge_icon,
    error_badge_icon,
    paused_badge_icon,
    rendering_badge_icon,
)
from steempeg.ui.pro_appearance import render_status_color
from steempeg.render.queue import (
    JobStatus,
    PREVIEW_BADGE_COLOR,
    PREVIEW_BADGE_TEXT,
    STATUS_COLORS,
    STATUS_HEADER_LABELS,
    resolve_job_game_icon_path,
)
from steempeg.ui.render_job_builder import (
    apply_job_settings_to_ui,
    build_render_job_from_ui,
    collect_queue_add_payload,
)
from steempeg.ui.message_dialog import (
    steempeg_information_dont_ask,
    steempeg_question,
    steempeg_warning,
)
from steempeg.ui.render_control.constants import (
    CANCELED_BADGE_COLOR,
    CANCELED_BADGE_TEXT,
    PAUSED_BADGE_COLOR,
    PAUSED_BADGE_TEXT,
    _DEFAULT_CLIP_SESSION,
)


class RenderQueueOpsMixin:
    """Mixin slice extracted from ``steempeg.ui.render_controller.RenderMixin``."""

    def add_clip_to_render_queue(self, clip_path: str, *, sync_ui: bool = True):
        """Snapshot current settings into a new queued job.

        The same clip may be queued more than once (e.g. Discord vs Drive presets).
        When ``sync_ui`` is True (portable Add, single-clip callers), refresh the
        queue panel and optionally notify about an existing duplicate.

        Heavy work: widget snapshot on the click, MPD walk / probe on a worker
        thread, then card rebuild + queue JSON on the next tick so Portable Add
        does not freeze the sheet.
        """
        self._close_desktop_queue_settings()
        is_rendered_file = self._is_rendered_export_path(clip_path)
        if clip_path and not is_rendered_file and not self._is_export_clip_path(clip_path):
            logging.warning("Refused to queue non-clip path: %s", clip_path)
            if sync_ui:
                steempeg_warning(
                    self.ui,
                    "Cannot queue clip",
                    "Only Steam clip folders or playable media files can be queued for render.",
                )
            return None
        was_duplicate = bool(
            clip_path and self.render_queue.contains_clip(clip_path)
        )
        if is_rendered_file:
            if hasattr(self, "get_rendered_health_report"):
                report = self.get_rendered_health_report(clip_path)
                if report.level == health.ClipHealth.DEAD:
                    logging.warning("Skipped dead rendered file for queue: %s", clip_path)
                    return None
        elif hasattr(self, "get_clip_health_report"):
            report = self.get_clip_health_report(clip_path)
            if report.level == health.ClipHealth.DEAD:
                verified = hasattr(self, "_is_clip_cured") and self._is_clip_cured(clip_path)
                if not verified:
                    logging.warning("Skipped unverified dead clip for queue: %s", clip_path)
                    return None
        if sync_ui:
            # Widget snapshot now; MPD walk / probe on a worker so Add doesn't freeze.
            if bool(getattr(self, "_queue_add_busy", False)):
                return None
            payload = collect_queue_add_payload(self, clip_path)
            if payload is None:
                return None
            if was_duplicate:
                # Do not copy the live Trim from a sibling duplicate card.
                payload.trim = {
                    "is_trim_mode": False,
                    "trim_start_ms": 0,
                    "trim_end_ms": 0,
                    "trim_ranges": [],
                    "trim_sequence": [],
                    "active_segment_id": None,
                }
                if payload.settings is not None:
                    payload.settings.is_trim_mode = False
                    payload.settings.trim_start_ms = 0
                    payload.settings.trim_end_ms = 0
                    payload.settings.trim_ranges = []
                    payload.settings.trim_sequence = []
            self._start_async_queue_add(payload, clip_path, was_duplicate)
            return None

        job = build_render_job_from_ui(self, clip_path)
        if job is None:
            return None
        if was_duplicate and job.settings is not None:
            job.settings.is_trim_mode = False
            job.settings.trim_start_ms = 0
            job.settings.trim_end_ms = 0
            job.settings.trim_ranges = []
            job.settings.trim_sequence = []
        return self._commit_queue_job(job, clip_path, was_duplicate, sync_ui=False)

    def _remember_job_salvage(self, job) -> None:
        mpds = list(getattr(job, "salvage_mpds", None) or [])
        if not mpds:
            return
        if not hasattr(self, "_salvaged_clips"):
            self._salvaged_clips = {}
        self._salvaged_clips[os.path.normpath(job.clip_path)] = mpds

    def _sync_queue_add_busy_chrome(self) -> None:
        sidebar = getattr(self, "_portable_queue_sidebar", None)
        if sidebar is not None and hasattr(sidebar, "_sync_add_enabled"):
            try:
                sidebar._sync_add_enabled()
            except RuntimeError:
                pass
        if getattr(self, "_portable_shell", False):
            try:
                from steempeg.ui.portable.chrome import sync_portable_queue_header

                sync_portable_queue_header(self)
            except Exception:
                pass

    def _start_async_queue_add(self, payload, clip_path: str, was_duplicate: bool) -> None:
        from steempeg.ui.queue_add_worker import QueueAddWorker

        self._queue_add_busy = True
        self._sync_queue_add_busy_chrome()
        worker = QueueAddWorker(
            payload, parent=self.ui if hasattr(self, "ui") else None
        )
        self._queue_add_worker = worker

        def _ok(job) -> None:
            self._queue_add_busy = False
            self._commit_queue_job(job, clip_path, was_duplicate, sync_ui=True)

        def _fail(msg: str) -> None:
            self._queue_add_busy = False
            self._sync_queue_add_busy_chrome()
            logging.warning("Could not add clip to render queue: %s", msg)

        worker.finished_ok.connect(_ok)
        worker.failed.connect(_fail)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _queue_add_matches_open_clip(self, clip_path: str) -> bool:
        """True when the enqueued path is the clip currently open/previewed.

        Used so Add-to-Queue can highlight the new card when it is for the
        open library selection, without stealing selection when other clips
        are enqueued while previewing X.
        """
        if not clip_path:
            return False
        preview = self._current_preview_clip_path()
        if not preview:
            return False
        return os.path.normpath(clip_path) == os.path.normpath(preview)

    def _commit_queue_job(
        self, job, clip_path: str, was_duplicate: bool, *, sync_ui: bool
    ):
        self._remember_job_salvage(job)
        self.render_queue.add(job)
        logging.info(
            "Queued render job #%s: %s -> %s",
            job.queue_index,
            job.game_name,
            job.output_file,
        )
        self._sync_queue_add_busy_chrome()
        # Mirror library selection onto the new queue card when the open clip
        # was just enqueued (desktop panel + portable rail both read this id).
        if self._queue_add_matches_open_clip(clip_path):
            self._selected_queue_job_id = job.id
            self._remember_queue_job_for_clip(clip_path, job.id)
            self._queue_library_preview_diversion = False
        if sync_ui:
            self._queue_library_preview_diversion = False
            QTimer.singleShot(
                0,
                lambda p=clip_path, d=was_duplicate: self._sync_ui_after_queue_add(p, d),
            )
        return job

    def _sync_ui_after_queue_add(self, clip_path: str, was_duplicate: bool) -> None:
        """Persist + refresh queue chrome after a single-clip Add.

        When the portable Render sheet owns the visible queue rail, refresh that
        rail first and defer the (hidden) desktop card rebuild so Add stays snappy.
        """
        self._persist_render_queue_async()

        sidebar = getattr(self, "_portable_queue_sidebar", None)
        portable_visible = False
        if sidebar is not None:
            try:
                portable_visible = bool(sidebar.isVisible())
            except RuntimeError:
                self._portable_queue_sidebar = None
                sidebar = None

        if portable_visible and sidebar is not None and hasattr(sidebar, "refresh"):
            sidebar.refresh()
            self._update_start_button_label()
            self._sync_start_render_enabled()
            self._sync_queue_scheme_chrome()
            self._sync_queue_player_and_dash_chrome()
            self.update_playback_badge()
            # Desktop dock is behind the sheet — catch up on the following tick.
            QTimer.singleShot(
                0,
                lambda: self.refresh_render_queue_panel(
                    sync_splitter=False, include_portable=False
                ),
            )
        else:
            self.refresh_render_queue_panel()
            self._sync_start_render_enabled()
            self._sync_queue_player_and_dash_chrome()
            self.update_playback_badge()

        if was_duplicate:
            self._maybe_notify_queue_duplicate([clip_path])

    def _maybe_notify_queue_duplicate(self, clip_paths) -> None:
        """Inform that a clip was already queued; skip if user opted out."""
        if not clip_paths:
            return
        if bool(self.load_user_settings().get("render_queue_duplicate_notice_dismissed")):
            return
        paths = [p for p in clip_paths if p]
        if not paths:
            return
        if len(paths) == 1:
            name = os.path.basename(paths[0])
            message = (
                f"“{name}” is already in the render queue.\n\n"
                "A duplicate will be added to the Queue with the starting "
                "Original preset."
            )
        else:
            message = (
                f"{len(paths)} selected clip(s) were already in the render queue.\n\n"
                "Duplicates will be added to the Queue with the starting "
                "Original preset."
            )
        dont_ask = steempeg_information_dont_ask(
            self.ui,
            "Render Queue",
            message,
            checkbox_label="Don't ask again",
            presentation="queue_duplicate",
        )
        if dont_ask:
            self.save_user_settings("render_queue_duplicate_notice_dismissed", True)

    def add_clips_to_render_queue(self, clip_paths):
        """Add clips. New jobs start at Original; live RS applies only to the open clip.

        Duplicates are allowed (same clip, different presets) and also start at
        Original. Same settings for everyone lives in Presets in Render Settings.
        """
        added = 0
        failed = []
        duplicates = []

        self._flush_current_trim_state()
        for clip_path in clip_paths:
            was_duplicate = self.render_queue.contains_clip(clip_path)
            job = self.add_clip_to_render_queue(clip_path, sync_ui=False)
            if job is None:
                failed.append(os.path.basename(clip_path))
            else:
                added += 1
                if was_duplicate:
                    duplicates.append(clip_path)

        if not added and not failed:
            return

        if failed:
            steempeg_warning(
                self.ui,
                "Render Queue",
                "Could not add the selected clip(s).\n"
                + "\n".join(failed),
            )

        if duplicates:
            self._maybe_notify_queue_duplicate(duplicates)

        logging.info(
            "Queue update: added=%s duplicates=%s failed=%s total=%s",
            added,
            len(duplicates),
            len(failed),
            len(self.render_queue),
        )
        self.refresh_render_queue_panel()
        self._sync_start_render_enabled()
        self._persist_render_queue()
        self._queue_library_preview_diversion = False
        self._sync_queue_player_and_dash_chrome()
        self.update_playback_badge()

    def activate_queue_job(self, job_id: str) -> None:
        """Load preview, trim, and settings from a queue job snapshot."""
        if getattr(self, "_clips_scan_active", False):
            if hasattr(self, "set_status"):
                self.set_status("Library is still loading — Queue is locked.")
            return
        job = self.render_queue.get(job_id)
        if not job:
            return
        self._close_desktop_queue_settings()
        # Save the old form before switching job IDs, even if both use the same clip.
        self._flush_clip_session_state()
        if (
            not getattr(self, "_restoring_workspace", False)
            and self._pending_render_settings() is None
            and self._sync_active_queue_job_from_ui()
        ):
            self._persist_render_queue()
        if getattr(self, "_queue_scheme_deferred", False):
            # Clicking a queued card re-enters the scheme with this job.
            self._queue_scheme_deferred = False
            self._queue_resume_job_id = None
        active_settings_job = self._desktop_queue_settings_job()
        if active_settings_job is not None and active_settings_job.id != job_id:
            self._close_desktop_queue_settings()
        self._queue_library_preview_diversion = False
        # Queue settings are loaded synchronously below. Discard deferred library work.
        self._clips_quality_gen = getattr(self, "_clips_quality_gen", 0) + 1
        self._pending_quality_populate = None
        self._deferred_quality_populate = None
        self._loading_queue_job = True
        try:
            self._selected_queue_job_id = job_id
            self._remember_queue_job_for_clip(job.clip_path, job_id)
            self._preview_clip_path = job.clip_path
            session = self._session_state_from_job_settings(job)
            self._apply_header_from_job(job)
            if hasattr(self, "set_player_header_clip_controls_visible"):
                self.set_player_header_clip_controls_visible(True)
            if self._is_rendered_export_path(job.clip_path):
                self._rendered_media_path = job.clip_path
                if hasattr(self, "play_media_file"):
                    self.play_media_file(job.clip_path, trim_restore=session, remount=True)
                self._populate_quality_options_for_file(
                    job.clip_path, preserve_ui_selection=False,
                )
            else:
                self._rendered_media_path = None
                # Select/reveal the library ClipCard *before* open-spinner bind so
                # filtered/hidden cards exist for % sync with the queue card.
                self._highlight_clip_in_library(job.clip_path)
                # Always remount: shared duplicate paths must refresh their session.
                self.generate_and_play_preview(
                    job.clip_path, trim_restore=session, remount=True
                )
                self._populate_quality_options_for_clip(
                    job.clip_path, preserve_ui_selection=False,
                )
            self._apply_export_session_state(session, silent=True)
            apply_job_settings_to_ui(self, job.settings)
            self.update_final_setup()
            if hasattr(self, "_maybe_start_thumbs_after_quality"):
                self._maybe_start_thumbs_after_quality(job.clip_path)
        except Exception:
            self._loading_queue_job = False
            raise
        # Card/list selection only — do not force the Render Queue pane open.
        self.refresh_render_queue_panel(sync_splitter=False)
        # Panel rebuild replaces queue cards; also re-bind library ClipCard %.
        if hasattr(self, "set_clip_open_loading"):
            self.set_clip_open_loading(job.clip_path, job_id=job_id)
        self.update_playback_badge()
        self._update_start_button_label()
        if hasattr(self, "_sync_library_mode_chrome"):
            if not getattr(self, "_render_dock_visible", False):
                self._sync_library_mode_chrome()
        # Queue selection must refresh Ready badge + neo binding chrome.
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")
        if hasattr(self, "_ensure_docked_neo_visible_for_context"):
            try:
                self._ensure_docked_neo_visible_for_context()
            except Exception:
                pass

    def on_queue_job_selected(self, job_id: str):
        """Load preview and settings for the selected queue card."""
        if getattr(self, "_clips_scan_active", False):
            if hasattr(self, "set_status"):
                self.set_status("Library is still loading — Queue is locked.")
            return
        logging.info("Queue selection: %s", job_id)
        self.activate_queue_job(job_id)

    def go_to_queue_job_clip(self, job_id: str) -> bool:
        """Scroll to a queued job's source clip/file without clearing filters.

        If the card is visible under current filters, switches tab and centers/pulses
        it without disrupting playback. If hidden by filters or absent from library
        folders, keeps filters intact and shows the video in the player.
        """
        job = self.render_queue.get(job_id)
        if not job or not job.clip_path:
            return False

        if getattr(self, "is_fullscreen", False) and hasattr(self, "toggle_fullscreen"):
            self.toggle_fullscreen()
        if getattr(self, "is_theater", False) and hasattr(self, "toggle_theater_mode"):
            self.toggle_theater_mode()

        clip_path = job.clip_path
        target_key = os.path.normcase(os.path.normpath(clip_path))
        is_rendered = bool(
            (hasattr(self, "_is_rendered_export_path") and self._is_rendered_export_path(clip_path))
            or os.path.isfile(clip_path)
        )

        def _row_key(table, row: int) -> str:
            item = table.item(row, 0)
            raw = item.data(Qt.ItemDataRole.UserRole) if item is not None else ""
            return os.path.normcase(os.path.normpath(str(raw))) if raw else ""

        def _find_grid_item(grid, target_row: int):
            for i in range(grid.count()):
                gi = grid.item(i)
                if gi is None:
                    continue
                raw_path = gi.data(Qt.ItemDataRole.UserRole + 1)
                if raw_path and os.path.normcase(os.path.normpath(str(raw_path))) == target_key:
                    return gi
                if gi.data(Qt.ItemDataRole.UserRole) == target_row:
                    return gi
            return None

        if not is_rendered:
            table = getattr(getattr(self, "ui", None), "table_clips", None)
            target_row = -1
            if table is not None:
                for row in range(table.rowCount()):
                    if _row_key(table, row) == target_key:
                        target_row = row
                        break

            if target_row >= 0 and table is not None and not table.isRowHidden(target_row):
                if hasattr(self, "_show_clips_panel_for_source_jump"):
                    self._show_clips_panel_for_source_jump()
                cell = table.item(target_row, 0)
                if cell is not None:
                    table.scrollToItem(cell, QAbstractItemView.ScrollHint.PositionAtCenter)
                grid = getattr(self, "grid_clips", None)
                if grid is not None:
                    gitem = _find_grid_item(grid, target_row)
                    if gitem is not None and not gitem.isHidden():
                        grid.scrollToItem(gitem, QAbstractItemView.ScrollHint.PositionAtCenter)
                        if grid.itemWidget(gitem) is None and hasattr(
                            self, "_materialize_clip_grid_item"
                        ):
                            self._materialize_clip_grid_item(gitem)
                        if hasattr(self, "_schedule_clips_viewport_refresh"):
                            self._schedule_clips_viewport_refresh(0)
                        card = grid.itemWidget(gitem)
                        if card is not None and hasattr(card, "pulse_locate_highlight"):
                            card.pulse_locate_highlight()
                if hasattr(self, "_sync_library_selection_jumps"):
                    self._sync_library_selection_jumps()
                return True

            if target_row >= 0 and table is not None and table.isRowHidden(target_row):
                already_playing = (
                    hasattr(self, "_is_clip_actively_previewing")
                    and self._is_clip_actively_previewing(clip_path)
                )
                if not already_playing:
                    self.activate_queue_job(job_id)
                if hasattr(self, "set_status"):
                    self.set_status("Clip is hidden by active filters — showing video.")
                return True

            if os.path.isdir(clip_path):
                already_playing = (
                    hasattr(self, "_is_clip_actively_previewing")
                    and self._is_clip_actively_previewing(clip_path)
                )
                if not already_playing:
                    self.activate_queue_job(job_id)
                if hasattr(self, "set_status"):
                    self.set_status("Clip is not in current library folders — showing video.")
                return True

            steempeg_warning(
                self.ui,
                "Go to Clip",
                "The original clip folder was not found on disk.\n\n"
                "It may have been moved or deleted.",
            )
            return False

        # Rendered video file source
        if hasattr(self, "_ensure_rendered_widgets"):
            self._ensure_rendered_widgets()
        table = getattr(self, "table_rendered", None)
        target_row = -1
        if table is not None:
            for row in range(table.rowCount()):
                if _row_key(table, row) == target_key:
                    target_row = row
                    break

        if target_row >= 0 and table is not None and not table.isRowHidden(target_row):
            if hasattr(self, "_show_rendered_panel_for_source_jump"):
                self._show_rendered_panel_for_source_jump()
            cell = table.item(target_row, 0)
            if cell is not None:
                table.scrollToItem(cell, QAbstractItemView.ScrollHint.PositionAtCenter)
            grid = getattr(self, "grid_rendered", None)
            if grid is not None:
                gitem = _find_grid_item(grid, target_row)
                if gitem is not None and not gitem.isHidden():
                    grid.scrollToItem(gitem, QAbstractItemView.ScrollHint.PositionAtCenter)
                    if grid.itemWidget(gitem) is None and hasattr(
                        self, "_materialize_rendered_grid_item"
                    ):
                        self._materialize_rendered_grid_item(gitem)
                    if hasattr(self, "_schedule_rendered_viewport_refresh"):
                        self._schedule_rendered_viewport_refresh(0)
                    card = grid.itemWidget(gitem)
                    if card is not None and hasattr(card, "pulse_locate_highlight"):
                        card.pulse_locate_highlight()
            if hasattr(self, "_sync_library_selection_jumps"):
                self._sync_library_selection_jumps()
            return True

        cur_media = getattr(self, "_rendered_media_path", "") or ""
        cur_key = os.path.normcase(os.path.normpath(cur_media)) if cur_media else ""

        if target_row >= 0 and table is not None and table.isRowHidden(target_row):
            if cur_key != target_key:
                self.activate_queue_job(job_id)
            if hasattr(self, "set_status"):
                self.set_status("Video is hidden by active filters — showing video.")
            return True

        if os.path.isfile(clip_path):
            if cur_key != target_key:
                self.activate_queue_job(job_id)
            if hasattr(self, "set_status"):
                self.set_status("Video is not in current Rendered videos folders — showing video.")
            return True

        steempeg_warning(
            self.ui,
            "Go to File",
            "The source video file was not found on disk.\n\n"
            "It may have been moved or deleted.",
        )
        return False

    def _highlight_clip_in_library(self, clip_path: str) -> None:
        """Mirror a queue selection onto the library table (no preview reload).

        Respects Clips Manager filters: a filtered-out game (e.g. Wuthering Waves
        while only Miku/CS2 are checked) stays hidden — do not punch a hole in
        the filter just to show the queue pick.
        """
        if not clip_path or not hasattr(self.ui, "table_clips"):
            return
        norm = os.path.normpath(clip_path)
        table = self.ui.table_clips
        target_row = -1
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item and os.path.normpath(item.data(Qt.UserRole) or "") == norm:
                target_row = row
                break
        if target_row < 0:
            return

        filtered_out = bool(table.isRowHidden(target_row))

        table.blockSignals(True)
        table.clearSelection()
        table.selectRow(target_row)
        table.setCurrentCell(target_row, 0)
        table.blockSignals(False)

        if hasattr(self, "grid_clips"):
            self.grid_clips.blockSignals(True)
            anchor_item = None
            for i in range(self.grid_clips.count()):
                gi = self.grid_clips.item(i)
                is_match = gi.data(Qt.UserRole) == target_row
                # Keep filtered cards hidden; only select visible matches.
                if filtered_out and is_match:
                    gi.setSelected(False)
                    gi.setHidden(True)
                else:
                    gi.setSelected(is_match)
                    if is_match:
                        anchor_item = gi
            self.grid_clips.blockSignals(False)
            if (
                not filtered_out
                and anchor_item is not None
                and not anchor_item.isHidden()
            ):
                self._grid_anchor_item = anchor_item
                self._grid_anchor_index = self._list_widget_item_index(
                    self.grid_clips, anchor_item
                )
                self.grid_clips.scrollToItem(anchor_item)
            if hasattr(self, "_sync_grid_card_visuals"):
                self._sync_grid_card_visuals()
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()

    def remove_queue_job(self, job_id: str) -> None:
        self.remove_queue_jobs([job_id])

    def remove_queue_jobs(self, job_ids) -> None:
        """Remove one or more queued jobs (skips the job currently rendering)."""
        ids = [jid for jid in (job_ids or []) if jid]
        if not ids:
            return
        selected_id = getattr(self, "_selected_queue_job_id", None)
        selected_idx = 0
        for idx, job in enumerate(self.render_queue.jobs):
            if job.id == selected_id:
                selected_idx = idx
                break
        was_selected = selected_id in ids
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None and hasattr(panel, "hold_scroll_position"):
            panel.hold_scroll_position()
        removed_any = False
        removed_jobs: list = []
        for job_id in ids:
            job = self.render_queue.get(job_id)
            if not job:
                continue
            if job.status == JobStatus.RENDERING:
                continue
            if self.render_queue.remove(job_id):
                removed_any = True
                removed_jobs.append(job)
        if not removed_any:
            return
        for job in removed_jobs:
            self._maybe_clear_export_plaque_for_job(job)
        if not self.render_queue:
            self._on_queue_became_empty()
            return
        if was_selected:
            nxt_idx = min(max(0, selected_idx), len(self.render_queue.jobs) - 1)
            nxt = self.render_queue.jobs[nxt_idx]
            self.activate_queue_job(nxt.id)
        sidebar = getattr(self, "_portable_queue_sidebar", None)
        portable_visible = False
        if sidebar is not None:
            try:
                portable_visible = bool(sidebar.isVisible())
            except RuntimeError:
                self._portable_queue_sidebar = None
                sidebar = None
        if portable_visible and sidebar is not None and hasattr(sidebar, "refresh"):
            sidebar.refresh()
            self._update_start_button_label()
            self._sync_start_render_enabled()
            self._sync_queue_scheme_chrome()
            self.update_playback_badge()
            QTimer.singleShot(
                0,
                lambda: self.refresh_render_queue_panel(
                    sync_splitter=False, include_portable=False
                ),
            )
        else:
            self.refresh_render_queue_panel()
            self._sync_start_render_enabled()
            self.update_playback_badge()
        self._persist_render_queue_async()

    def toggle_render_queue_scheme(self) -> None:
        """Leave queue-first chrome without Clear, or Resume the same list."""
        if getattr(self, "_queue_scheme_deferred", False):
            self.resume_render_queue_scheme()
        else:
            self.leave_render_queue_scheme()

    def leave_render_queue_scheme(self) -> None:
        """Drop queue-first chrome (header / Start) while keeping jobs and the queue UI."""
        if getattr(self, "_queue_batch_active", False):
            steempeg_warning(
                self.ui,
                "Render Queue",
                "Stop the batch render before leaving queue mode.",
            )
            return
        if getattr(self, "_is_rendering", False):
            steempeg_warning(
                self.ui,
                "Render Queue",
                "Wait for the current render to finish before leaving queue mode.",
            )
            return
        if not getattr(self, "render_queue", None) or not len(self.render_queue):
            return
        if hasattr(self, "_close_desktop_queue_settings"):
            self._close_desktop_queue_settings()
        self._queue_resume_job_id = None
        self._queue_scheme_deferred = True
        # While Left, identity follows the playing clip; keep that across Resume
        # until the user activates a queue card (or clears the queue).
        self._queue_library_preview_diversion = bool(
            getattr(self, "_preview_clip_path", None)
        )
        logging.info(
            "Left render queue mode — %s job(s) kept",
            len(self.render_queue),
        )
        self._clear_queue_selection()
        # Drop queue-driven header / Ready cluster / In-queue plaque immediately.
        self._sync_queue_player_and_dash_chrome()
        if hasattr(self, "update_final_setup"):
            try:
                self.update_final_setup()
            except Exception:
                logging.debug("update_final_setup after leave queue failed", exc_info=True)
        self._sync_start_render_enabled()
        if not getattr(self, "_is_rendering", False):
            self.update_status_indicator("Ready", "ready")
        self.update_playback_badge()
        self.refresh_render_queue_panel()

    def resume_render_queue_scheme(self) -> None:
        """Re-enter queue mode with the same jobs — keep current preview/selection."""
        if not getattr(self, "_queue_scheme_deferred", False):
            return
        if getattr(self, "_clips_scan_active", False):
            if hasattr(self, "set_status"):
                self.set_status("Library is still loading — Queue is locked.")
            return
        if not getattr(self, "render_queue", None) or not len(self.render_queue):
            self._queue_scheme_deferred = False
            self._queue_resume_job_id = None
            self._queue_library_preview_diversion = False
            self._sync_queue_scheme_chrome()
            return
        self._queue_scheme_deferred = False
        self._queue_resume_job_id = None
        self._queue_library_preview_diversion = False
        if getattr(self, "_desktop_render_settings_dlg", None) is not None:
            from steempeg.ui.desktop_render_settings import close_desktop_render_settings

            close_desktop_render_settings(self)
        logging.info(
            "Resumed render queue mode — %s job(s)",
            len(self.render_queue),
        )
        # Do not seek/select job #1 or any queue card.
        self._sync_queue_player_and_dash_chrome()
        self._sync_start_render_enabled()
        self.update_playback_badge()
        self.refresh_render_queue_panel()
        if not getattr(self, "_is_rendering", False):
            self.update_status_indicator("Ready", "ready")

    def _sync_queue_scheme_chrome(self) -> None:
        has_jobs = bool(getattr(self, "render_queue", None)) and len(self.render_queue) > 0
        if not has_jobs:
            self._queue_scheme_deferred = False
            self._queue_resume_job_id = None
            self._queue_library_preview_diversion = False
        deferred = bool(getattr(self, "_queue_scheme_deferred", False)) and has_jobs
        busy = bool(
            getattr(self, "_is_rendering", False)
            or getattr(self, "_queue_batch_active", False)
        )
        self._sync_host_queue_leave_resume(deferred=deferred, has_jobs=has_jobs, busy=busy)

    def _sync_host_queue_leave_resume(
        self, *, deferred: bool, has_jobs: bool, busy: bool
    ) -> None:
        """Leave/Resume beside Render Queue (N) / Start — purple while deferred."""
        self._ensure_desktop_queue_leave_resume_button()
        desk = getattr(self, "_btn_queue_leave_resume", None)
        if desk is not None:
            try:
                show = bool(has_jobs)
                desk.setVisible(show)
                desk.setEnabled(show and not bool(busy))
                if show:
                    self._paint_desktop_queue_leave_resume(desk, deferred=bool(deferred))
            except RuntimeError:
                self._btn_queue_leave_resume = None
        strip = getattr(self, "_portable_render_strip", None)
        if strip is not None and hasattr(strip, "sync_queue_leave_resume"):
            try:
                strip.sync_queue_leave_resume(
                    deferred=bool(deferred),
                    has_jobs=bool(has_jobs),
                    busy=bool(busy),
                )
            except RuntimeError:
                self._portable_render_strip = None
        elif strip is not None and hasattr(strip, "set_queue_resume_visible"):
            try:
                strip.set_queue_resume_visible(bool(has_jobs))
            except RuntimeError:
                self._portable_render_strip = None

    def _paint_desktop_queue_leave_resume(self, btn, *, deferred: bool) -> None:
        from PySide6.QtCore import QSize

        from steempeg.ui.icon_assets import queue_leave_icon, queue_resume_icon

        from steempeg.ui.ui_density import COMFORT

        dense = getattr(self, "_ui_density", None) or COMFORT
        btn_h, font, radius, pad = self._dash_button_metrics(dense)
        icon_sz = self._footer_interface_scale().pixels(18)
        btn.setFixedHeight(btn_h)
        btn.setIconSize(QSize(icon_sz, icon_sz))
        if deferred:
            btn.setText(" Resume")
            btn.setToolTip("Return to queue mode with the same jobs and order")
            btn.setIcon(queue_resume_icon(icon_sz))
            btn.setStyleSheet(
                "QPushButton {"
                f" background-color: #5a4b7a; color: #ffffff; border: 2px solid #8e7cc3;"
                f" border-radius: {radius}px; padding: {pad}; font-size: {font}px;"
                " font-weight: bold;"
                " font-family: " + tok.FONT_APP + ";"
                "}"
                "QPushButton:hover { background-color: #6b5a8e; border: 2px solid #b29ae7; }"
                "QPushButton:pressed { background-color: #3a324a; border: 2px solid #b29ae7; }"
                "QPushButton:disabled {"
                " background-color: #262626; color: #5a5a5a; border: 2px solid #333333;"
                "}"
            )
        else:
            btn.setText(" Leave")
            btn.setToolTip(
                "Leave queue mode — keep all jobs. Preview or render something else, then Resume."
            )
            btn.setIcon(queue_leave_icon(icon_sz))
            from steempeg.ui import ui_theme as ut

            if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
                btn.setStyleSheet(
                    ut.dash_secondary_button_stylesheet(
                        font=font, radius=radius, pad=pad
                    )
                )
            else:
                btn.setStyleSheet(
                    "QPushButton {"
                    f" background-color: #383838; color: #e0e0e0; border: 2px solid #4a4a4a;"
                    f" border-radius: {radius}px; padding: {pad}; font-size: {font}px;"
                    " font-weight: bold;"
                    " font-family: " + tok.FONT_APP + ";"
                    "}"
                    "QPushButton:hover { background-color: #404040; color: #ffffff; border: 2px solid #6b5a8e; }"
                    "QPushButton:pressed { background-color: #3a324a; border: 2px solid #b29ae7; }"
                    "QPushButton:disabled {"
                    " background-color: #262626; color: #5a5a5a; border: 2px solid #333333;"
                    "}"
                )
        try:
            filt = getattr(btn, "_press_feedback_filter", None)
            if filt is not None:
                filt.sync_rest()
        except Exception:
            pass

    def _ensure_desktop_queue_leave_resume_button(self) -> None:
        """Leave/Resume CTA on the desktop render dash beside Render Queue (N)."""
        if getattr(self, "_portable_shell", False):
            return
        btn = getattr(self, "_btn_queue_leave_resume", None)
        if btn is not None:
            try:
                btn.objectName()
                return
            except RuntimeError:
                self._btn_queue_leave_resume = None
        # Migrate older Resume-only host if still present.
        legacy = getattr(self, "_btn_queue_resume_host", None)
        if legacy is not None:
            try:
                legacy.hide()
                legacy.deleteLater()
            except RuntimeError:
                pass
            self._btn_queue_resume_host = None
        row = getattr(self, "_dash_btn_row", None)
        if row is None:
            return
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QSizePolicy

        from steempeg.ui.icon_assets import load_icon

        btn = QPushButton(" Leave")
        btn.setObjectName("desktopQueueLeaveResume")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(
            "Leave queue mode — keep all jobs. Preview or render something else, then Resume."
        )
        btn.setIcon(load_icon("exit.png", 16))
        btn.setIconSize(QSize(16, 16))
        btn.setMinimumHeight(36)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        btn.setAutoDefault(False)
        btn.setDefault(False)
        self._paint_desktop_queue_leave_resume(btn, deferred=False)
        btn.clicked.connect(self.toggle_render_queue_scheme)
        btn.hide()
        # Sit beside Start / Render Queue (N).
        insert_at = 1
        start = getattr(getattr(self, "ui", None), "btn_start", None)
        if start is not None:
            for i in range(row.count()):
                item = row.itemAt(i)
                if item is not None and item.widget() is start:
                    insert_at = i + 1
                    break
        row.insertWidget(insert_at, btn)
        self._btn_queue_leave_resume = btn
        try:
            from steempeg.ui.widgets.press_feedback import install_press_feedback_chip

            install_press_feedback_chip(btn)
        except Exception:
            pass

    def clear_render_queue(self) -> None:
        if getattr(self, "_queue_batch_active", False):
            steempeg_warning(self.ui, "Render Queue", "Stop the batch render before clearing the queue.")
            return
        if not len(self.render_queue):
            return
        if not steempeg_question(
            self.ui,
            "Clear Queue",
            f"Remove all {len(self.render_queue)} clip(s) from the render queue?",
        ):
            return
        self._clear_render_queue_silent()

    def _clear_render_queue_silent(self) -> None:
        """Clear the live queue without a confirmation prompt (history is separate)."""
        if not len(self.render_queue):
            return
        self.render_queue.clear()
        self._completed_plaque_clip_path = None
        self._error_plaque_clip_path = None
        self._on_queue_became_empty()

    def _maybe_clear_export_plaque_for_job(self, job) -> None:
        """Drop Completed/Error header plaques when their queue row goes away."""
        if job is None:
            return
        if job.status not in (JobStatus.COMPLETED, JobStatus.ERROR):
            return
        clip_path = getattr(job, "clip_path", None)
        if not clip_path:
            return

        def _same(a, b) -> bool:
            if not a or not b:
                return False
            return os.path.normcase(os.path.normpath(a)) == os.path.normcase(
                os.path.normpath(b)
            )

        if _same(getattr(self, "_completed_plaque_clip_path", None), clip_path):
            self._completed_plaque_clip_path = None
        if _same(getattr(self, "_error_plaque_clip_path", None), clip_path):
            self._error_plaque_clip_path = None

    def reorder_queue_job(self, source_id: str, target_id: str) -> None:
        if getattr(self, "_queue_batch_active", False):
            return
        if self.render_queue.reorder(source_id, target_id):
            self.refresh_render_queue_panel()
            self._persist_render_queue()

    def reorder_queue_job_after(self, source_id: str, after_id: str) -> None:
        if getattr(self, "_queue_batch_active", False):
            return
        if self.render_queue.reorder_after(source_id, after_id):
            self.refresh_render_queue_panel()
            self._persist_render_queue()

    def _on_queue_became_empty(self) -> None:
        self._selected_queue_job_id = None
        self._queue_scheme_deferred = False
        self._queue_resume_job_id = None
        self._queue_library_preview_diversion = False
        self.refresh_render_queue_panel()
        self._sync_start_render_enabled()
        self._persist_render_queue()
        self._restore_header_from_library_selection()
        self.update_playback_badge()
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()
        if not getattr(self, "_is_rendering", False):
            self._reset_export_ui_after_queue_cleared()
            self.update_status_indicator("Ready", "ready")

    def _reset_export_ui_after_queue_cleared(self) -> None:
        """Drop stale export toggles/preset once the queue drains."""
        if getattr(self, "_loading_queue_job", False):
            return
        preview = getattr(self, "_preview_clip_path", None)
        self._apply_export_session_state(dict(_DEFAULT_CLIP_SESSION), silent=True)
        if preview and hasattr(self, "_clip_session_memory"):
            norm = os.path.normpath(preview)
            mem = self._clip_session_memory.get(norm)
            if mem is not None:
                for key in (
                    "container", "codec_text", "audio_format", "output_preset",
                    "audio_only", "mute_audio", "smart_renderer",
                ):
                    mem[key] = _DEFAULT_CLIP_SESSION[key]
        self.refresh_output_format_availability()
        self._sync_original_audio_controls()
        self._schedule_update_final_setup()

    def _current_header_clip_path(self):
        return self._current_preview_clip_path()

    def _queue_job_for_clip(self, clip_path):
        if not clip_path:
            return None
        return self.render_queue.find_by_clip_path(clip_path)

    def _remember_queue_job_for_clip(self, clip_path: str | None, job_id: str | None) -> None:
        """Remember which duplicate card was last opened for this clip path."""
        if not clip_path or not job_id:
            return
        if not hasattr(self, "_last_queue_job_id_by_clip"):
            self._last_queue_job_id_by_clip = {}
        self._last_queue_job_id_by_clip[os.path.normpath(clip_path)] = str(job_id)

    def _resolve_queue_job_for_library_clip(self, clip_path: str):
        """Resolve a duplicated clip to its selected, remembered, or first card."""
        if not clip_path or not hasattr(self, "render_queue"):
            return None
        jobs = self.render_queue.find_all_by_clip_path(clip_path)
        if not jobs:
            return None
        clip_norm = os.path.normpath(clip_path)
        selected_id = getattr(self, "_selected_queue_job_id", None)
        if selected_id:
            selected = self.render_queue.get(selected_id)
            if (
                selected is not None
                and os.path.normpath(selected.clip_path or "") == clip_norm
            ):
                return selected
        remembered = (getattr(self, "_last_queue_job_id_by_clip", None) or {}).get(
            clip_norm
        )
        if remembered:
            job = self.render_queue.get(remembered)
            if (
                job is not None
                and os.path.normpath(job.clip_path or "") == clip_norm
            ):
                return job
        return jobs[0]

    def _queue_job_for_preview_sync(self, clip_path: str | None = None):
        """Only a queue job explicitly bound to the live form can receive edits."""
        job_id = getattr(self, "_selected_queue_job_id", None)
        if not job_id or not self._queue_is_active():
            return None
        preview = clip_path or self._current_preview_clip_path()
        job = self.render_queue.get(job_id)
        if (
            job is not None
            and preview
            and os.path.normpath(job.clip_path) == os.path.normpath(preview)
        ):
            return job
        return None

    def _in_queue_membership_indices(self, clip_path) -> list:
        """1-based ``queue_index`` values for every job of this clip (ClipCard order)."""
        if not clip_path or not hasattr(self, "render_queue"):
            return []
        jobs = self.render_queue.find_all_by_clip_path(clip_path)
        indices = []
        for job in jobs:
            try:
                idx = int(getattr(job, "queue_index", 0) or 0)
            except (TypeError, ValueError):
                continue
            if idx > 0:
                indices.append(idx)
        return indices

    def _in_queue_label_for_clip(self, clip_path) -> str | None:
        """``In queue (N)`` for this clip; cycles when the clip is queued more than once."""
        indices = self._in_queue_membership_indices(clip_path)
        if not indices:
            return None
        stored = getattr(self, "_in_queue_cycle_indices", None) or []
        if list(stored) != list(indices):
            self._in_queue_cycle_i = 0
        if len(indices) == 1:
            return f"In queue ({indices[0]})"
        i = int(getattr(self, "_in_queue_cycle_i", 0) or 0) % len(indices)
        return f"In queue ({indices[i]})"

    def _ensure_in_queue_cycle(self, indices) -> None:
        clean = []
        for raw in indices or []:
            try:
                idx = int(raw)
            except (TypeError, ValueError):
                continue
            if idx > 0:
                clean.append(idx)
        indices = clean
        prev = getattr(self, "_in_queue_cycle_indices", None) or []
        if list(prev) != list(indices):
            self._in_queue_cycle_i = 0
        self._in_queue_cycle_indices = list(indices)
        if len(indices) <= 1:
            self._stop_in_queue_cycle()
            return
        timer = getattr(self, "_in_queue_cycle_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(1000)  # same cadence as ClipCard queue-badge cycling
            timer.timeout.connect(self._on_in_queue_cycle_tick)
            self._in_queue_cycle_timer = timer
        if not timer.isActive():
            timer.start()

    def _stop_in_queue_cycle(self) -> None:
        timer = getattr(self, "_in_queue_cycle_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        self._in_queue_cycle_i = 0

    def _sync_in_queue_cycle_for_clip(self, clip_path, *, showing_in_queue: bool) -> None:
        if not showing_in_queue or not clip_path:
            self._stop_in_queue_cycle()
            self._in_queue_cycle_indices = []
            return
        self._ensure_in_queue_cycle(self._in_queue_membership_indices(clip_path))

    def _on_in_queue_cycle_tick(self) -> None:
        indices = getattr(self, "_in_queue_cycle_indices", None) or []
        if len(indices) <= 1:
            self._stop_in_queue_cycle()
            return
        self._in_queue_cycle_i = (
            int(getattr(self, "_in_queue_cycle_i", 0) or 0) + 1
        ) % len(indices)
        try:
            self._apply_in_queue_cycle_frame()
        except RuntimeError:
            self._stop_in_queue_cycle()

    def _apply_in_queue_cycle_frame(self) -> None:
        """Swap In queue (N) text only — no chrome restyle on the 1s tick."""
        indices = getattr(self, "_in_queue_cycle_indices", None) or []
        if not indices:
            return
        i = int(getattr(self, "_in_queue_cycle_i", 0) or 0) % len(indices)
        label = f"In queue ({indices[i]})"
        badge = getattr(self, "label_playback_badge", None)
        if badge is not None:
            try:
                if badge.isVisible() and badge.text().strip().lower().startswith("in queue"):
                    badge.setText(f" {label}")
            except RuntimeError:
                pass
        in_btn = getattr(self, "btn_portable_in_queue", None)
        if in_btn is not None:
            try:
                if in_btn.isVisible() and in_btn.text().strip().lower().startswith("in queue"):
                    in_btn.setText(f" {label}")
            except RuntimeError:
                pass

    def _encode_is_paused(self) -> bool:
        """True while dash Pause has suspended the live encode thread."""
        if bool(getattr(self, "_encode_paused", False)):
            return True
        thread = getattr(self, "render_thread", None)
        if thread is not None and thread.isRunning():
            return bool(getattr(thread, "is_paused", False))
        return False

    def _focused_queue_job_for_badge(self, clip_path=None):
        """Queue job for the In-queue header chip (selected card, else clip match).

        N in ``In queue (N)`` is a 1-based ``queue_index``. When the open clip is
        queued more than once, the chip cycles those indices (~1s, same as ClipCard).
        Footer Ready+#N is next-to-render via ``_dash_ready_queue_job`` (not this).
        """
        def _same(a, b) -> bool:
            if not a or not b:
                return False
            return os.path.normcase(os.path.normpath(a)) == os.path.normcase(
                os.path.normpath(b)
            )

        selected_id = getattr(self, "_selected_queue_job_id", None)
        if selected_id:
            job = self.render_queue.get(selected_id)
            if job is not None:
                if not clip_path:
                    return job
                if _same(job.clip_path, clip_path):
                    return job
        if clip_path:
            # Prefer a live RENDERING job for this clip over an earlier QUEUED twin.
            matches = self.render_queue.find_all_by_clip_path(clip_path) or []
            for job in matches:
                if job.status == JobStatus.RENDERING:
                    return job
            return matches[0] if matches else None
        return None

    def _playback_badge_for_context(self):
        clip_path = self._current_header_clip_path()
        idle = not self._player_has_open_clip()

        def _same_clip(a, b) -> bool:
            if not a or not b:
                return False
            return os.path.normcase(os.path.normpath(a)) == os.path.normcase(
                os.path.normpath(b)
            )

        # Canceled dialog open → plaque stays until OK.
        if bool(getattr(self, "_canceled_plaque_active", False)):
            return CANCELED_BADGE_TEXT, CANCELED_BADGE_COLOR

        is_rendering = bool(getattr(self, "_is_rendering", False))
        deferred = not self._queue_is_active()

        def _live_encode_plaque():
            """Rendering or yellow Paused when dash Pause suspended the encode."""
            if self._encode_is_paused():
                return PAUSED_BADGE_TEXT, PAUSED_BADGE_COLOR
            return (
                STATUS_HEADER_LABELS[JobStatus.RENDERING],
                render_status_color(JobStatus.RENDERING),
            )

        # Live encode → orange Rendering (or yellow Paused) next to Healthy, even
        # after Leave and even when the header is idle «Choose a clip…».
        if is_rendering:
            active = getattr(self, "_active_render_job", None)
            if active is not None:
                if idle or _same_clip(getattr(active, "clip_path", None), clip_path):
                    return _live_encode_plaque()
                selected_id = getattr(self, "_selected_queue_job_id", None)
                if selected_id and selected_id == getattr(active, "id", None):
                    return _live_encode_plaque()

        # Idle after export / fail: keep Completed or Error without inventing a title.
        if idle:
            err_path = getattr(self, "_error_plaque_clip_path", None)
            if err_path:
                return STATUS_HEADER_LABELS[JobStatus.ERROR], render_status_color(JobStatus.ERROR)
            remembered = getattr(self, "_completed_plaque_clip_path", None)
            if remembered:
                return (
                    STATUS_HEADER_LABELS[JobStatus.COMPLETED],
                    STATUS_COLORS[JobStatus.COMPLETED],
                )
            if not clip_path:
                return None, None

        if not clip_path:
            # No open clip → no Queue plank (desktop sidebar / portable chip cover totals).
            return None, None

        job = self._focused_queue_job_for_badge(clip_path)

        # Error — queue job or single-render latch (same idea as Completed).
        err_path = getattr(self, "_error_plaque_clip_path", None)
        if err_path and _same_clip(err_path, clip_path):
            return STATUS_HEADER_LABELS[JobStatus.ERROR], render_status_color(JobStatus.ERROR)
        if job is not None and job.status == JobStatus.ERROR:
            return STATUS_HEADER_LABELS[JobStatus.ERROR], render_status_color(JobStatus.ERROR)

        # Completed — queue rows, and a single Start Render until its success
        # dialog closes. Single-clip exports never land a COMPLETED row, so the
        # header uses ``_completed_plaque_clip_path`` until that dialog returns.
        if job is not None and job.status == JobStatus.COMPLETED:
            return (
                STATUS_HEADER_LABELS[JobStatus.COMPLETED],
                STATUS_COLORS[JobStatus.COMPLETED],
            )
        remembered = getattr(self, "_completed_plaque_clip_path", None)
        if remembered and _same_clip(remembered, clip_path):
            return (
                STATUS_HEADER_LABELS[JobStatus.COMPLETED],
                STATUS_COLORS[JobStatus.COMPLETED],
            )

        # Leave (deferred): hide In-queue / Preview / Error plaques only.
        # Healthy stays; live Rendering + Completed handled above.
        if deferred:
            return None, None

        if hasattr(self, "get_clip_health_report"):
            if self.get_clip_health_report(clip_path).level == health.ClipHealth.DEAD:
                if hasattr(self, "_is_clip_cured") and self._is_clip_cured(clip_path):
                    if job:
                        if job.status == JobStatus.QUEUED:
                            return (
                                self._in_queue_label_for_clip(clip_path)
                                or f"In queue ({job.queue_index})",
                                STATUS_COLORS[JobStatus.QUEUED],
                            )
                        return STATUS_HEADER_LABELS[job.status], render_status_color(job.status)
                return None, None

        if job:
            if job.status == JobStatus.ERROR:
                return STATUS_HEADER_LABELS[JobStatus.ERROR], render_status_color(JobStatus.ERROR)
            if job.status == JobStatus.RENDERING:
                if self._encode_is_paused():
                    return PAUSED_BADGE_TEXT, PAUSED_BADGE_COLOR
                return STATUS_HEADER_LABELS[JobStatus.RENDERING], render_status_color(JobStatus.RENDERING)
            return (
                self._in_queue_label_for_clip(clip_path)
                or f"In queue ({job.queue_index})",
                STATUS_COLORS[JobStatus.QUEUED],
            )

        # Preview only shows while the Render Queue actually has clips in it.
        # Portable replaces Preview with the Add to Queue / Queue chip.
        if getattr(self, "_portable_shell", False):
            return None, None
        return PREVIEW_BADGE_TEXT, PREVIEW_BADGE_COLOR

    def update_playback_badge(self):
        if not hasattr(self, "label_playback_badge"):
            return

        text, color = self._playback_badge_for_context()
        badge = self.label_playback_badge
        showing_in_queue = bool(text) and text.strip().lower().startswith("in queue")
        if not getattr(self, "_portable_shell", False):
            self._sync_in_queue_cycle_for_clip(
                self._current_header_clip_path(),
                showing_in_queue=showing_in_queue,
            )
        if not text:
            badge.hide()
            try:
                from PySide6.QtGui import QIcon

                badge.setIcon(QIcon())
            except Exception:
                pass
            if hasattr(self, "update_clip_health_button"):
                self.update_clip_health_button()
            self._sync_portable_queue_header_controls()
            return

        from PySide6.QtCore import QSize
        from PySide6.QtGui import QIcon

        from steempeg.ui import design_tokens as tok
        from steempeg.ui.icon_assets import preview_badge_icon, queue_chip_icon

        r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
        label = text.strip()
        low = label.lower()
        icon_px = int(getattr(self, "_player_header_status_icon", 18) or 18)
        pad = getattr(self, "_player_header_status_pad", None) or "4px 12px 4px 10px"
        font_px = int(getattr(self, "_player_header_status_font", 13) or 13)
        min_h = int(getattr(self, "_player_header_status_min_h", 30) or 30)
        if low == "rendering":
            # Static tinted cube left of “Rendering” (mirrors Healthy icon+text).
            badge.setText(f" {label}")
            badge.setIcon(rendering_badge_icon(color, icon_px))
            badge.setIconSize(QSize(icon_px, icon_px))
        elif low == "paused":
            # Same pauserender bars as the dash Pause button, yellow plaque tint.
            badge.setText(f" {label}")
            badge.setIcon(paused_badge_icon(color, icon_px))
            badge.setIconSize(QSize(icon_px, icon_px))
        elif low == "canceled":
            badge.setText(f" {label}")
            badge.setIcon(canceled_badge_icon(color, icon_px))
            badge.setIconSize(QSize(icon_px, icon_px))
        elif low == "error":
            # Untinted issue.png — already a yellow warning triangle.
            badge.setText(f" {label}")
            badge.setIcon(error_badge_icon(icon_px))
            badge.setIconSize(QSize(icon_px, icon_px))
        elif low == "completed":
            badge.setIcon(completed_badge_icon(color, icon_px))
            badge.setIconSize(QSize(icon_px, icon_px))
            badge.setText(f" {label}")
        elif low.startswith("in queue"):
            # Match desktop health chip height (was squashed at 16px + 2px pad).
            badge.setIcon(queue_chip_icon(icon_px, color=color))
            badge.setIconSize(QSize(icon_px, icon_px))
            badge.setText(f" {label}")
        elif low == "preview":
            badge.setIcon(preview_badge_icon(icon_px, color=color))
            badge.setIconSize(QSize(icon_px, icon_px))
            badge.setText(f" {label}")
        else:
            badge.setIcon(QIcon())
            badge.setText(label)
        badge.setMinimumHeight(min_h)
        badge.setMinimumWidth(0)
        badge.setMaximumWidth(16777215)
        try:
            from steempeg.ui.player_header_layout import player_header_chip_qfont

            badge.setFont(player_header_chip_qfont(font_px))
        except Exception:
            pass
        badge.setStyleSheet(
            f"QPushButton {{"
            f"color: {color};"
            f"background-color: rgba({r}, {g}, {b}, 0.18);"
            f"border: 2px solid {color};"
            f"border-radius: 8px;"
            f"padding: {pad};"
            f"font-weight: bold;"
            f"font-size: {font_px}px;"
            f"font-family: {tok.FONT_APP};"
            f"}}"
        )
        badge.show()
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()
        self._sync_portable_queue_header_controls()

    def _sync_portable_queue_header_controls(self) -> None:
        # Queue # circles on ClipCards — desktop + portable (not portable-like).
        # Debounce: full grid walk on every Preview/Healthy paint freezes footer clicks.
        if hasattr(self, "refresh_clip_queue_badges") or hasattr(
            self, "refresh_portable_clip_queue_badges"
        ):
            self._schedule_refresh_clip_queue_badges()
        if not getattr(self, "_portable_shell", False):
            return
        try:
            from steempeg.ui.portable.chrome import sync_portable_queue_header

            sync_portable_queue_header(self)
        except Exception:
            pass
        # Keep portable theatre CTA label in sync (count stays on Queue chip).
        try:
            from steempeg.ui.portable.chrome import sync_portable_render_button

            sync_portable_render_button(self)
        except Exception:
            pass

    def _schedule_refresh_clip_queue_badges(self, delay_ms: int = 80) -> None:
        timer = getattr(self, "_queue_badge_refresh_timer", None)
        if timer is None:
            timer = QTimer(getattr(self, "ui", None))
            timer.setSingleShot(True)
            timer.timeout.connect(self._run_scheduled_clip_queue_badge_refresh)
            self._queue_badge_refresh_timer = timer
        timer.start(max(0, int(delay_ms)))

    def _run_scheduled_clip_queue_badge_refresh(self) -> None:
        if hasattr(self, "refresh_clip_queue_badges"):
            try:
                self.refresh_clip_queue_badges()
                return
            except Exception:
                pass
        if hasattr(self, "refresh_portable_clip_queue_badges"):
            try:
                self.refresh_portable_clip_queue_badges()
            except Exception:
                pass

    def _apply_header_from_job(self, job):
        if not job or not hasattr(self, "custom_text_label"):
            return
        from steempeg.ui.player_header_layout import set_player_header_game_text

        # ``format_player_header_html`` splits ``date\\ntime`` and ignores
        # duration values mis-stored in ``clip_time`` on older jobs.
        set_player_header_game_text(
            self,
            (job.game_name or "").strip() or "—",
            date=job.clip_date or "",
            time=job.clip_time or "",
            duration=getattr(job, "duration_label", "") or "",
        )
        if hasattr(self, "custom_icon_label"):
            icon_path = resolve_job_game_icon_path(
                getattr(self, "cache_dir", "") or "", job
            )
            unknown = get_resource_path("unknown_icon.png")
            path = icon_path if icon_path and os.path.isfile(icon_path) else unknown
            if path and os.path.isfile(path):
                from steempeg.ui.icon_shape import shaped_game_icon_pixmap
                from steempeg.ui.icon_utils import apply_square_icon
                from steempeg.ui.player_header_layout import player_header_icon_px

                if icon_path and os.path.isfile(icon_path):
                    self.current_game_icon = icon_path
                icon_px = player_header_icon_px(self)
                src = QPixmap(path)
                shaped = shaped_game_icon_pixmap(src, icon_px) if not src.isNull() else None
                apply_square_icon(self.custom_icon_label, shaped, icon_px)

    def _sync_queue_job_render_status(self, job, success, error_msg, output_file: str = ""):
        """Update the queue row for this encode (by id, else same clip_path)."""
        if job is None:
            return
        target = self.render_queue.get(getattr(job, "id", ""))
        if target is None:
            clip_path = getattr(job, "clip_path", None)
            if clip_path:
                matches = self.render_queue.find_all_by_clip_path(clip_path) or []
                for candidate in matches:
                    if candidate.status == JobStatus.RENDERING:
                        target = candidate
                        break
                if target is None and len(matches) == 1:
                    target = matches[0]
                elif target is None and matches:
                    target = matches[0]
        if target is None:
            target = job
        if success:
            target.status = JobStatus.COMPLETED
            if output_file:
                target.output_file = output_file
        elif "cancelled by user" in (error_msg or "").lower():
            target.status = JobStatus.QUEUED
            target.error_message = ""
        else:
            target.status = JobStatus.ERROR
            target.error_message = (error_msg or "")[:240]

    def _remove_clip_from_render_queue(self, clip_path: str | None) -> None:
        """Drop every queue row for ``clip_path`` (after a successful export)."""
        if not clip_path or not hasattr(self, "render_queue"):
            return
        matches = self.render_queue.find_all_by_clip_path(clip_path) or []
        ids = [getattr(j, "id", "") for j in matches if getattr(j, "id", "")]
        if ids:
            self.remove_queue_jobs(ids)

    def _queue_source_unavailable_reason(self, clip_path: str) -> str | None:
        """Why this clip or media file cannot encode now."""
        if not clip_path:
            return "Source clip folder is missing."
        if os.path.isfile(clip_path):
            if hasattr(self, "get_rendered_health_report"):
                try:
                    report = self.get_rendered_health_report(clip_path)
                except Exception:
                    report = None
                if report is not None and report.level == health.ClipHealth.DEAD:
                    return "Source media file is Dead and cannot be rendered."
            return None
        if not os.path.isdir(clip_path):
            return "Source clip folder is missing."
        if hasattr(self, "get_clip_health_report"):
            try:
                report = self.get_clip_health_report(clip_path)
            except Exception:
                report = None
            if report is not None and report.level == health.ClipHealth.DEAD:
                cured = hasattr(self, "_is_clip_cured") and self._is_clip_cured(clip_path)
                if not cured:
                    return "Source clip is Dead and cannot be rendered."
        return None

    def _fail_queue_job(
        self, job, message: str, *, batch_mode: bool, notify: bool = True
    ) -> None:
        """Mark a queue job ERROR (visible failed) without removing it."""
        if job is None:
            return
        live = self.render_queue.get(getattr(job, "id", "")) or job
        live.status = JobStatus.ERROR
        live.error_message = (message or "Source clip unavailable.")[:240]
        self._completed_plaque_clip_path = None
        self._error_plaque_clip_path = getattr(live, "clip_path", None)
        logging.warning(
            "Queue job ERROR (source unavailable): %s — %s",
            getattr(live, "clip_path", ""),
            live.error_message,
        )
        self.refresh_render_queue_panel()
        self.update_playback_badge()
        if hasattr(self, "_persist_render_queue"):
            self._persist_render_queue()
        if batch_mode:
            if getattr(self, "_queue_batch_active", False):
                self.process_next_in_queue()
            return
        if notify:
            steempeg_warning(
                self.ui,
                "Cannot render",
                live.error_message,
            )

    def _abort_active_render_as_error(self, message: str) -> bool:
        """Kill the running encode so finish lands as ERROR, not user-cancel."""
        msg = (message or "Source clip folder is missing.").strip()
        thread = getattr(self, "render_thread", None)
        if thread is None or not thread.isRunning():
            return False
        self._pending_render_error_override = msg
        # Do not latch batch cancel — that would stop the queue as a user Cancel.
        logging.warning("Aborting active render as ERROR: %s", msg)
        try:
            thread.cancel()
        except Exception:
            logging.exception("Failed to cancel render thread for source abort")
        return True

    def _on_queue_source_removed(self, clip_path: str) -> None:
        """Clip deleted / gone: fail matching QUEUED jobs; abort active encode."""
        if not clip_path or not hasattr(self, "render_queue"):
            return
        norm = os.path.normpath(clip_path)
        reason = "Source clip folder is missing."
        active = getattr(self, "_active_render_job", None)
        if (
            active is not None
            and os.path.normpath(getattr(active, "clip_path", "") or "") == norm
            and bool(getattr(self, "_is_rendering", False))
        ):
            self._abort_active_render_as_error(reason)

        touched = False
        for job in list(self.render_queue.jobs):
            if os.path.normpath(getattr(job, "clip_path", "") or "") != norm:
                continue
            if job.status == JobStatus.QUEUED:
                job.status = JobStatus.ERROR
                job.error_message = reason[:240]
                touched = True
        if touched:
            logging.warning(
                "Marked queued job(s) ERROR — source removed: %s", clip_path
            )
            self.refresh_render_queue_panel()
            self.update_playback_badge()
            if hasattr(self, "_persist_render_queue"):
                self._persist_render_queue()

    def _clear_queue_selection(self) -> None:
        """Clear the active queue card highlight when preview leaves the queue."""
        self._selected_queue_job_id = None
        if hasattr(self, "render_queue_panel"):
            self.render_queue_panel.clear_selection()

    def refresh_render_queue_panel(
        self, sync_splitter: bool = True, *, include_portable: bool = True
    ):
        """Rebuild the right-side queue list from ``render_queue``."""
        if not hasattr(self, "render_queue_panel"):
            return
        selected_id = getattr(self, "_selected_queue_job_id", None)
        preview_path = self._current_preview_clip_path()
        if selected_id and preview_path:
            job = self.render_queue.get(selected_id)
            if job and os.path.normpath(job.clip_path) != os.path.normpath(preview_path):
                selected_id = None
                self._selected_queue_job_id = None
        skip_rebuild = bool(getattr(self, "_skip_portable_queue_rebuild", False))
        if skip_rebuild:
            # Portable queue click: selection-only. Rebuilding desktop cards with
            # setParent(None) flashes orphan windows on Linux and can hang Qt.
            panel = self.render_queue_panel
            panel._selected_id = selected_id
            for card in getattr(panel, "_card_widgets", []) or []:
                try:
                    card.set_selected(getattr(card, "_job_id", None) == selected_id)
                except RuntimeError:
                    pass
        else:
            self.render_queue_panel.refresh(
                self.render_queue.jobs,
                selected_id,
            )
        self._update_start_button_label()
        self._sync_queue_scheme_chrome()
        if not getattr(self, "_is_rendering", False):
            self._sync_queue_player_and_dash_chrome()
        if include_portable:
            sidebar = getattr(self, "_portable_queue_sidebar", None)
            if sidebar is not None:
                try:
                    if skip_rebuild:
                        if hasattr(sidebar, "sync_selection"):
                            sidebar.sync_selection(selected_id)
                    elif hasattr(sidebar, "refresh"):
                        sidebar.refresh()
                except RuntimeError:
                    self._portable_queue_sidebar = None
        if sync_splitter:
            self._sync_queue_splitter_visibility()
        self.update_playback_badge()
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()

    def _sync_queue_splitter_visibility(self):
        if not hasattr(self, "right_h_splitter"):
            return
        # Theatre and fullscreen own the layout and keep the queue collapsed. Many
        # unrelated events (render progress, queue add/remove, refresh) funnel through
        # here, so without this guard the panel pops back open mid-immersive.
        if getattr(self, "is_theater", False) or getattr(self, "is_fullscreen", False):
            if hasattr(self, "_clamp_queue_panel_for_immersive"):
                self._clamp_queue_panel_for_immersive(True)
            if hasattr(self, "_close_queue_pane"):
                self._close_queue_pane()
            else:
                total = sum(self.right_h_splitter.sizes()) or self.right_h_splitter.width()
                self.right_h_splitter.setSizes([max(int(total), 1), 0])
            return

        if hasattr(self, "_clamp_queue_panel_for_immersive"):
            self._clamp_queue_panel_for_immersive(False)

        # Always allow collapse — locking the pane open while jobs exist made the
        # nested minimumWidth shove Clips Manager on the outer splitter.
        self.right_h_splitter.setCollapsible(1, True)
        main = getattr(getattr(self, "ui", None), "main_splitter", None)
        if main is not None:
            main.setCollapsible(0, True)

        sizes = self.right_h_splitter.sizes()
        total = sum(sizes) if sum(sizes) > 0 else self.right_h_splitter.width()
        queue_w = (
            self._queue_pane_width()
            if hasattr(self, "_queue_pane_width")
            else (int(sizes[1]) if len(sizes) >= 2 else 0)
        )
        has_jobs = len(self.render_queue) > 0
        had_jobs = bool(getattr(self, "_queue_sync_had_jobs", False))
        self._queue_sync_had_jobs = has_jobs

        if has_jobs:
            if not bool(getattr(self, "_queue_user_collapsed", False)):
                self.render_queue_panel.show()
            if not had_jobs:
                # Fresh jobs — clear any prior user-collapse and open once.
                self._queue_user_collapsed = False
                if hasattr(self, "_persist_queue_panel_open"):
                    self._persist_queue_panel_open(True)
            # Auto-open only when jobs first appear, or when the pane is shut
            # without a user-collapse latch (theatre exit safety). Never reopen
            # on routine refreshes (clip select, progress ticks, Leave/Resume).
            # Scrap ≤48 counts as shut — closed panes often sit at PANE_FREED (1).
            should_open = (
                queue_w <= 48
                and not bool(getattr(self, "_queue_user_collapsed", False))
                and not bool(getattr(self, "_splitter_dragging", False))
                and (
                    not had_jobs
                    or bool(getattr(self, "_queue_splitter_restore_open", False))
                )
            )
            if should_open and hasattr(self, "_open_queue_in_right_splitter"):
                self._open_queue_in_right_splitter()
                if hasattr(self, "_persist_queue_panel_open"):
                    self._persist_queue_panel_open(True)
            self._queue_splitter_restore_open = False
        else:
            self.render_queue_panel.show()
            if bool(getattr(self, "_queue_user_collapsed", False)) or (
                had_jobs and queue_w > 0
            ):
                self._selected_queue_job_id = None
                if hasattr(self, "_close_queue_pane"):
                    self._close_queue_pane()
                else:
                    self.right_h_splitter.setSizes([max(int(total), 1), 0])
            elif queue_w <= 0 and hasattr(self, "_set_queue_pane_closed"):
                # Empty + already shut: keep maxWidth clamped, handle visible.
                self._set_queue_pane_closed(True)

        if hasattr(self, "sync_queue_minimum"):
            self.sync_queue_minimum()
