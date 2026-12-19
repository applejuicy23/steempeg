"""Save the working session independently of how the library is scanned."""

import json
import logging
import math
import os
import re
from datetime import datetime

from PySide6.QtCore import QObject, QPoint, Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QMenu, QStyle, QToolButton

from steempeg.infra.cache import write_text_atomic
from steempeg.render.queue import JobStatus, job_from_dict, job_to_dict
from steempeg.ui.settings_prefs import SCAN_CACHE, load_startup_library_scan


RESTORE_WORKSPACE = "restore_workspace_session"
_PANELS = ("clips", "rendered", "screenshots")


def restore_workspace_enabled(settings):
    return load_startup_library_scan(settings) == SCAN_CACHE or bool(
        settings.get(RESTORE_WORKSPACE, True)
    )


class WorkspaceSession(QObject):
    def __init__(self, app, settings):
        super().__init__(app)
        self.app = app
        self.directory = app.cache_dir
        self.enabled = restore_workspace_enabled(settings)
        self.pending = self._read("auto") if self.enabled else None
        last_snapshot = self.pending or self._read("manual")
        self.saved = str(last_snapshot.get("saved_at") or "") if last_snapshot else ""
        self.saved_manually = not self.pending and last_snapshot is not None
        self.last_state = None
        self.last_queue = app.render_queue.to_json_list()
        self.closed = False
        self.timer = QTimer(self, interval=8000)
        self.timer.timeout.connect(self.save)
        self.restore_timer = QTimer(self, interval=250)
        self.restore_timer.timeout.connect(self._restore_when_ready)
        self._boot_preview = self._preview_path()
        self._restore_attempts = 0
        self._bind_title_bar()
        if self.pending:
            self._install_drafts(self.pending)
            self._recover_render(self.pending.get("active_render"))
            self.restore_timer.start()
        if self.enabled:
            self.timer.start()

    def _file(self, kind):
        return os.path.join(self.directory, f"workspace-{kind}.json")

    def _read(self, kind):
        try:
            with open(self._file(kind), encoding="utf-8") as stream:
                data = json.load(stream)
            if isinstance(data, dict) and data.get("version") == 1:
                return data
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            logging.warning("Could not read the %s workspace session", kind, exc_info=True)
        return None

    def _bind_title_bar(self):
        title = getattr(self.app.ui, "title_bar", None)
        layout = getattr(title, "workspace_actions", None)
        self.status = None
        if layout is None:
            return
        button = QToolButton(title)
        button.setAutoRaise(True)
        button.setIcon(title.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton))
        button.setAccessibleName("Save session")
        button.setToolTip("Save session")
        button.clicked.connect(lambda: self.save(manual=True))
        self.save_button = button
        layout.addWidget(button)
        self.status = QToolButton(title)
        self.status.setAutoRaise(True)
        self.status.setText("●")
        self.status.setAccessibleName("Session status and recovery")
        menu = QMenu(self.status)
        restore = menu.addAction("Restore manual save")
        restore.triggered.connect(self.restore_manual)
        menu.aboutToShow.connect(
            lambda: restore.setEnabled(
                not getattr(self.app, "_is_rendering", False) and self._read("manual") is not None
            )
        )
        self.status.setMenu(menu)
        self.status.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        layout.addWidget(self.status)
        self._set_status()

    def _set_status(self, error=False):
        if self.status is None:
            return
        self.save_button.setEnabled(not self.pending)
        if error:
            message, color = "Couldn’t save session", "#ff6967"
        elif self.pending:
            message, color = "Restoring session…", "#e8af42"
        elif self.saved:
            action = "Saved manually" if self.saved_manually else "Autosaved"
            message, color = f"{action} at {self.saved[11:16]}", "#56c989"
        else:
            message, color = "Session hasn’t been saved yet", "#a29ba9"
        if not self.enabled:
            message += " · Autosave off"
        self.status.setStyleSheet(f"QToolButton {{ color: {color}; }}")
        self.status.setToolTip(message)

    def refresh_settings(self):
        self.enabled = restore_workspace_enabled(self.app.load_user_settings())
        if self.enabled:
            self.timer.start()
        else:
            self.timer.stop()
        self._set_status()

    def _preview_path(self):
        return getattr(self.app, "_rendered_media_path", None) or getattr(
            self.app, "_preview_clip_path", None
        ) or ""

    def _view(self, panel):
        app = self.app
        view_mode = getattr(app, f"_{panel}_view_mode", "grid")
        if view_mode == "list":
            return getattr(app, f"table_{panel}", getattr(app.ui, f"table_{panel}", None))
        return getattr(app, f"grid_{panel}", None)

    def _scroll_state(self, panel):
        view = self._view(panel)
        if view is None:
            return None
        index = view.indexAt(QPoint(8, 8))
        if not index.isValid():
            index = view.indexAt(QPoint(24, 24))
        if not index.isValid() and hasattr(view, "rowAt"):
            row = view.rowAt(1)
            if row >= 0:
                index = view.model().index(row, 0)
        state = {"value": view.verticalScrollBar().value()}
        if index.isValid():
            key = self._item_key(index)
            if key:
                state["anchor"] = key
                state["offset"] = max(0, -view.visualRect(index).top())
        return state

    @staticmethod
    def _item_key(index):
        value = index.data(Qt.ItemDataRole.UserRole)
        if isinstance(value, int):
            value = index.data(Qt.ItemDataRole.UserRole + 1)
        return os.path.normcase(os.path.normpath(value)) if isinstance(value, str) and value else ""

    def _restore_scroll(self, panel, state):
        view = self._view(panel)
        if view is None or not isinstance(state, dict):
            return
        bar = view.verticalScrollBar()
        anchor = state.get("anchor")
        if anchor:
            for row in range(view.model().rowCount()):
                index = view.model().index(row, 0)
                if self._item_key(index) == anchor and not view.isRowHidden(row):
                    view.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtTop)
                    offset = state.get("offset")
                    if isinstance(offset, int) and view.verticalScrollMode() == (
                        QAbstractItemView.ScrollMode.ScrollPerPixel
                    ):
                        bar.setValue(bar.value() + offset)
                    return
        value = state.get("value")
        if isinstance(value, int):
            bar.setValue(value)

    def _capture(self):
        app = self.app
        if not getattr(app, "_rendered_media_path", None) and not self._opening_media():
            app._flush_clip_session_state()
        return {
            "version": 1,
            "drafts": app._clip_session_memory,
            "queue_views": getattr(app, "_queue_job_session_memory", {}),
            "queue_selection": getattr(app, "_selected_queue_job_id", None),
            "preview": self._preview_path(),
            "rendered_preview": bool(getattr(app, "_rendered_media_path", None)),
            "position": self._position(),
            "panel": getattr(app, "_library_panel_mode", ""),
            "scroll": {panel: self._scroll_state(panel) for panel in _PANELS},
        }

    def _position(self):
        pending_seek = getattr(self.app, "_pending_open_seek", None)
        if pending_seek and pending_seek[0] == self.app._norm_clip_path_key(self._preview_path()):
            return pending_seek[1]
        return round(self.app._capture_preview_seek_sec(), 2) if self._preview_path() else 0

    def _opening_media(self):
        return getattr(self.app, "_is_switching", False) or getattr(
            self.app, "_awaiting_first_frame", False
        )

    def save(self, *, manual=False, closing=False, render_changed=False):
        if self.closed or (not manual and not self.enabled) or self.pending:
            return
        if not (closing or manual or render_changed) and self._opening_media():
            return
        try:
            state = self._capture()
            queue = self.app.render_queue.to_json_list()
            if queue != self.last_queue:
                if not self.app._persist_render_queue():
                    raise OSError("Could not save the render queue")
                self.last_queue = queue
            active = getattr(self.app, "_active_render_job", None)
            if active is not None and getattr(self.app, "_is_rendering", False):
                status = getattr(self.app, "_last_render_progress_text", "") or ""
                match = re.search(r"\d+(?:\.\d+)?%", status)
                state["active_render"] = {
                    "job": job_to_dict(active),
                    "progress": match.group() if match else "",
                }
            content = json.dumps(state, ensure_ascii=False)
            if not manual and content == self.last_state:
                return
            state["saved_at"] = datetime.now().isoformat(timespec="seconds")
            payload = json.dumps(state, ensure_ascii=False)
            if manual:
                write_text_atomic(self._file("manual"), payload)
            if self.enabled:
                write_text_atomic(self._file("auto"), payload)
                self.last_state = content
            self.saved = state["saved_at"]
            self.saved_manually = manual
            self._set_status()
        except (OSError, ValueError, TypeError):
            logging.warning("Could not save the workspace session", exc_info=True)
            self._set_status(error=True)

    def close(self):
        self.save(closing=True)
        self.closed = True
        self.timer.stop()
        self.restore_timer.stop()

    def render_changed(self):
        self.save(render_changed=True)

    def _recover_render(self, active):
        if not isinstance(active, dict) or not isinstance(active.get("job"), dict):
            return
        app = self.app
        try:
            job = job_from_dict(active["job"])
        except (TypeError, ValueError):
            return
        if job is None:
            return
        existing = app.render_queue.get(job.id)
        if existing and existing.status != JobStatus.QUEUED:
            return
        progress = active.get("progress")
        job = existing or app.render_queue.add(job)
        job.error_message = f"Interrupted at {progress}. Retry from the start." if progress else (
            "Interrupted by the previous session ending. Retry from the start."
        )
        app._persist_render_queue()
        self.last_queue = app.render_queue.to_json_list()
        app.refresh_render_queue_panel(sync_splitter=True)
        app._ensure_startup_queue_open()

    def _restore_when_ready(self):
        # The scan fills rows asynchronously in Quick, Full and Progressive.
        self._restore_attempts += 1
        app = self.app
        if self._restore_attempts < 480 and (
            getattr(app, "_startup_library_scan_active", False)
            or getattr(app, "_rendered_scan_active", False)
            or getattr(app, "_startup_settle_active", False)
        ):
            return
        snapshot, self.pending = self.pending, None
        self.restore_timer.stop()
        if self.enabled and snapshot:
            self._restore(snapshot, startup=True)
        self._set_status()

    def restore_manual(self):
        if getattr(self.app, "_is_rendering", False) or self.pending:
            return
        snapshot = self._read("manual")
        if snapshot is None:
            return
        from steempeg.ui.message_dialog import steempeg_question

        if steempeg_question(
            self.app.ui, "Restore session", "Restore the manually saved clip drafts and view?"
        ):
            self._restore(snapshot, startup=False)

    def _install_drafts(self, snapshot):
        for key, attr in (
            ("drafts", "_clip_session_memory"),
            ("queue_views", "_queue_job_session_memory"),
        ):
            value = snapshot.get(key)
            if isinstance(value, dict):
                setattr(self.app, attr, {k: v for k, v in value.items() if isinstance(v, dict)})

    def _restore(self, snapshot, *, startup):
        app = self.app
        if startup and self._preview_path() != self._boot_preview:
            return
        if not startup:
            self._install_drafts(snapshot)
        app._restoring_workspace = True
        try:
            self._restore_view(snapshot, startup=startup)
        finally:
            app._restoring_workspace = False
        self.last_state = None

    def _restore_view(self, snapshot, *, startup):
        app = self.app
        path = snapshot.get("preview")
        if not path and not startup and self._preview_path():
            app.close_current_clip()
        if path and isinstance(path, str):
            position = snapshot.get("position", 0)
            if not isinstance(position, (float, int)) or not math.isfinite(position):
                position = 0
            job = app.render_queue.get(snapshot.get("queue_selection"))
            if job and job.clip_path == path and app._is_valid_clip_path(path):
                app._stash_pending_open_seek(path, position)
                app.activate_queue_job(job.id)
            elif snapshot.get("rendered_preview") and os.path.isfile(path):
                app.open_library_panel("rendered")
                if app._rendered_export_is_current(path):
                    app._safe_mpv_seek(position)
                elif app._select_rendered_path(path, play=False):
                    app._stash_pending_open_seek(path, position)
                    app.update_rendered_selection()
            elif app._library_has_clip_row(path) and app._is_valid_clip_path(path):
                if startup or not app._is_clip_actively_previewing(path):
                    app.open_source_clip(path, seek_sec=position)
                else:
                    draft = app._session_state_for_clip(path)
                    app._apply_clip_session_state(draft)
                    app._schedule_quality_populate_after_open(path, draft, preserve_ui_selection=True)
                    app._safe_mpv_seek(position)
        panel = snapshot.get("panel")
        if panel in _PANELS:
            app.open_library_panel(panel)
        scroll = snapshot.get("scroll")
        if isinstance(scroll, dict):
            for name in _PANELS:
                self._restore_scroll(name, scroll.get(name))
