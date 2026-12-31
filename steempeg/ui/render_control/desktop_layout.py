"""Render queue persistence, desktop dock/portable-like layout, and clip session state."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QDialog
from steempeg.render.quality_presets import is_direct_copy_text, is_original_reencode_text
from steempeg.render.queue import (
    JobStatus,
    load_queue_from_file,
    save_queue_payload_to_file,
    save_queue_to_file,
)
from steempeg.core.trim_model import snapshot_from_settings
from steempeg.render.queue_history import (
    append_batch,
    clear_history,
    load_history,
    snapshot_queue_batch,
)
from steempeg.ui.widgets.combo_chrome import find_enabled_combo_text, set_combo_item_enabled
from steempeg.ui.render_job_builder import apply_job_settings_to_ui, snapshot_settings_from_ui
from steempeg.ui.render_control.quality_and_target import _source_vbitrate_label
from steempeg.ui.render_control.constants import _DEFAULT_CLIP_SESSION, _render_history_file_has_batches


class RenderDesktopLayoutMixin:
    """Mixin slice extracted from ``steempeg.ui.render_controller.RenderMixin``."""

    def _queue_persist_path(self) -> str:
        return os.path.join(self.cache_dir, "render_queue.json")

    def _queue_history_path(self) -> str:
        return os.path.join(self.cache_dir, "render_queue_history.json")

    def _archive_batch_to_history(self, *, cancelled: bool = False) -> None:
        started = getattr(self, "_batch_started_at", None)
        if not started:
            return
        batch = snapshot_queue_batch(
            self.render_queue,
            started_at=started,
            cancelled=cancelled,
            elapsed_seconds=getattr(self, "_last_batch_elapsed_sec", None),
            pause_seconds=getattr(self, "_last_batch_pause_sec", None),
        )
        self._batch_started_at = None
        if not batch.jobs:
            return
        try:
            append_batch(self._queue_history_path(), batch)
            self._invalidate_render_history_cache()
        except OSError as exc:
            logging.warning("Could not save render history: %s", exc)

    def _archive_single_render_to_history(self, job, output_file: str) -> None:
        from steempeg.render.queue_history import append_batch, snapshot_completed_job

        try:
            batch = snapshot_completed_job(
                job,
                output_file,
                elapsed_seconds=getattr(self, "_last_render_elapsed_sec", None),
                pause_seconds=getattr(self, "_last_render_pause_sec", None),
            )
            append_batch(self._queue_history_path(), batch)
            self._invalidate_render_history_cache()
        except OSError as exc:
            logging.warning("Could not save render history: %s", exc)

    def _save_render_companion_meta(
        self,
        job,
        output_file: str,
        *,
        expected_duration_override: float | None = None,
    ) -> None:
        if not output_file or not job:
            return
        try:
            from steempeg.core.rendered_health import (
                apply_assessment_to_companion,
                assess_rendered_health,
            )
            from steempeg.core.rendered_media import (
                duration_from_source_clip,
                is_sane_media_duration,
                load_rendered_companion_meta,
                parse_app_id_from_clip_folder,
                parse_app_id_from_name,
                save_rendered_companion_meta,
            )

            source_path = job.clip_path or ""
            source_game_name = job.game_name or ""
            source_icon_path = job.game_icon_path or ""
            if source_path and os.path.isfile(source_path):
                src_meta = load_rendered_companion_meta(
                    source_path, cache_dir=getattr(self, "cache_dir", None)
                ) or {}
                app_id = str(src_meta.get("app_id") or "")
                origin_clip = str(src_meta.get("clip_path") or "")
                if origin_clip and os.path.isdir(origin_clip):
                    source_path = origin_clip
                if not app_id:
                    origin_name = os.path.basename(source_path)
                    app_id = (
                        parse_app_id_from_name(origin_name)
                        or parse_app_id_from_clip_folder(origin_name)
                    )
                source_game_name = str(src_meta.get("game_name") or source_game_name)
                source_icon_path = str(src_meta.get("game_icon_path") or source_icon_path)
            else:
                clip_name = os.path.basename(source_path)
                app_id = (
                    parse_app_id_from_name(clip_name)
                    or parse_app_id_from_clip_folder(clip_name)
                )
            expected_sec = None
            measured_durations = None
            s = job.settings
            trim_snap = snapshot_from_settings(s)
            if expected_duration_override is not None and expected_duration_override > 0:
                expected_sec = float(expected_duration_override)
            elif trim_snap.is_trim_mode and trim_snap.total_duration_ms > 0:
                expected_sec = trim_snap.total_duration_ms / 1000.0
            elif not trim_snap.is_trim_mode:
                # Full-clip job: source length is a fair abort/mismatch check.
                # Trim jobs must NOT use full source — that caused false "849s vs 12s".
                worker = getattr(self, "render_thread", None)
                clocks = getattr(worker, "copy_durations", None)
                if clocks and getattr(worker, "output_file", None) == output_file:
                    expected_sec, stream_sec, format_sec = clocks
                    measured_durations = (stream_sec, format_sec)
                else:
                    if os.path.isfile(job.clip_path):
                        from steempeg.core.rendered_media import probe_media_duration_sec

                        expected_sec = probe_media_duration_sec(job.clip_path)
                    else:
                        expected_sec = duration_from_source_clip(job.clip_path)
            if not is_sane_media_duration(expected_sec):
                expected_sec = None

            quality = getattr(s, "quality_text", "") or ""
            stream_copy = is_direct_copy_text(quality) and "Target File" not in quality
            if stream_copy and trim_snap.is_trim_mode and trim_snap.total_duration_ms > 0:
                # Trimmed Original is re-encoded so the cut can start mid-chunk.
                stream_copy = False

            save_rendered_companion_meta(
                output_file,
                app_id=app_id,
                game_name=source_game_name,
                clip_path=source_path,
                game_icon_path=source_icon_path,
                duration_sec=None,
                expected_duration_sec=expected_sec,
                stream_copy=stream_copy,
                cache_dir=getattr(self, "cache_dir", None),
            )
            assessment = assess_rendered_health(
                output_file,
                expected_duration_sec=expected_sec,
                cache_dir=getattr(self, "cache_dir", None),
                measured_durations=measured_durations,
            )
            apply_assessment_to_companion(
                output_file,
                assessment,
                cured=False,
                stream_copy=stream_copy,
                expected_duration_sec=expected_sec,
                extra={
                    "app_id": app_id or "",
                    "game_name": source_game_name or "",
                    "clip_path": source_path or "",
                    "game_icon_path": source_icon_path or "",
                },
                cache_dir=getattr(self, "cache_dir", None),
            )
            if hasattr(self, "_store_rendered_health_cache"):
                self._store_rendered_health_cache(output_file, assessment)
            self._rendered_output_meta_index = None
        except Exception as exc:
            logging.debug("Rendered companion meta not saved: %s", exc)

    def _show_batch_complete_dialog(self, jobs=None) -> None:
        from steempeg.ui.batch_complete_dialog import BatchCompleteChoice, BatchCompleteDialog

        jobs = list(jobs if jobs is not None else self.render_queue.jobs)
        if not jobs:
            return
        parent = self.ui.window() if hasattr(self.ui, "window") else self.ui
        dlg = BatchCompleteDialog(
            jobs,
            parent=parent,
            cache_dir=getattr(self, "cache_dir", None),
            elapsed_seconds=getattr(self, "_last_batch_elapsed_sec", None),
            pause_seconds=getattr(self, "_last_batch_pause_sec", None),
        )
        dlg.open_output_requested.connect(self.open_rendered_file)
        dlg.open_in_rendered_requested.connect(self.open_in_rendered_videos)
        dlg.open_source_clip_requested.connect(self.open_source_clip)
        # History is archived before this window; completed batches always leave the queue.
        self._clear_render_queue_silent()
        try:
            accepted = dlg.exec() == QDialog.DialogCode.Accepted
            choice = dlg.choice() if accepted else None
        finally:
            dlg.deleteLater()
        if not accepted:
            return
        if choice == BatchCompleteChoice.OPEN_HISTORY:
            self.show_render_queue_history()

    def _show_render_complete_dialog(self, job, output_file: str) -> None:
        from steempeg.ui.render_complete_dialog import RenderCompleteChoice, RenderCompleteDialog

        clip_path = getattr(job, "clip_path", None)
        queue_rows = (
            self.render_queue.find_all_by_clip_path(clip_path)
            if clip_path and hasattr(self, "render_queue")
            else []
        )
        if queue_rows:
            self._remove_clip_from_render_queue(clip_path)
        parent = self.ui.window() if hasattr(self.ui, "window") else self.ui
        dlg = RenderCompleteDialog(
            job,
            output_file,
            parent=parent,
            cache_dir=getattr(self, "cache_dir", None),
            elapsed_seconds=getattr(self, "_last_render_elapsed_sec", None),
            pause_seconds=getattr(self, "_last_render_pause_sec", None),
        )
        dlg.open_in_rendered_requested.connect(self.open_in_rendered_videos)
        dlg.raise_()
        dlg.activateWindow()
        try:
            accepted = dlg.exec() == QDialog.DialogCode.Accepted
            choice = dlg.choice() if accepted else None
        finally:
            dlg.deleteLater()
        if not accepted:
            return
        if choice == RenderCompleteChoice.OPEN_FOLDER:
            self.open_rendered_folder(output_file)
        elif choice == RenderCompleteChoice.PLAY:
            self.open_rendered_file(output_file)
        elif choice == RenderCompleteChoice.OPEN_HISTORY:
            self.show_render_queue_history()

    def open_render_queue_from_express(self) -> None:
        """Raise Steempeg and reveal the queue without starting it."""
        self.bring_main_window_forward()
        if getattr(self, "_portable_shell", False):
            from steempeg.ui.portable.chrome import open_portable_render_settings

            open_portable_render_settings(self)
            return

        if getattr(self, "is_fullscreen", False):
            self.toggle_fullscreen()
        if getattr(self, "is_theater", False):
            self.toggle_theater_mode()
        self.render_queue_panel.show_page("queue")
        if not self._queue_hover_is_floating():
            self._queue_user_collapsed = False
        self._set_queue_pane_closed(False)

    def show_render_queue_history(self) -> None:
        from steempeg.ui.render_queue_history import RenderQueueHistoryDialog

        from steempeg.ui import design_tokens as tok
        from steempeg.ui import ui_theme as ut

        batches = getattr(self, "_render_history_cache", None)
        if batches is None:
            batches = load_history(self._queue_history_path())
            self._render_history_cache = batches
        if ut.get_ui_theme() == ut.UI_THEME_DEFAULT:
            theme = tok.chrome_theme_colors(
                getattr(self, "_chrome_theme", tok.DEFAULT_CHROME_THEME)
            )
        else:
            theme = ut.chrome_colors_for_active()
        dlg = RenderQueueHistoryDialog(
            batches, parent=self.ui, cache_dir=self.cache_dir,
            bar_color=theme["title_bar"], bg_color=theme["app_bg"],
        )
        dlg.open_output_requested.connect(self.open_rendered_file)
        dlg.open_in_rendered_requested.connect(self.open_in_rendered_videos)
        dlg.open_source_clip_requested.connect(self.open_source_clip)
        try:
            if dlg.exec() == 2:
                clear_history(self._queue_history_path())
                self._render_history_cache = []
                self._rendered_output_meta_index = None
        finally:
            dlg.deleteLater()

    def preload_render_history(self, *, announce: bool = False) -> None:
        """Load render history JSON off the UI thread (startup / refresh)."""
        if getattr(self, "_history_preload_running", False):
            return
        if getattr(self, "_render_history_cache", None) is not None and not announce:
            return

        from steempeg.ui.library.history_load_worker import HistoryLoadWorker

        path = self._queue_history_path()
        # A fresh install has no render_queue_history.json. Announcing a load
        # then looks like the app is searching for something that is not there.
        # An update that kept cache still has the file, and that one is announced.
        if announce and not _render_history_file_has_batches(path):
            if getattr(self, "_render_history_cache", None) is None:
                self._render_history_cache = []
            if hasattr(self, "update_status_indicator"):
                self.update_status_indicator("Ready", "ready")
            logging.info("Render history preload skipped: no saved batches")
            return
        self._history_preload_running = True
        if announce and hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Loading render history…", "busy", scan_phase="search")

        worker = HistoryLoadWorker(path, parent=self.ui if hasattr(self, "ui") else None)
        self._history_load_worker = worker

        def _ok(batches):
            self._history_preload_running = False
            self._render_history_cache = batches or []
            self._rendered_output_meta_index = None
            if announce and hasattr(self, "update_status_indicator"):
                self.update_status_indicator("Ready", "ready")
            logging.info("Render history preloaded: %d batches", len(self._render_history_cache))

        def _fail(msg: str):
            self._history_preload_running = False
            self._render_history_cache = []
            if announce and hasattr(self, "update_status_indicator"):
                self.update_status_indicator("Ready", "ready")
            logging.warning("Render history preload failed: %s", msg)

        worker.finished_ok.connect(_ok)
        worker.failed.connect(_fail)
        worker.start()

    def _invalidate_render_history_cache(self) -> None:
        self._render_history_cache = None
        self._rendered_output_meta_index = None

    def _queue_persist_lock(self):
        """Returns the lock that serializes queue file writes across threads."""
        lock = getattr(self, "_queue_persist_lock_obj", None)
        if lock is None:
            import threading

            lock = threading.Lock()
            self._queue_persist_lock_obj = lock
        return lock

    def _next_queue_persist_generation(self) -> int:
        """Bumps and returns the counter that marks the newest queue snapshot."""
        generation = int(getattr(self, "_queue_persist_generation", 0)) + 1
        self._queue_persist_generation = generation
        return generation

    def _persist_render_queue(self) -> bool:
        """Writes the current queue to disk right away on the calling thread."""
        self._next_queue_persist_generation()
        with self._queue_persist_lock():
            try:
                save_queue_to_file(self._queue_persist_path(), self.render_queue)
            except OSError as exc:
                logging.warning("Could not save render queue: %s", exc)
                return False
        return True

    def _persist_render_queue_async(self) -> None:
        """Snapshot queue JSON on the UI thread; write the file off-thread.

        Used after Add so disk I/O does not contend with card rebuild on the
        same click. Other call sites keep the synchronous persist (quit-safe).
        A snapshot that is older than the last write by the time its thread
        runs is dropped, so a stale queue never overwrites a newer one.
        """
        import threading

        try:
            path = self._queue_persist_path()
            payload = self.render_queue.to_json_list()
        except Exception:
            logging.exception("Could not snapshot render queue for async save")
            self._persist_render_queue()
            return

        generation = self._next_queue_persist_generation()
        lock = self._queue_persist_lock()

        def _write() -> None:
            with lock:
                if generation != getattr(self, "_queue_persist_generation", 0):
                    return
                try:
                    save_queue_payload_to_file(path, payload)
                except OSError as exc:
                    logging.warning("Could not save render queue: %s", exc)

        threading.Thread(
            target=_write, name="steempeg-queue-persist", daemon=True
        ).start()

    def _load_persisted_render_queue(self) -> None:
        if not hasattr(self, "render_queue"):
            return
        loaded = load_queue_from_file(self._queue_persist_path())
        if loaded:
            self.render_queue = loaded
            self._selected_queue_job_id = None

    def _start_render_icon_mode(self, *, pending_queue: int | None = None) -> str:
        """Select START RENDER / Render Queue icon mode from active render settings."""
        if pending_queue is None:
            pending_queue = (
                self._queue_pending_count() if self._queue_drives_start_cta() else 0
            )
        if pending_queue > 0:
            return "queue"

        ui = getattr(self, "ui", None)
        deep_chk = getattr(ui, "check_pro_deep_verify", None)
        if deep_chk is not None and deep_chk.isEnabled() and deep_chk.isChecked():
            from steempeg.ui.render_pro_controls import pro_enabled

            if pro_enabled(self):
                return "deep_verify"

        combo_q = getattr(ui, "combo_quality", None)
        quality_text = str(combo_q.currentText() or "") if combo_q is not None else ""
        if is_direct_copy_text(quality_text) or "direct copy" in quality_text.lower():
            return "original"

        combo_enc = getattr(ui, "combo_encoder", None)
        if combo_enc is not None:
            enc_codec = str(combo_enc.currentData(Qt.UserRole) or "").strip().lower()
            enc_text = str(combo_enc.currentText() or "").strip().lower()
            if (
                "cpu" in enc_text
                or "software" in enc_text
                or enc_codec in ("libx264", "libx265", "libaom-av1", "libsvtav1", "cpu")
            ):
                return "cpu"
        return "hw"

    def _sync_start_render_icon(
        self, *, pending_queue: int | None = None, force: bool = False
    ) -> None:
        """Apply the optical-normalized desktop START RENDER / Queue icon."""
        if getattr(self, "_portable_shell", False) or not hasattr(self.ui, "btn_start"):
            return
        from PySide6.QtCore import QSize

        from steempeg.ui.icon_assets import start_render_mode_icon

        mode = self._start_render_icon_mode(pending_queue=pending_queue)
        if not force and getattr(self, "_start_render_icon_mode_cached", None) == mode:
            return
        self._start_render_icon_mode_cached = mode
        icon_sz = 18
        self.ui.btn_start.setIcon(start_render_mode_icon(mode, icon_sz))
        self.ui.btn_start.setIconSize(QSize(icon_sz, icon_sz))

    def _update_start_button_label(self) -> None:
        if not hasattr(self.ui, "btn_start"):
            return
        pending = self._queue_pending_count() if self._queue_drives_start_cta() else 0
        btn = self.ui.btn_start
        # Desktop: normalized glyph matching Logs optical size before the label.
        if not getattr(self, "_portable_shell", False):
            self._sync_start_render_icon(pending_queue=pending, force=True)
            if pending > 0:
                btn.setText(f" Render Queue ({pending})")
            else:
                btn.setText(" START RENDER")
        else:
            if pending > 0:
                btn.setText(f"🚩 Render Queue ({pending})")
            else:
                btn.setText("🚩 START RENDER")
        # Any label refresh must not leave a pending queue with a dead Start button.
        if self._queue_drives_start_cta() and not getattr(self, "_is_rendering", False):
            btn.setEnabled(True)
        if getattr(self, "_portable_shell", False):
            from steempeg.ui.portable import sync_portable_render_button

            sync_portable_render_button(self)
        else:
            self._sync_dash_render_settings_button()
        try:
            filt = getattr(btn, "_press_feedback_filter", None)
            if filt is not None:
                filt.sync_rest()
        except Exception:
            pass

    def _ensure_dash_render_settings_button(self) -> None:
        """Purple «Render Settings» next to Start — Like a Portable mode only."""
        if getattr(self, "btn_render_settings", None) is not None:
            try:
                self.btn_render_settings.objectName()
                return
            except RuntimeError:
                pass
        from PySide6.QtCore import QSize
        from PySide6.QtWidgets import QPushButton, QSizePolicy

        from steempeg.ui.icon_assets import render_settings_icon

        style = getattr(self, "_dash_btn_style_render_settings", None)
        if not style:
            style = (
                "QPushButton {{ font-family: <<FONT>>; "
                "font-size: {font}px; font-weight: bold; background-color: #5a4b7a; color: #ffffff; "
                "border: 2px solid #8e7cc3; border-radius: {radius}px; padding: {pad}; }}"
                "QPushButton:hover {{ background-color: #6b5a8e; border: 2px solid #b29ae7; }}"
                "QPushButton:pressed {{ background-color: #3a324a; border: 2px solid #8e7cc3; }}"
                "QPushButton:disabled {{ background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }}"
            )
            self._dash_btn_style_render_settings = style

        fmt = getattr(self, "_fmt_dash_btn", None)
        if callable(fmt):
            qss = fmt(style)
        else:
            qss = style.replace("<<FONT>>", tok.FONT_APP).format(
                font=12, radius=8, pad="6px 14px"
            )

        # Parent before setVisible. A parentless button maps as its own
        # «Steempeg» window during startup, beside the launch splash.
        btn = QPushButton(getattr(self, "ui", None))
        btn.setObjectName("btn_render_settings")
        btn.setText(" Render Settings")
        btn.setIcon(render_settings_icon(18))
        btn.setIconSize(QSize(18, 18))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip("Open render settings in a floating window (click again to close)")
        btn.setAutoDefault(False)
        btn.setDefault(False)
        btn.setFixedHeight(36)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        btn.setStyleSheet(qss)
        btn.clicked.connect(self.toggle_desktop_render_settings)
        self.btn_render_settings = btn
        self._sync_dash_render_settings_button()
        try:
            from steempeg.ui.widgets.press_feedback import install_press_feedback_chip

            install_press_feedback_chip(btn)
        except Exception:
            pass

    def _sync_dash_render_settings_button(self) -> None:
        btn = getattr(self, "btn_render_settings", None)
        if btn is None:
            return
        show = self._desktop_render_layout_is_portable_like()
        btn.setVisible(show)
        previewing_export = (
            hasattr(self, "_is_previewing_rendered_media")
            and self._is_previewing_rendered_media()
        )
        dead_rendered = previewing_export and not self._resolve_export_clip_path()
        btn.setEnabled(self._queue_is_active() or not dead_rendered)
        open_dlg = getattr(self, "_desktop_render_settings_dlg", None)
        try:
            if open_dlg is not None:
                job = (
                    self._desktop_queue_settings_job()
                    or self._desktop_render_settings_context_job()
                )
                target_id = job.id if job is not None else None
                if open_dlg.queue_job_id != target_id:
                    open_dlg.close_and_return()
                    return
            is_open = open_dlg is not None and open_dlg.isVisible() and not open_dlg.isMinimized()
        except RuntimeError:
            is_open = False
        if is_open:
            btn.setText(" Close Settings")
        else:
            btn.setText(" Render Settings")
        try:
            filt = getattr(btn, "_press_feedback_filter", None)
            if filt is not None:
                filt.sync_rest()
        except Exception:
            pass

    def _desktop_render_layout_is_portable_like(self) -> bool:
        if getattr(self, "_portable_shell", False):
            return False
        from steempeg.ui.settings_prefs import (
            DESKTOP_RENDER_LIKE_A_PORTABLE,
            load_desktop_render_layout,
        )

        settings = {}
        if hasattr(self, "load_user_settings"):
            try:
                settings = self.load_user_settings() or {}
            except Exception:
                settings = {}
        return load_desktop_render_layout(settings) == DESKTOP_RENDER_LIKE_A_PORTABLE

    def _portable_like_middle_splitter_enabled(self) -> bool:
        if not self._desktop_render_layout_is_portable_like():
            return False
        from steempeg.ui.settings_prefs import load_portable_like_middle_splitter

        settings = {}
        if hasattr(self, "load_user_settings"):
            try:
                settings = self.load_user_settings() or {}
            except Exception:
                settings = {}
        return load_portable_like_middle_splitter(settings)

    def apply_desktop_render_layout(self) -> None:
        """Apply Settings → It's a Desktop / Like a Portable (live, no restart)."""
        # Legacy Trim-adjacent Render CTA — always off (replaced by dash button).
        legacy = getattr(self, "btn_player_render", None)
        if legacy is not None:
            try:
                legacy.hide()
            except RuntimeError:
                pass
        portable_like = self._desktop_render_layout_is_portable_like()
        bottom = getattr(self, "bottom_v_wrap", None)
        neo = getattr(self, "neo_wrapper", None)
        garage = getattr(self, "_neo_chrome_garage", None)
        bottom_still_glued = False
        if bottom is not None:
            try:
                bottom_still_glued = int(bottom.maximumHeight()) < 100000
            except RuntimeError:
                bottom_still_glued = False
        neo_parked = bool(
            getattr(self, "_neo_dock_home", None)
            or (neo is not None and garage is not None and neo.parentWidget() is garage)
        )
        leaving_portable = not portable_like and (
            bool(getattr(self, "_desktop_layout_was_portable_like", False))
            or bottom_still_glued
            or neo_parked
        )
        if not portable_like:
            from steempeg.ui.desktop_render_settings import close_desktop_render_settings

            close_desktop_render_settings(self)
        # Before chrome mutates the splitter: remember a tall Desktop dock so
        # Like a Portable glue cannot overwrite settings.json.
        if portable_like and not getattr(self, "_desktop_layout_was_portable_like", False):
            self._snapshot_desktop_v_splitter_before_portable_like()
        self._desktop_layout_was_portable_like = bool(portable_like)
        self._sync_dash_render_settings_button()
        self._sync_portable_like_dock_chrome(
            restore_v_sizes=leaving_portable or portable_like
        )
        try:
            from steempeg.ui.portable_splitter_reveal import (
                sync_portable_splitter_reveal,
            )

            sync_portable_splitter_reveal(self)
        except Exception:
            pass
        if portable_like:
            # Second pass after layout settles — keep user close, else glue open.
            # During startup settle / post-unveil grace a deferred tick paints one
            # sunken-dash frame (Ready / density after the first pin). Glue sync.
            if getattr(self, "_startup_settle_active", False) or getattr(
                self, "_startup_dash_glue_grace", False
            ):
                self._settle_portable_like_dash()
            else:
                QTimer.singleShot(0, self._settle_portable_like_dash)
        elif leaving_portable:
            # Second pass: neo stretch + splitter sizes after reparent/show.
            QTimer.singleShot(0, self._settle_desktop_dock_layout)
        elif hasattr(self, "_desktop_v_splitter_looks_minimal") and hasattr(
            self, "_apply_desktop_main_v_splitter_sizes"
        ):
            # Cold Desktop start / density pass: don't leave a dash-height stub.
            if self._desktop_v_splitter_looks_minimal():
                self._apply_desktop_main_v_splitter_sizes()

    def _settle_portable_like_dash(self) -> None:
        if not self._desktop_render_layout_is_portable_like():
            return
        self._reapply_portable_like_middle_gap()

    def _settle_desktop_dock_layout(self) -> None:
        """Re-apply Desktop dock geometry after Portable→Desktop reparent settles."""
        if self._desktop_render_layout_is_portable_like():
            return
        self._sync_portable_like_dock_chrome(restore_v_sizes=True)

    def _snapshot_desktop_v_splitter_before_portable_like(self) -> None:
        """Keep Desktop dock sizes in memory before glue shrinks the pane.

        Disk is only written by the Desktop drag/close path — never from this
        snapshot — so a cold start into Like a Portable cannot clobber a saved
        Desktop preference with construction defaults.
        """
        v_split = getattr(self, "main_v_splitter", None)
        if v_split is None:
            return
        live = list(v_split.sizes())
        if len(live) < 2:
            return
        dash_h = max(int(self._dash_only_bottom_height()), 1)
        if int(live[1]) <= dash_h + 48:
            return
        if not getattr(self, "_pre_portable_like_v_sizes", None):
            self._pre_portable_like_v_sizes = live

    def _floating_render_settings_holds_neo(self) -> bool:
        """True when Desktop floating settings or Portable Render sheet owns neo.

        Must NOT require dialog visibility. ``DesktopRenderSettingsDialog.__init__``
        registers itself then calls dock chrome sync *before* ``show()`` — an
        ``isVisible()`` gate re-parks neo into the chrome garage and leaves the
        settings host empty black (Desktop Like a Portable + Portable sheet).

        Stale closed-dialog refs must NOT count: that blocked classic Desktop
        neo reclaim and left a tall black void above the dash on clip select.
        """
        neo = getattr(self, "neo_wrapper", None)
        from steempeg.ui.desktop_render_settings import DesktopRenderSettingsDialog
        from steempeg.ui.portable.sheets import PortableRenderSettingsDialog

        # Authoritative: neo already lives under a settings host.
        if neo is not None:
            try:
                w = neo.parentWidget()
            except RuntimeError:
                w = None
            while w is not None:
                if isinstance(
                    w, (DesktopRenderSettingsDialog, PortableRenderSettingsDialog)
                ):
                    return True
                w = w.parentWidget()

        # Mid-init / open: dialog registered and not yet returned neo.
        dlg = getattr(self, "_desktop_render_settings_dlg", None)
        if dlg is not None:
            try:
                dlg.objectName()
                if not getattr(dlg, "_returned", False):
                    return True
            except RuntimeError:
                if getattr(self, "_desktop_render_settings_dlg", None) is dlg:
                    self._desktop_render_settings_dlg = None

        sheet = getattr(self, "_portable_render_sheet_dlg", None)
        if sheet is not None:
            try:
                sheet.objectName()
                # Warm / open sheet claims neo for its right column (stub or live).
                if getattr(sheet, "_neo", None) is not None or getattr(
                    self, "_portable_render_settings_open", False
                ):
                    return True
            except RuntimeError:
                if getattr(self, "_portable_render_sheet_dlg", None) is sheet:
                    self._portable_render_sheet_dlg = None

        return False

    def _neo_is_parked_in_chrome_garage(self) -> bool:
        neo = getattr(self, "neo_wrapper", None)
        garage = getattr(self, "_neo_chrome_garage", None)
        if neo is None or garage is None:
            return False
        try:
            return neo.parentWidget() is garage
        except RuntimeError:
            return False

    def _ensure_docked_neo_visible_for_context(self) -> None:
        """Classic Desktop: don't leave a tall empty dock when neo is parked.

        Like a Portable keeps neo in the floating window / garage by design.
        Classic Desktop must re-dock neo whenever the bottom chrome is meant to
        show settings (clip, queue, or empty stub — never a black void).
        """
        if getattr(self, "_portable_shell", False):
            return
        if self._desktop_render_layout_is_portable_like():
            return
        if self._floating_render_settings_holds_neo():
            return
        if not (
            self._neo_is_parked_in_chrome_garage()
            or getattr(self, "_neo_dock_home", None)
        ):
            return
        self._restore_neo_to_dock_layout()

    def _dash_content_height(self) -> int:
        """Uncompressed render-dashboard height (density metrics + free sizeHint).

        Like a Portable glue used to accept any live ``dash.height()`` in
        ``[80, hint+24]``. Mid-layout that locked a too-short pane and vertically
        squashed Start / Render Settings / Pause / Cancel / Logs.

        Critical: after a glue pass ``bottom_v_wrap`` maxHeight equals the pin, so
        ``dash.sizeHint()`` collapses to that same short value. Re-glue then
        "confirms" the sunken height forever. Measure with constraints lifted.
        """
        dense = getattr(self, "_ui_density", None)
        btn_h = int(getattr(dense, "dash_btn_h", 36) or 36) if dense else 36
        mv = int(getattr(dense, "dash_margin_v", 16) or 16) if dense else 16
        sp = int(getattr(dense, "dash_spacing", 12) or 12) if dense else 12
        # status row ≥24 (queue badge can be 24) + %/bar row + 2px card border
        font = int(getattr(dense, "dash_font", 13) or 13) if dense else 13
        status_row = 24
        pct_row = max(6, font + 6)
        metric = (mv * 2) + (sp * 2) + status_row + pct_row + btn_h + 2
        metric = self._footer_interface_scale().pixels(max(metric, 120))
        dash = getattr(self, "render_dashboard", None)
        if dash is None:
            return metric
        hint = self._unconstrained_dash_height_hint()
        if hint >= self._footer_interface_scale().pixels(80):
            # Honour free hint when it is in a sane band; never let a glued
            # (collapsed) hint shrink us below metrics.
            if hint <= metric + 64:
                return max(hint, metric)
            # Huge stretch-inflated hint — trust metrics only.
            return metric
        return metric

    def _unconstrained_dash_height_hint(self) -> int:
        """sizeHint with Like a Portable min/max height locks temporarily lifted."""
        dash = getattr(self, "render_dashboard", None)
        if dash is None:
            return 0
        bottom = getattr(self, "bottom_v_wrap", None)
        saved = []
        try:
            for widget in (bottom, dash):
                if widget is None:
                    continue
                saved.append(
                    (
                        widget,
                        int(widget.minimumHeight()),
                        int(widget.maximumHeight()),
                    )
                )
                widget.setMinimumHeight(0)
                widget.setMaximumHeight(16777215)
            try:
                dash.ensurePolished()
            except Exception:
                pass
            lay = dash.layout()
            if lay is not None:
                try:
                    lay.activate()
                except Exception:
                    pass
            hint = int(dash.sizeHint().height() or 0)
            if hint < 80:
                hint = int(dash.minimumSizeHint().height() or 0)
            return hint
        except RuntimeError:
            return 0
        finally:
            for widget, mn, mx in saved:
                try:
                    widget.setMinimumHeight(mn)
                    widget.setMaximumHeight(mx)
                except RuntimeError:
                    pass

    def _finalize_startup_dash_geometry(self) -> None:
        """Last pin before unveil — Ready + unconstrained measure + glue (cheap)."""
        if not self._desktop_render_layout_is_portable_like():
            return
        try:
            if hasattr(self, "update_status_indicator"):
                label = getattr(getattr(self, "ui", None), "label_status", None)
                text = label.text() if label is not None else "Ready"
                if not str(text or "").strip():
                    text = "Ready"
                busy = (
                    getattr(self, "_clips_scan_active", False)
                    or getattr(self, "_rendered_scan_active", False)
                    or getattr(self, "_update_check_busy", False)
                    or getattr(self, "_is_rendering", False)
                )
                if not busy and "Ready" in str(text):
                    self.update_status_indicator(str(text), "ready")
        except Exception:
            logging.debug("startup dash Ready stamp failed", exc_info=True)
        self._settle_portable_like_dash()

    def _dash_only_bottom_height(self) -> int:
        """Exact height for the glued render-control strip (no black padding)."""
        from steempeg.ui.layout_defaults import (
            MAIN_V_SPLIT_BOTTOM_PAD,
            PORTABLE_LIKE_MIDDLE_GAP,
        )

        if self._desktop_render_layout_is_portable_like():
            if self._portable_like_middle_splitter_enabled():
                pad = 0
            else:
                pad = int(PORTABLE_LIKE_MIDDLE_GAP)
        else:
            pad = int(MAIN_V_SPLIT_BOTTOM_PAD)
        return pad + self._dash_content_height()

    def _set_main_v_splitter_handle_visible(self, visible: bool) -> None:
        """Show/hide the player↔dash handle (Like a Portable default keeps it gone)."""
        v_split = getattr(self, "main_v_splitter", None)
        if v_split is None:
            return
        try:
            if visible:
                width = int(getattr(self, "_pre_portable_like_v_handle_width", 0) or 0)
                if width <= 0:
                    width = 6
                v_split.setHandleWidth(width)
                if v_split.count() >= 2:
                    handle = v_split.handle(1)
                    if handle is not None:
                        handle.setEnabled(True)
                        handle.show()
            else:
                live = int(v_split.handleWidth() or 0)
                if live > 0:
                    self._pre_portable_like_v_handle_width = live
                v_split.setHandleWidth(0)
                if v_split.count() >= 2:
                    handle = v_split.handle(1)
                    if handle is not None:
                        handle.setEnabled(False)
                        handle.hide()
        except RuntimeError:
            return

    def _pin_dash_queue_header_buttons(self) -> None:
        """Keep Start / Render Settings / Pause / Cancel / Logs from stretching tall.

        Horizontal Expanding is intentional (equal-width row). Vertical must stay
        Fixed + fixed height so a tall bottom pane cannot blow the buttons up.
        """
        from PySide6.QtWidgets import QSizePolicy

        dense = getattr(self, "_ui_density", None)
        btn_h = self._footer_interface_scale().pixels(int(getattr(dense, "dash_btn_h", 36) or 36))
        names = ("btn_start", "btn_pause", "btn_cancel", "btn_logs")
        ui = getattr(self, "ui", None)
        pinned = []
        for name in names:
            btn = getattr(ui, name, None) if ui is not None else None
            if btn is not None:
                pinned.append(btn)
        settings_btn = getattr(self, "btn_render_settings", None)
        if settings_btn is not None:
            pinned.append(settings_btn)
        leave_btn = getattr(self, "_btn_queue_leave_resume", None)
        if leave_btn is not None:
            pinned.append(leave_btn)
        for btn in pinned:
            try:
                btn.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
                )
                btn.setFixedHeight(btn_h)
                btn.setAutoDefault(False)
                btn.setDefault(False)
            except RuntimeError:
                if btn is leave_btn:
                    self._btn_queue_leave_resume = None

    def _ensure_neo_chrome_garage(self):
        """Off-layout host so neo cannot leave a void in bottom_v_wrap."""
        g = getattr(self, "_neo_chrome_garage", None)
        if g is not None:
            try:
                g.objectName()
                return g
            except RuntimeError:
                pass
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        host = getattr(self, "ui", None)
        g = QWidget(host)
        g.setObjectName("neoChromeGarage")
        g.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        g.hide()
        g.setFixedSize(0, 0)
        lay = QVBoxLayout(g)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self._neo_chrome_garage = g
        return g

    def _ensure_dash_in_bottom_wrap(self) -> None:
        """Keep the render dash in bottom_v_wrap (early neo-park can strand it in top)."""
        dash = getattr(self, "render_dashboard", None)
        bottom = getattr(self, "bottom_v_wrap", None)
        if dash is None or bottom is None:
            return
        if dash.parentWidget() is bottom:
            return
        prev = dash.parentWidget()
        prev_lay = prev.layout() if prev is not None else None
        if prev_lay is not None:
            prev_lay.removeWidget(dash)
        lay = bottom.layout()
        if lay is not None:
            lay.addWidget(dash)
            lay.setStretchFactor(dash, 0)

    def _park_neo_away_from_dock(self) -> None:
        """Pull neo out of the vertical splitter so the dash can glue to the bottom."""
        neo = getattr(self, "neo_wrapper", None)
        if neo is None or self._floating_render_settings_holds_neo():
            return
        # Shell still assembling — leave neo in the right-panel tree so the
        # v-splitter routes neo + dash into bottom_v_wrap together.
        if getattr(self, "main_v_splitter", None) is None:
            neo.hide()
            return
        garage = self._ensure_neo_chrome_garage()
        if neo.parentWidget() is garage:
            neo.hide()
            return
        from steempeg.ui.portable.sheets import _borrow_widget

        if not getattr(self, "_neo_dock_home", None):
            self._neo_dock_home = _borrow_widget(neo)
        else:
            parent = neo.parentWidget()
            lay = parent.layout() if parent is not None else None
            if lay is not None:
                lay.removeWidget(neo)
            neo.setParent(None)
        garage.layout().addWidget(neo)
        neo.hide()

    def _restore_neo_to_dock_layout(self) -> None:
        """Put neo back into bottom_v_wrap above the dash (It's a Desktop)."""
        from PySide6.QtWidgets import QSizePolicy

        neo = getattr(self, "neo_wrapper", None)
        if neo is None or self._floating_render_settings_holds_neo():
            return
        bottom = getattr(self, "bottom_v_wrap", None)
        if bottom is None or bottom.layout() is None:
            return
        lay = bottom.layout()
        dash = getattr(self, "render_dashboard", None)

        # Detach from garage / stale parent — always re-dock into bottom_v_wrap.
        parent = neo.parentWidget()
        if parent is not None:
            prev_lay = parent.layout()
            if prev_lay is not None:
                prev_lay.removeWidget(neo)
            neo.setParent(None)

        insert_at = 0
        if dash is not None:
            for i in range(lay.count()):
                item = lay.itemAt(i)
                if item is not None and item.widget() is dash:
                    insert_at = i
                    break
        lay.insertWidget(insert_at, neo)
        self._neo_dock_home = None

        neo.setMaximumHeight(16777215)
        neo.setMinimumHeight(0)
        neo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        neo.show()
        lay.setStretchFactor(neo, 1)
        if dash is not None:
            lay.setStretchFactor(dash, 0)
            # Ensure dash stays the footer strip under neo.
            if dash.parentWidget() is not bottom:
                self._ensure_dash_in_bottom_wrap()
            else:
                # Keep dash after neo even if insert shifted indices.
                dash_idx = -1
                neo_idx = -1
                for i in range(lay.count()):
                    item = lay.itemAt(i)
                    w = item.widget() if item is not None else None
                    if w is neo:
                        neo_idx = i
                    elif w is dash:
                        dash_idx = i
                if neo_idx >= 0 and dash_idx >= 0 and dash_idx < neo_idx:
                    lay.removeWidget(dash)
                    lay.addWidget(dash)
                    lay.setStretchFactor(dash, 0)

    def _unlock_portable_like_dash_for_drag(self) -> None:
        """Lift glued min/max so the v-splitter handle can actually move."""
        bottom = getattr(self, "bottom_v_wrap", None)
        if bottom is None:
            return
        dash_h = max(int(self._dash_only_bottom_height()), 1)
        bottom.setMinimumHeight(0)
        # Cap at dash height — reopenable, but no air gap above the strip.
        bottom.setMaximumHeight(dash_h)

    def _apply_portable_like_dash_closed(self, closed: bool) -> None:
        """Binary dock: open = exact dash height; closed = 0 but still drag-openable."""
        v_split = getattr(self, "main_v_splitter", None)
        bottom = getattr(self, "bottom_v_wrap", None)
        if v_split is None:
            return
        sizes = v_split.sizes()
        total = sum(sizes) if sizes and sum(sizes) > 0 else 0
        live_h = max(int(v_split.height() or 0), 1)
        # After showMaximized, sizes can still be the pre-maximize total for a
        # tick — prefer the live splitter height so the pin is not short.
        total = max(int(total), live_h)
        dash_h = max(int(self._dash_only_bottom_height()), 1)
        self._portable_like_dash_closed = bool(closed)
        self._portable_like_snap_lock = True
        try:
            if closed:
                if bottom is not None:
                    # Never maxHeight=0 — that glued the pane shut permanently.
                    bottom.setMinimumHeight(0)
                    bottom.setMaximumHeight(dash_h)
                v_split.setSizes([total, 0])
            else:
                if bottom is not None:
                    bottom.setMinimumHeight(dash_h)
                    bottom.setMaximumHeight(dash_h)
                v_split.setSizes([max(total - dash_h, 1), dash_h])
        finally:
            self._portable_like_snap_lock = False

    def _portable_like_snap_after_drag(self) -> None:
        """End a handle drag (release or debounce) and binary-snap the dash."""
        self._portable_like_dash_dragging = False
        timer = getattr(self, "_portable_like_snap_timer", None)
        if timer is not None:
            timer.stop()
        if getattr(self, "_portable_like_snap_lock", False):
            return
        if not self._desktop_render_layout_is_portable_like():
            return
        self._snap_portable_like_v_splitter()

    def _ensure_portable_like_splitter_guard(self) -> None:
        if getattr(self, "_portable_like_splitter_guard_connected", False):
            return
        v_split = getattr(self, "main_v_splitter", None)
        if v_split is None:
            return
        v_split.splitterMoved.connect(self._on_portable_like_v_splitter_moved)

        host = self

        class _HandleGuard(QObject):
            def eventFilter(self, obj, event):  # noqa: ANN001
                if not host._desktop_render_layout_is_portable_like():
                    return False
                et = event.type()
                if et == QEvent.Type.MouseButtonPress:
                    if event.button() == Qt.MouseButton.LeftButton:
                        host._portable_like_dash_dragging = True
                        host._unlock_portable_like_dash_for_drag()
                elif et == QEvent.Type.MouseButtonRelease:
                    if event.button() == Qt.MouseButton.LeftButton:
                        host._portable_like_snap_after_drag()
                return False

        guard = _HandleGuard(v_split)
        self._portable_like_handle_guard = guard
        if v_split.count() >= 2:
            handle = v_split.handle(1)
            if handle is not None:
                handle.installEventFilter(guard)
        self._portable_like_splitter_guard_connected = True

    def _on_portable_like_v_splitter_moved(self, _pos: int = 0, _index: int = 0) -> None:
        if not self._desktop_render_layout_is_portable_like():
            return
        if getattr(self, "_portable_like_snap_lock", False):
            return
        # While dragging: leave sizes alone; snap on mouse release (debounced fallback).
        if getattr(self, "_portable_like_dash_dragging", False):
            timer = getattr(self, "_portable_like_snap_timer", None)
            if timer is None:
                parent = getattr(self, "main_v_splitter", None)
                timer = QTimer(parent)
                timer.setSingleShot(True)
                timer.timeout.connect(self._portable_like_snap_after_drag)
                self._portable_like_snap_timer = timer
            timer.start(120)
            return
        # Non-drag size change (programmatic / edge cases) — snap immediately.
        self._unlock_portable_like_dash_for_drag()
        self._snap_portable_like_v_splitter()

    def _glue_portable_like_dash_open(self) -> None:
        """Force bottom pane to exact dash height (no threshold / no air gap)."""
        self._apply_portable_like_dash_closed(False)

    def _reapply_portable_like_middle_gap(self, *, glue: bool = True) -> None:
        """Re-assert player↔dash air gap after library chrome or layout settle.

        ``_sync_library_mode_chrome`` used to stamp a Desktop-only 10px pad on
        ``top_v_wrap`` and only re-glue the splitter — margins stayed wrong on
        cold start until clip select ran the same glue path.
        """
        if not self._desktop_render_layout_is_portable_like():
            return
        from steempeg.ui.layout_defaults import PORTABLE_LIKE_MIDDLE_GAP

        middle_splitter = self._portable_like_middle_splitter_enabled()
        top = getattr(self, "top_v_wrap", None)
        if top is not None:
            top_lay = top.layout()
            if top_lay is not None:
                top_lay.setContentsMargins(0, 0, 0, 0)

        bottom = getattr(self, "bottom_v_wrap", None)
        if bottom is not None:
            lay = bottom.layout()
            if lay is not None:
                if middle_splitter:
                    lay.setContentsMargins(0, 0, 0, 0)
                else:
                    lay.setContentsMargins(0, int(PORTABLE_LIKE_MIDDLE_GAP), 0, 0)

        if middle_splitter:
            self._set_main_v_splitter_handle_visible(True)
            self._ensure_portable_like_splitter_guard()
        else:
            self._set_main_v_splitter_handle_visible(False)
            try:
                from steempeg.ui.portable_splitter_reveal import (
                    sync_portable_splitter_reveal,
                )

                sync_portable_splitter_reveal(self)
            except Exception:
                pass

        if not glue:
            return
        if getattr(self, "_portable_like_dash_closed", False):
            self._apply_portable_like_dash_closed(True)
        else:
            self._glue_portable_like_dash_open()

    def _snap_portable_like_v_splitter(self) -> None:
        """Open = exact dash height glued down; drag small → close (0). Nothing else."""
        v_split = getattr(self, "main_v_splitter", None)
        if v_split is None:
            return
        sizes = v_split.sizes()
        if len(sizes) < 2:
            return
        dash_h = max(int(self._dash_only_bottom_height()), 1)
        threshold = max(28, dash_h // 2)
        was_closed = bool(getattr(self, "_portable_like_dash_closed", False))
        # From shut: any real upward drag opens (don't require half height mid-gesture).
        if was_closed:
            closed = sizes[1] <= 8
        else:
            closed = sizes[1] < threshold
        self._apply_portable_like_dash_closed(closed)

    def _sync_portable_like_dock_chrome(self, *, restore_v_sizes: bool = True) -> None:
        """Like a Portable: dash glued to bottom; middle splitter optional."""
        from PySide6.QtWidgets import QSizePolicy

        neo = getattr(self, "neo_wrapper", None)
        bottom = getattr(self, "bottom_v_wrap", None)
        v_split = getattr(self, "main_v_splitter", None)
        portable_like = self._desktop_render_layout_is_portable_like()
        floating = self._floating_render_settings_holds_neo()

        hw = getattr(self, "hide_watcher", None)
        if hw is not None and hasattr(hw, "set_suppressed"):
            # Suppress while we reparent / setSizes — neo.show() must not race
            # HideWatcher. Portable-like and portable shell keep it suppressed.
            hw.set_suppressed(True)

        # Button visibility can sync before the v-splitter exists; dock geometry waits.
        if v_split is None:
            if portable_like and not floating:
                if neo is not None:
                    neo.hide()
            if hw is not None and hasattr(hw, "set_suppressed"):
                hw.set_suppressed(
                    bool(portable_like)
                    or bool(getattr(self, "_portable_shell", False))
                )
            return

        if not portable_like:
            from steempeg.ui.layout_defaults import (
                DESKTOP_BOTTOM_PANE_SPACING,
                MAIN_V_SPLIT_BOTTOM_PAD,
                MAIN_V_SPLIT_TOP_PAD,
            )

            # Unlock glue BEFORE re-docking neo so stretch can fill the pane.
            top = getattr(self, "top_v_wrap", None)
            if top is not None:
                top_lay = top.layout()
                if top_lay is not None:
                    top_lay.setContentsMargins(0, 0, 0, MAIN_V_SPLIT_TOP_PAD)
            if bottom is not None:
                bottom.setMaximumHeight(16777215)
                bottom.setMinimumHeight(0)
                bottom.setSizePolicy(
                    QSizePolicy.Policy.Preferred,
                    QSizePolicy.Policy.Preferred,
                )
                lay = bottom.layout()
                if lay is not None:
                    lay.setContentsMargins(0, MAIN_V_SPLIT_BOTTOM_PAD, 0, 0)
                    lay.setSpacing(DESKTOP_BOTTOM_PANE_SPACING)
            self._ensure_dash_in_bottom_wrap()
            self._restore_neo_to_dock_layout()
            dash = getattr(self, "render_dashboard", None)
            if dash is not None:
                dash.setSizePolicy(
                    QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
                )
                self._pin_dash_queue_header_buttons()
            self._set_main_v_splitter_handle_visible(True)
            v_split.setStretchFactor(0, 1)
            v_split.setStretchFactor(1, 1)
            if restore_v_sizes:
                saved = getattr(self, "_pre_portable_like_v_sizes", None)
                if saved and len(saved) >= 2 and saved[1] > 80:
                    total = (
                        sum(v_split.sizes())
                        if sum(v_split.sizes()) > 0
                        else max(int(v_split.height() or 0), 1)
                    )
                    from steempeg.ui.layout_defaults import (
                        scale_main_v_splitter_sizes,
                    )

                    ui = getattr(self, "ui", None)
                    avail_h = int((ui.height() if ui is not None else 0) or 0)
                    v_split.setSizes(
                        scale_main_v_splitter_sizes(
                            saved, total, window_height=avail_h or total
                        )
                    )
                    self._pre_portable_like_v_sizes = None
                elif not floating and hasattr(
                    self, "_apply_desktop_main_v_splitter_sizes"
                ):
                    self._apply_desktop_main_v_splitter_sizes()
                elif not floating:
                    from steempeg.ui.layout_defaults import (
                        restore_v_splitter_sizes,
                    )

                    v_split.setSizes(
                        restore_v_splitter_sizes(v_split.height())
                    )
            self._portable_like_dash_closed = False
            if hw is not None and hasattr(hw, "set_suppressed"):
                hw.set_suppressed(bool(getattr(self, "_portable_shell", False)))
            # Safety: classic Desktop must never keep neo parked after a layout pass.
            if hasattr(self, "_ensure_docked_neo_visible_for_context"):
                try:
                    self._ensure_docked_neo_visible_for_context()
                except Exception:
                    pass
            return

        # --- Like a Portable ---
        # Floating Render Settings owns neo — do NOT re-glue / setSizes here.
        # That was the 1–2s open lag (neo borrow + full dock sync × N). Dash
        # glue after open is a deferred one-liner in desktop_render_settings.
        if floating:
            if hw is not None and hasattr(hw, "set_suppressed"):
                hw.set_suppressed(True)
            return

        self._park_neo_away_from_dock()
        self._ensure_dash_in_bottom_wrap()

        dash = getattr(self, "render_dashboard", None)
        if dash is not None:
            dash.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            content_h = max(int(self._dash_content_height()), 1)
            dash.setMinimumHeight(content_h)
            dash.setMaximumHeight(content_h)
            self._pin_dash_queue_header_buttons()

        if bottom is not None:
            # No stretch void above the dash inside the bottom pane.
            lay = bottom.layout()
            if lay is not None:
                if getattr(self, "_pre_portable_like_bottom_spacing", None) is None:
                    self._pre_portable_like_bottom_spacing = int(lay.spacing())
                lay.setSpacing(0)
                # Drop leftover spacers that used to sit under neo.
                for i in range(lay.count() - 1, -1, -1):
                    item = lay.itemAt(i)
                    if item is None:
                        continue
                    if item.spacerItem() is not None:
                        lay.removeItem(item)
                    w = item.widget()
                    if w is not None and w is not dash and w is not neo:
                        # Keep unknown siblings, but don't let them stretch.
                        lay.setStretchFactor(w, 0)
                if dash is not None:
                    lay.setStretchFactor(dash, 0)
            bottom.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        sizes = v_split.sizes()
        if not getattr(self, "_pre_portable_like_v_sizes", None):
            if sizes and len(sizes) >= 2 and sizes[1] > self._dash_only_bottom_height() + 40:
                self._pre_portable_like_v_sizes = list(sizes)
        v_split.setStretchFactor(0, 1)
        v_split.setStretchFactor(1, 0)
        # Glued open on entry; middle handle (when enabled) allows drag shut.
        self._portable_like_dash_closed = False
        self._reapply_portable_like_middle_gap()

    def toggle_desktop_render_settings(self) -> None:
        from steempeg.ui.desktop_render_settings import toggle_desktop_render_settings

        toggle_desktop_render_settings(self)

    def _desktop_queue_settings_job(self):
        return getattr(self, "_desktop_queue_settings_target", None)

    def _close_desktop_queue_settings(self) -> None:
        if self._desktop_queue_settings_job() is not None:
            dlg = getattr(self, "_desktop_render_settings_dlg", None)
            if dlg is not None:
                dlg.close_and_return()

    def _begin_desktop_queue_settings(self, job) -> None:
        from steempeg.render.target_size import clip_duration_and_height

        self._prepare_pending_render_settings()
        destination = getattr(self, "custom_destination", None)
        self._desktop_queue_settings_backup = (
            self._current_preview_clip_path(),
            snapshot_settings_from_ui(self, read_hidden_slider=True),
            destination,
        )
        self._desktop_queue_settings_duration, _ = clip_duration_and_height(job)
        self._desktop_queue_settings_target = job
        self._desktop_queue_settings_baseline = None
        self.custom_destination = None
        self._load_desktop_render_form(job.clip_path, job.settings)
        self._desktop_queue_settings_baseline = snapshot_settings_from_ui(
            self, read_hidden_slider=True,
        )

    def _end_desktop_queue_settings(self) -> None:
        job = self._desktop_queue_settings_job()
        if job is None:
            return
        self._save_desktop_queue_settings()
        timer = getattr(self, "_filename_setup_timer", None)
        if timer is not None:
            timer.stop()
        path, settings, destination = self._desktop_queue_settings_backup
        if self._queue_job_for_preview_sync(path) is job:
            settings = job.settings
            destination = settings.save_dir or destination
        self._desktop_queue_settings_target = None
        self._desktop_queue_settings_baseline = None
        self._desktop_queue_settings_backup = None
        try:
            self._load_desktop_render_form(path, settings)
        finally:
            self.custom_destination = destination
        if self._pending_render_settings() is not None:
            QTimer.singleShot(0, self._prepare_pending_render_settings)

    def _load_desktop_render_form(self, path, settings) -> None:
        previous_bulk = getattr(self, "_bulk_settings_apply", False)
        self._bulk_settings_apply = True
        self._audio_probe_gen = getattr(self, "_audio_probe_gen", 0) + 1
        self._clip_size_label_gen = getattr(self, "_clip_size_label_gen", 0) + 1
        try:
            if path and self._is_rendered_export_path(path):
                self._populate_quality_options_for_file(path, settings_only=True)
            elif path:
                self._populate_quality_options_for_clip(path, settings_only=True)
            else:
                self.current_source_raw_paths = ""
                self.current_orig_height = 0
                self._current_clip_has_audio = True
                for name, text in (
                    ("source_label", "Source: -"),
                    ("orig_res_label", "Original resolution: -"),
                    ("label_duration", "Time: -"),
                    ("label_size", "Size: -"),
                    ("label_fps", "FPS: -"),
                    ("label_vbitrate", "Video Bitrate: -"),
                    ("label_abitrate", "Audio Bitrate: -"),
                ):
                    widget = getattr(self.ui, name, None)
                    if widget is not None:
                        widget.setText(text)
            apply_job_settings_to_ui(
                self, settings, refresh_summary=False, restore_exact_encoder=True,
            )
        finally:
            self._bulk_settings_apply = previous_bulk

    def _populate_quality_options_for_file(
        self, file_path: str, *, preserve_ui_selection: bool = False, settings_only: bool = False
    ) -> None:
        """Fill Render Settings from a finished flat media file."""
        from steempeg.render.output_formats import preferred_stream_copy_container
        from steempeg.ui.render_job_builder import probe_media_file_render_defaults

        defaults = probe_media_file_render_defaults(file_path)
        if not defaults:
            if hasattr(self.ui, "source_label"):
                if hasattr(self.ui.source_label, "set_sources"):
                    self.ui.source_label.set_sources([])
                self.ui.source_label.setText("Source: Unable to read media file")
            return

        current_quality = (
            self.ui.combo_quality.currentText()
            if preserve_ui_selection and hasattr(self.ui, "combo_quality")
            else ""
        )
        current_fps = (
            self.ui.combo_fps.currentText()
            if preserve_ui_selection and hasattr(self.ui, "combo_fps")
            else ""
        )
        current_bitrate = (
            self.ui.combo_bitrate.currentText()
            if preserve_ui_selection and hasattr(self.ui, "combo_bitrate")
            else ""
        )
        has_video = bool(defaults.get("has_video"))
        has_audio = bool(defaults.get("has_audio"))
        width = int(defaults.get("width") or 0)
        height = int(defaults.get("height") or 0)
        fps = int(defaults.get("fps") or (60 if has_video else 0))
        bitrate_mbps = float(defaults.get("bitrate_mbps") or 0.0)
        duration = float(defaults.get("duration") or 0.0)
        audio_kbps = int(defaults.get("audio_bitrate_kbps") or 192)
        video_codec_raw = str(defaults.get("video_codec_raw") or "")
        audio_codec_raw = str(defaults.get("audio_codec_raw") or "")
        file_size_bytes = int(defaults.get("file_size_bytes") or 0)

        total_seconds = max(0, int(duration))
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        duration_text = (
            f"{hours}:{minutes:02d}:{seconds:02d}"
            if hours else f"{minutes:02d}:{seconds:02d}"
        )
        if file_size_bytes >= 1024 * 1024 * 1024:
            size_text = f"{file_size_bytes / (1024 * 1024 * 1024):.2f} GB"
        elif file_size_bytes > 0:
            size_text = f"{file_size_bytes / (1024 * 1024):.1f} MB"
        else:
            size_text = "Unknown"

        abs_file = os.path.abspath(file_path)
        self.current_source_raw_paths = abs_file
        self.current_orig_height = (height or 1080) if has_video else 0
        self.current_orig_fps = fps
        self.current_orig_bitrate = bitrate_mbps
        self.current_orig_audio_bitrate = audio_kbps
        self._current_clip_has_audio = has_audio
        self._current_source_has_video = has_video
        self._current_source_video_codec = video_codec_raw
        self._current_source_audio_codec = audio_codec_raw
        if not settings_only:
            self.current_clip_duration_sec = duration
            self.current_clip_duration_str = duration_text

        if hasattr(self.ui, "source_label"):
            if hasattr(self.ui.source_label, "set_sources"):
                self.ui.source_label.set_sources([abs_file])
            else:
                self.ui.source_label.setText(f"Source: {abs_file}")
        if hasattr(self.ui, "orig_res_label"):
            if not has_video:
                self.ui.orig_res_label.setText("Original resolution: Audio only")
            elif width and height:
                self.ui.orig_res_label.setText(f"Original resolution: {width}x{height}")
            elif height:
                self.ui.orig_res_label.setText(f"Original resolution: {height}p")
            else:
                self.ui.orig_res_label.setText("Original resolution: Unknown")
        if hasattr(self.ui, "label_duration"):
            self.ui.label_duration.setText(f"Time: {duration_text}")
        if hasattr(self.ui, "label_size"):
            self.ui.label_size.setText(f"Size: {size_text}")
        if hasattr(self.ui, "label_fps"):
            self.ui.label_fps.setText(f"FPS: {fps}" if has_video else "FPS: —")
        if hasattr(self.ui, "label_vbitrate"):
            if has_video:
                self.ui.label_vbitrate.setText(_source_vbitrate_label(bitrate_mbps))
            else:
                self.ui.label_vbitrate.setText("Video Bitrate: None (audio only)")
        if hasattr(self.ui, "label_abitrate"):
            self.ui.label_abitrate.setText(
                f"Audio Bitrate: {audio_kbps} kbps" if has_audio else "Audio: None"
            )
        if hasattr(self.ui, "input_filename"):
            self.ui.input_filename.setText(
                f"{os.path.splitext(os.path.basename(file_path))[0]}_rendered"
            )

        self._rebuild_audio_bitrate_combo()
        if has_video:
            if hasattr(self.ui, "check_audio_only") and not preserve_ui_selection:
                self.ui.check_audio_only.blockSignals(True)
                self.ui.check_audio_only.setChecked(False)
                self.ui.check_audio_only.blockSignals(False)
            self._rebuild_quality_preset_combo(
                max_height=self.current_orig_height,
                preserve_text=current_quality,
            )
            if hasattr(self.ui, "combo_fps"):
                combo = self.ui.combo_fps
                combo.blockSignals(True)
                try:
                    combo.clear()
                    combo.addItem(f"{fps} FPS (Original)")
                    for target in (60, 30, 15):
                        if target == fps:
                            continue
                        combo.addItem(f"{target} FPS")
                        if target > fps:
                            set_combo_item_enabled(
                                combo, combo.count() - 1, False,
                                tooltip=f"Source is {fps} FPS — cannot upscale to {target} FPS.",
                            )
                    combo.insertSeparator(combo.count())
                    combo.addItem("⚙️ Custom FPS...")
                    if preserve_ui_selection and current_fps:
                        index = find_enabled_combo_text(combo, current_fps)
                        if index >= 0:
                            combo.setCurrentIndex(index)
                    else:
                        combo.setCurrentIndex(0)
                finally:
                    combo.blockSignals(False)
            self.update_bitrate_options()
            if preserve_ui_selection and current_bitrate and hasattr(self.ui, "combo_bitrate"):
                index = find_enabled_combo_text(self.ui.combo_bitrate, current_bitrate)
                if index >= 0:
                    self.ui.combo_bitrate.setCurrentIndex(index)
            self._sync_custom_combo_overlays()
            if hasattr(self.ui, "combo_quality"):
                self.on_quality_mode_changed(self.ui.combo_quality.currentText())
            if not preserve_ui_selection and hasattr(self.ui, "combo_codec"):
                codec_idx = self.ui.combo_codec.findText(str(defaults.get("codec_text") or ""))
                if codec_idx >= 0:
                    self.ui.combo_codec.blockSignals(True)
                    self.ui.combo_codec.setCurrentIndex(codec_idx)
                    self.ui.combo_codec.blockSignals(False)
            if not preserve_ui_selection and hasattr(self.ui, "combo_container"):
                quality_now = (
                    self.ui.combo_quality.currentText()
                    if hasattr(self.ui, "combo_quality")
                    else ""
                )
                is_copy_now = (
                    is_direct_copy_text(quality_now) and "Target File" not in quality_now
                )
                if is_copy_now:
                    best_container = preferred_stream_copy_container(
                        os.path.splitext(file_path)[1].lower(),
                        video_codec_raw,
                        audio_codec_raw,
                        mute_audio=(
                            hasattr(self.ui, "check_mute_audio")
                            and self.ui.check_mute_audio.isChecked()
                        ),
                    )
                    c_idx = self.ui.combo_container.findText(best_container)
                    if c_idx >= 0:
                        self.ui.combo_container.blockSignals(True)
                        self.ui.combo_container.setCurrentIndex(c_idx)
                        self.ui.combo_container.blockSignals(False)
        else:
            if hasattr(self.ui, "check_audio_only"):
                self.ui.check_audio_only.blockSignals(True)
                self.ui.check_audio_only.setChecked(True)
                self.ui.check_audio_only.blockSignals(False)
            if hasattr(self.ui, "check_mute_audio"):
                self.ui.check_mute_audio.blockSignals(True)
                self.ui.check_mute_audio.setChecked(False)
                self.ui.check_mute_audio.blockSignals(False)
            if not preserve_ui_selection and hasattr(self.ui, "combo_audio_format"):
                audio_map = {
                    "mp3": "MP3",
                    "opus": "Opus",
                    "flac": "FLAC",
                    "aac": "AAC",
                }
                preferred_fmt = (
                    "WAV"
                    if audio_codec_raw.startswith("pcm_")
                    else audio_map.get(audio_codec_raw, "Copy")
                )
                af_idx = self.ui.combo_audio_format.findText(preferred_fmt)
                if af_idx < 0:
                    af_idx = self.ui.combo_audio_format.findText("Copy")
                if af_idx >= 0:
                    self.ui.combo_audio_format.blockSignals(True)
                    self.ui.combo_audio_format.setCurrentIndex(af_idx)
                    self.ui.combo_audio_format.blockSignals(False)

        if not settings_only and hasattr(self.ui, "btn_start"):
            self.ui.btn_start.setEnabled(True)
        self._sync_original_audio_controls()
        self.refresh_output_format_availability()
        if not settings_only and not getattr(self, "_bulk_settings_apply", False):
            self.update_final_setup()
        if not settings_only and hasattr(self, "refresh_player_header_info"):
            self.refresh_player_header_info(has_clip=True)

    def _save_desktop_queue_settings(self) -> bool:
        from dataclasses import fields, replace

        job = self._desktop_queue_settings_job()
        baseline = self._desktop_queue_settings_baseline
        if (
            baseline is None
            or self.render_queue.get(job.id) is not job
            or job.status not in (JobStatus.QUEUED, JobStatus.ERROR)
        ):
            return False
        live = snapshot_settings_from_ui(self, read_hidden_slider=True)
        edits = {
            field.name: getattr(live, field.name)
            for field in fields(live)
            if getattr(live, field.name) != getattr(baseline, field.name)
            and field.name not in (
                "is_trim_mode",
                "trim_start_ms",
                "trim_end_ms",
                "trim_ranges",
                "trim_sequence",
            )
        }
        if not edits:
            return False
        job.settings = replace(job.settings, **edits)
        job.refresh_output_path()
        self._desktop_queue_settings_baseline = live
        self._persist_render_queue()
        return True

    def _apply_desktop_dash_render_icons(self) -> None:
        """White glyphs on desktop Start / Pause / Cancel (portable keeps emoji labels)."""
        if getattr(self, "_portable_shell", False):
            return
        from PySide6.QtCore import QSize

        from steempeg.ui.icon_assets import (
            cancel_render_icon,
            logs_info_icon,
        )

        icon_sz = 18
        size = QSize(icon_sz, icon_sz)
        if hasattr(self.ui, "btn_start"):
            self._sync_start_render_icon(force=True)
        if hasattr(self.ui, "btn_pause"):
            self.ui.btn_pause.setIconSize(size)
            self._set_desktop_pause_label(self.ui.btn_pause.text())
        if hasattr(self.ui, "btn_cancel"):
            self.ui.btn_cancel.setIcon(cancel_render_icon(icon_sz))
            self.ui.btn_cancel.setIconSize(size)
            text = (self.ui.btn_cancel.text() or "Cancel").strip()
            self.ui.btn_cancel.setText(f" {text}")
        if hasattr(self.ui, "btn_logs"):
            self.ui.btn_logs.setIcon(logs_info_icon(icon_sz))
            self.ui.btn_logs.setIconSize(size)
            text = (self.ui.btn_logs.text() or "Logs").strip()
            self.ui.btn_logs.setText(f" {text}")

    def _set_desktop_pause_label(self, text: str) -> None:
        if not hasattr(self.ui, "btn_pause"):
            return
        label = (text or "Pause").strip()
        if getattr(self, "_portable_shell", False):
            self.ui.btn_pause.setText(label)
        else:
            from steempeg.ui.icon_assets import pause_render_icon, resume_render_icon

            icon = resume_render_icon if label == "Resume" else pause_render_icon
            self.ui.btn_pause.setIcon(icon(18))
            self.ui.btn_pause.setText(f" {label}")

    def _queue_pending_count(self) -> int:
        if not hasattr(self, "render_queue"):
            return 0
        return int(self.render_queue.pending_count())

    def _sync_start_render_enabled(self, *, combo_valid: bool | None = None) -> None:
        """Enable Start for a selected clip, or for pending jobs while queue mode is on."""
        if not hasattr(self.ui, "btn_start"):
            return
        if (getattr(self, "_is_rendering", False)
                or getattr(self, "_pending_quality_populate", None)
                or getattr(self, "_deferred_quality_populate", None)):
            self.ui.btn_start.setEnabled(False)
        else:
            if self._queue_drives_start_cta():
                enabled = True
            elif combo_valid is not None:
                enabled = bool(combo_valid) and bool(self._resolve_export_clip_path())
            else:
                enabled = bool(self._resolve_export_clip_path())
            self.ui.btn_start.setEnabled(enabled)
        self._update_start_button_label()
        self._repaint_render_status_frame()
        if getattr(self, "_portable_shell", False):
            from steempeg.ui.portable import sync_portable_render_button

            sync_portable_render_button(self)
            # Queue rail Add ＋ enable tracks the live clip, not only queue fingerprint.
            sidebar = getattr(self, "_portable_queue_sidebar", None)
            if sidebar is not None and hasattr(sidebar, "_sync_add_enabled"):
                try:
                    sidebar._sync_add_enabled()
                except RuntimeError:
                    pass
        elif hasattr(self, "_sync_portable_render_strip"):
            self._sync_portable_render_strip()

    def _capture_trim_state(self) -> dict:
        if not hasattr(self, "custom_timeline"):
            return {
                "is_trim_mode": False,
                "trim_start_ms": 0,
                "trim_end_ms": 0,
                "trim_ranges": [],
                "trim_sequence": [],
                "active_segment_id": None,
            }
        return self.custom_timeline.trim_controller.to_dict()

    def _capture_clip_session_state(self) -> dict:
        state = dict(_DEFAULT_CLIP_SESSION)
        state.update(self._capture_trim_state())
        if hasattr(self, "custom_timeline"):
            tl = self.custom_timeline
            state["zoom_level"] = float(getattr(tl, "zoom_level", 1.0))
            bar = tl.horizontalScrollBar()
            state["scroll_x"] = int(bar.value()) if bar is not None else 0
        backup = getattr(self, "_desktop_queue_settings_backup", None)
        if backup is not None:
            settings = backup[1]
            state.update(
                container=settings.container_format, codec_text=settings.codec_text,
                audio_format=settings.audio_format, output_preset=settings.output_preset,
                audio_only=settings.audio_only, mute_audio=settings.mute_audio,
                smart_renderer=settings.smart_renderer,
            )
            return state
        ui = self.ui
        quality = getattr(ui, "combo_quality", None)
        if quality is not None and is_original_reencode_text(quality.currentText()):
            state["source_quality"] = quality.currentText()
        if hasattr(ui, "combo_container"):
            state["container"] = ui.combo_container.currentText()
        if hasattr(ui, "combo_codec"):
            state["codec_text"] = ui.combo_codec.currentText()
        if hasattr(ui, "combo_audio_format"):
            state["audio_format"] = ui.combo_audio_format.currentText()
        if hasattr(ui, "combo_output_preset"):
            state["output_preset"] = ui.combo_output_preset.currentText()
        if hasattr(ui, "check_audio_only"):
            state["audio_only"] = bool(ui.check_audio_only.isChecked())
        if hasattr(ui, "check_mute_audio"):
            state["mute_audio"] = bool(ui.check_mute_audio.isChecked())
        if hasattr(ui, "check_smart_renderer"):
            state["smart_renderer"] = ui.check_smart_renderer.isChecked()
        return state

    def _session_state_for_clip(self, clip_path: str) -> dict:
        clip_path = os.path.normpath(clip_path)
        memory = getattr(self, "_clip_session_memory", None) or {}
        if clip_path in memory:
            return dict(memory[clip_path])
        if self._queue_is_active():
            job = self._resolve_queue_job_for_library_clip(clip_path)
            if job:
                return self._session_state_from_job_settings(job)
        return dict(_DEFAULT_CLIP_SESSION)

    def _session_state_from_job_settings(self, job) -> dict:
        """Build UI session from a *specific* queue job (duplicates share clip_path)."""
        s = job.settings
        state = dict(_DEFAULT_CLIP_SESSION)
        state.update(
            {
                "is_trim_mode": bool(s.is_trim_mode),
                "trim_start_ms": int(s.trim_start_ms or 0),
                "trim_end_ms": int(s.trim_end_ms or 0),
                "trim_ranges": [dict(r) for r in (getattr(s, "trim_ranges", None) or [])],
                "trim_sequence": list(getattr(s, "trim_sequence", None) or []),
                "active_segment_id": None,
                "container": s.container_format or state["container"],
                "codec_text": s.codec_text or state["codec_text"],
                "audio_format": s.audio_format or state["audio_format"],
                "output_preset": s.output_preset or state["output_preset"],
                "audio_only": bool(s.audio_only),
                "mute_audio": bool(s.mute_audio),
                "smart_renderer": s.smart_renderer,
            }
        )
        saved = (getattr(self, "_queue_job_session_memory", None) or {}).get(job.id)
        if saved:
            state["zoom_level"] = float(
                saved.get("zoom_level", state.get("zoom_level", 1.0))
            )
            state["scroll_x"] = int(saved.get("scroll_x", state.get("scroll_x", 0)))
        return state

    def _enable_all_output_combo_items(self) -> None:
        ui = self.ui
        for name in ("combo_container", "combo_codec", "combo_audio_format"):
            combo = getattr(ui, name, None)
            if combo is None:
                continue
            model = combo.model()
            if model is None:
                continue
            for i in range(combo.count()):
                item = model.item(i)
                if item is not None:
                    item.setEnabled(True)

    def _apply_export_session_state(self, state: dict, *, silent: bool = True) -> None:
        """Restore per-clip export container/codec/audio toggles."""
        ui = self.ui
        defaults = _DEFAULT_CLIP_SESSION
        self._enable_all_output_combo_items()
        blockers = []
        for name in (
            "combo_container",
            "combo_codec",
            "combo_audio_format",
            "combo_output_preset",
            "check_audio_only",
            "check_mute_audio",
            "check_smart_renderer",
        ):
            w = getattr(ui, name, None)
            if w is not None and hasattr(w, "blockSignals"):
                w.blockSignals(True)
                blockers.append(w)

        container = state.get("container", defaults["container"])
        codec = state.get("codec_text", defaults["codec_text"])
        audio_fmt = state.get("audio_format", defaults["audio_format"])
        preset = state.get("output_preset", defaults["output_preset"])

        if hasattr(ui, "combo_container"):
            idx = find_enabled_combo_text(ui.combo_container, container)
            if idx < 0:
                idx = find_enabled_combo_text(ui.combo_container, defaults["container"])
            if idx >= 0:
                ui.combo_container.setCurrentIndex(idx)
        if hasattr(ui, "combo_codec"):
            idx = find_enabled_combo_text(ui.combo_codec, codec)
            if idx < 0:
                idx = find_enabled_combo_text(ui.combo_codec, defaults["codec_text"])
            if idx >= 0:
                ui.combo_codec.setCurrentIndex(idx)
        if hasattr(ui, "combo_audio_format"):
            idx = find_enabled_combo_text(ui.combo_audio_format, audio_fmt)
            if idx < 0:
                idx = find_enabled_combo_text(ui.combo_audio_format, defaults["audio_format"])
            if idx >= 0:
                ui.combo_audio_format.setCurrentIndex(idx)
        if hasattr(ui, "combo_output_preset"):
            idx = ui.combo_output_preset.findText(preset)
            if idx < 0:
                idx = ui.combo_output_preset.findText(defaults["output_preset"])
            if idx >= 0:
                ui.combo_output_preset.setCurrentIndex(idx)
        if hasattr(ui, "check_audio_only"):
            ui.check_audio_only.setChecked(bool(state.get("audio_only", False)))
        if hasattr(ui, "check_mute_audio"):
            ui.check_mute_audio.setChecked(bool(state.get("mute_audio", False)))
        if hasattr(ui, "check_smart_renderer"):
            ui.check_smart_renderer.setChecked(bool(state.get("smart_renderer", True)))

        for w in blockers:
            w.blockSignals(False)

        if hasattr(ui, "tab_video"):
            ui.tab_video.setEnabled(not (hasattr(ui, "check_audio_only") and ui.check_audio_only.isChecked()))
        if hasattr(ui, "tab_audio"):
            ui.tab_audio.setEnabled(not (hasattr(ui, "check_mute_audio") and ui.check_mute_audio.isChecked()))

        self.refresh_output_format_availability()
        self._sync_original_audio_controls()
        if not silent and hasattr(self, "update_final_setup"):
            self.update_final_setup()

    def _reset_export_to_custom_defaults(self) -> None:
        """When the user picks Custom preset, start from standard MP4/H.265/AAC."""
        self._apply_export_session_state(dict(_DEFAULT_CLIP_SESSION), silent=True)

    def _apply_clip_session_state(self, state: dict | None, *, silent: bool = True) -> None:
        state = state or dict(_DEFAULT_CLIP_SESSION)
        if hasattr(self, "apply_trim_state"):
            self.apply_trim_state(
                bool(state.get("is_trim_mode", False)),
                int(state.get("trim_start_ms", 0)),
                int(state.get("trim_end_ms", 0)),
                trim_ranges=state.get("trim_ranges"),
                trim_sequence=state.get("trim_sequence"),
                active_segment_id=state.get("active_segment_id"),
                silent=silent,
            )
        if hasattr(self, "custom_timeline"):
            self.custom_timeline.set_zoom_state(
                float(state.get("zoom_level", 1.0)),
                int(state.get("scroll_x", 0)),
            )
        if self._desktop_queue_settings_job() is None:
            self._apply_export_session_state(state, silent=silent)

    def _flush_clip_session_state(self) -> None:
        if getattr(self, "_loading_queue_job", False) or getattr(self, "_restoring_workspace", False):
            return
        clip_path = getattr(self, "_preview_clip_path", None)
        if not clip_path:
            return
        state = self._capture_clip_session_state()
        norm = os.path.normpath(clip_path)
        job = self._queue_job_for_preview_sync(clip_path)
        if job and job.status in (JobStatus.QUEUED, JobStatus.ERROR):
            job.settings.is_trim_mode = bool(state["is_trim_mode"])
            job.settings.trim_start_ms = int(state["trim_start_ms"])
            job.settings.trim_end_ms = int(state["trim_end_ms"])
            job.settings.trim_ranges = [dict(r) for r in (state.get("trim_ranges") or [])]
            job.settings.trim_sequence = list(state.get("trim_sequence") or [])
            if not hasattr(self, "_queue_job_session_memory"):
                self._queue_job_session_memory = {}
            self._queue_job_session_memory[job.id] = state
            # Do NOT write shared path memory while a queue job owns the preview —
            # duplicate cards of the same clip would inherit each other's Trim.
            return
        if not hasattr(self, "_clip_session_memory"):
            self._clip_session_memory = {}
        if hasattr(self, "_workspace_session"):
            from steempeg.render.queue import settings_to_dict
            from steempeg.ui.render_job_builder import snapshot_settings_from_ui

            old = self._clip_session_memory.get(norm, {})
            if self._pending_render_settings() is None and not self._desktop_queue_settings_job():
                state["render_settings"] = settings_to_dict(
                    snapshot_settings_from_ui(self, read_hidden_slider=True)
                )
            elif "render_settings" in old:
                state["render_settings"] = old["render_settings"]
        self._clip_session_memory[norm] = state

    def _flush_current_trim_state(self) -> None:
        self._flush_clip_session_state()

    def _trim_state_for_clip(self, clip_path: str) -> dict:
        state = self._session_state_for_clip(clip_path)
        return {
            "is_trim_mode": bool(state["is_trim_mode"]),
            "trim_start_ms": int(state["trim_start_ms"]),
            "trim_end_ms": int(state["trim_end_ms"]),
            "trim_ranges": [dict(r) for r in (state.get("trim_ranges") or [])],
            "trim_sequence": list(state.get("trim_sequence") or []),
            "active_segment_id": state.get("active_segment_id"),
        }

    def _persist_trim_for_current_clip(self) -> None:
        if getattr(self, "_loading_queue_job", False) or getattr(self, "_restoring_workspace", False):
            return
        clip_path = self._current_preview_clip_path()
        if not clip_path:
            return
        state = self._capture_clip_session_state()
        norm = os.path.normpath(clip_path)
        job = self._queue_job_for_preview_sync(clip_path)
        if job and job.status in (JobStatus.QUEUED, JobStatus.ERROR):
            job.settings.is_trim_mode = bool(state["is_trim_mode"])
            job.settings.trim_start_ms = int(state["trim_start_ms"])
            job.settings.trim_end_ms = int(state["trim_end_ms"])
            job.settings.trim_ranges = [dict(r) for r in (state.get("trim_ranges") or [])]
            job.settings.trim_sequence = list(state.get("trim_sequence") or [])
            if not hasattr(self, "_queue_job_session_memory"):
                self._queue_job_session_memory = {}
            self._queue_job_session_memory[job.id] = state
            if hasattr(self, "render_queue_panel"):
                self.render_queue_panel.patch_job_trim(job)
            return
        if not hasattr(self, "_clip_session_memory"):
            self._clip_session_memory = {}
        old_settings = self._clip_session_memory.get(norm, {}).get("render_settings")
        if old_settings is not None:
            state["render_settings"] = old_settings
        self._clip_session_memory[norm] = state

    def _sync_active_queue_job_from_ui(self) -> bool:
        """Push live export/trim UI into the queued job for the clip being previewed."""
        if self._desktop_queue_settings_job() is not None:
            return self._save_desktop_queue_settings()
        if getattr(self, "_loading_queue_job", False):
            return False
        preview = self._current_preview_clip_path()
        if not preview:
            return False
        job = self._queue_job_for_preview_sync(preview)
        if not job or job.status not in (JobStatus.QUEUED, JobStatus.ERROR):
            return False
        job.settings = snapshot_settings_from_ui(self)
        job.refresh_output_path()
        return True

    def _sync_ui_to_selected_job(self) -> None:
        self._sync_active_queue_job_from_ui()
