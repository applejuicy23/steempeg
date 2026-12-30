"""Clips folder roots, auto-discovery, new-clip watcher, popups, and Library Folders panel."""
from __future__ import annotations

import logging
import os
from PySide6.QtCore import Qt, QPoint, QSize, QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QWidget,
    QWidgetAction,
)
from steempeg.ui import design_tokens as tok
from steempeg.core import games
from steempeg.ui.library.refresh_workers import SteamRecordingRootsWorker
from steempeg.library.clips_library_cache import clear_clips_library_cache
from steempeg.core.steam_paths import (
    default_clips_dialog_path,
    discover_steam_clips_folders,
    discover_steam_recording_roots,
    steam_id_from_clips_folder,
)
from steempeg.infra.paths import get_resource_path
from steempeg.ui.message_dialog import steempeg_information, steempeg_question
from steempeg.ui import ui_theme as ut
from steempeg.ui.library.clips_constants import _library_root_is_covered, _merge_discovered_roots


class LibraryFoldersWatchMixin:
    """Mixin slice extracted from ``steempeg.ui.library.controller.LibraryMixin``."""

    def _load_clips_folders_from_settings(self):
        settings = self.load_user_settings()
        folders = settings.get("clips_folders")
        if folders is None:
            legacy = settings.get("last_clips_folder", "")
            folders = [legacy] if legacy else []
            # Do not persist an empty migrated list — that made _is_first_library_setup()
            # think the library was already configured and skipped Steam auto-discovery.
            if folders:
                self.save_user_settings("clips_folders", folders)
        self.clips_folders = [os.path.normpath(f) for f in folders if f]
        self.clips_folder = self.clips_folders[0] if self.clips_folders else ""
        self._update_folder_picker_label()

    def _save_clips_folders(self):
        """Persists library roots and re-points the new-clip watcher at them."""
        self.save_user_settings("clips_folders", self.clips_folders)
        if self.clips_folders:
            self.save_user_settings("last_clips_folder", self.clips_folders[0])
        if getattr(self, "_new_clip_watcher", None) is not None:
            self._new_clip_watcher.start(list(self.clips_folders))

    def _update_folder_picker_label(self):
        # Tab-aware footer owns the label when Rendered / Screenshots is active.
        if getattr(self, "_library_panel_mode", "clips") != "clips":
            if hasattr(self, "_sync_library_footer_for_mode"):
                self._sync_library_footer_for_mode()
            return
        picker = getattr(self, "folder_picker", None)
        if picker is None:
            return
        from steempeg.ui.ui_density import COMFORT, folder_button_label

        folders = getattr(self, "clips_folders", [])
        # Keep the + panel even with an empty library so Discover Steam folders
        # / Add folder stay reachable after Clear list.
        picker.set_add_visible(True)
        dense = getattr(self, "_ui_density", None) or COMFORT
        tip = ("Library folders:\n" + "\n".join(folders)) if len(folders) > 1 else ""
        picker.set_folder_label(folder_button_label(len(folders), dense), tip)

    def _default_clips_dialog_path(self):
        return default_clips_dialog_path(getattr(self, "clips_folders", None))

    def _is_first_library_setup(self):
        """True when the user has never configured library folders (fresh install)."""
        settings = self.load_user_settings()
        if settings.get("user_cleared_library"):
            return False
        if settings.get("last_clips_folder"):
            return False
        folders = settings.get("clips_folders")
        if folders:
            return False
        return True

    def _should_auto_discover_steam_folders(self):
        """Auto-scan Steam clip paths when the library is empty and the user did not clear it."""
        if self.clips_folders:
            return False
        return self._is_first_library_setup()

    def auto_discover_steam_folders(self, save=True):
        """Scan Steam userdata and other drives for Game Recording folders. Returns newly found paths."""
        discovered = _merge_discovered_roots(
            discover_steam_clips_folders(), discover_steam_recording_roots()
        )
        if not discovered:
            return []

        existing_roots = list(getattr(self, "clips_folders", []) or [])
        existing = {os.path.normpath(p) for p in existing_roots}
        new_paths = [
            p for p in discovered if not _library_root_is_covered(p, existing_roots)
        ]
        if not new_paths and existing:
            return []

        if not self.clips_folders:
            self.clips_folders = list(discovered)
            self.clips_folder = self.clips_folders[0]
        else:
            self.clips_folders.extend(new_paths)

        self.clips_folder = self.clips_folders[0] if self.clips_folders else ""
        if save:
            self._save_clips_folders()
        self._update_folder_picker_label()
        return new_paths if existing else discovered

    def start_steam_recording_roots_watch(self) -> None:
        """Launch-time background check for Steam recording folders on newly attached drives."""
        if getattr(self, "_steam_roots_worker", None) is not None:
            return
        worker = SteamRecordingRootsWorker(self.ui)
        self._steam_roots_worker = worker
        worker.found_roots.connect(self._on_steam_recording_roots_found)
        worker.start()

    def _on_steam_recording_roots_found(self, roots) -> None:
        """Adds recording folders never seen before; ones the user removed earlier stay removed."""
        self._steam_roots_worker = None
        settings = self.load_user_settings()
        seen_list = list(settings.get("steam_recording_roots_seen") or [])
        seen = {os.path.normcase(os.path.normpath(p)) for p in seen_list}
        fresh = [p for p in roots or [] if os.path.normcase(os.path.normpath(p)) not in seen]
        if not fresh:
            return
        scan = getattr(self, "_library_scan_worker", None)
        if scan is not None and scan.isRunning():
            retry_roots = list(roots)
            QTimer.singleShot(1500, lambda: self._on_steam_recording_roots_found(retry_roots))
            return
        self.save_user_settings("steam_recording_roots_seen", seen_list + fresh)

        current = list(getattr(self, "clips_folders", []) or [])
        if not current:
            return
        added = [p for p in fresh if not _library_root_is_covered(p, current)]
        if not added:
            return

        self.clips_folders.extend(added)
        self._save_clips_folders()
        for path in added:
            self._include_library_root_in_saved_folders(path)
        self._update_folder_picker_label()
        logging.info("Steam recording folders added on launch: %s", added)
        self.scan_clips(announce_duplicates=False, fast=True)
        if hasattr(self, "set_status"):
            self.set_status("Found Steam recordings: " + ", ".join(added))

    def start_new_clip_watch(self) -> None:
        """Starts watching library roots for clips Steam saves while Steempeg runs."""
        from steempeg.services.new_clip_watcher import NewClipWatcher

        if getattr(self, "_new_clip_watcher", None) is None:
            self._new_clip_watcher = NewClipWatcher(self.ui)
            self._new_clip_watcher.new_clip_ready.connect(self._on_new_clip_ready)
            self._new_clip_watcher.clip_removed.connect(self._on_watched_clip_removed)
        self._new_clip_watcher.start(list(getattr(self, "clips_folders", []) or []))

    def _on_new_clip_ready(self, clip_path: str) -> None:
        """Remembers the clip, notifies, and quietly adds it to the library."""
        if not os.path.isdir(clip_path) or not os.path.isfile(os.path.join(clip_path, "clip.pb")):
            return
        from steempeg.core.steam_recording_metadata import is_temporary_steam_clip

        if is_temporary_steam_clip(clip_path):
            return
        from steempeg.services.new_clip_trace import start_file_snapshots, trace

        start_file_snapshots(clip_path)
        trace(clip_path, "ui-received", scan_active=getattr(self, "_clips_scan_active", False))
        for delay in (0, 2000, 8000, 20000):
            QTimer.singleShot(delay, lambda path=clip_path: self._trace_new_clip_ui(path))
        self._last_new_clip_path = clip_path
        self._notify_new_clip(clip_path)
        self._append_new_clip_to_library()

    def _on_watched_clip_removed(self, clip_path: str) -> None:
        """Drop transient/deleted Steam clips and dismiss any corner card for them."""
        if not clip_path or os.path.isdir(clip_path):
            return
        popups = getattr(self, "_new_clip_popups", None)
        if popups is not None and hasattr(popups, "dismiss_clip"):
            popups.dismiss_clip(clip_path)
        if hasattr(self, "_remove_library_clip_paths_from_ui"):
            try:
                self._remove_library_clip_paths_from_ui([clip_path])
                live = getattr(self, "_clip_live_paths", None)
                if isinstance(live, set):
                    live.discard(os.path.normcase(os.path.normpath(clip_path)))
                if hasattr(self, "reapply_saved_library_filters"):
                    self.reapply_saved_library_filters()
                if hasattr(self, "_persist_clips_library_snapshot"):
                    self._persist_clips_library_snapshot()
            except Exception:
                logging.debug("Library UI drop after clip removal failed", exc_info=True)

    def _trace_new_clip_ui(self, clip_path: str) -> None:
        """Temporary read-only comparison of the table and actual card label."""
        from steempeg.services.new_clip_trace import trace

        try:
            key = self._clip_key(clip_path)
            table = self.ui.table_clips
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if item is None or self._clip_key(item.data(Qt.UserRole)) != key:
                    continue
                values = [table.item(row, col).text() if table.item(row, col) else None
                          for col in range(4)]
                cards = []
                grid = getattr(self, "grid_clips", None)
                for index in range(grid.count() if grid is not None else 0):
                    gitem = grid.item(index)
                    if self._clip_key(gitem.data(Qt.UserRole + 1)) != key:
                        continue
                    card = grid.itemWidget(gitem)
                    label = getattr(card, "date_lbl", None)
                    cards.append(dict(materialized=card is not None,
                                      visible=card.isVisible() if card else False,
                                      footer=label.text() if label is not None else None,
                                      tooltip=label.toolTip() if label is not None else None))
                trace(clip_path, "ui-snapshot", listed=True, table_values=values, cards=cards,
                      scan_active=getattr(self, "_clips_scan_active", False))
                return
            trace(clip_path, "ui-snapshot", listed=False,
                  scan_active=getattr(self, "_clips_scan_active", False))
        except RuntimeError:
            # The app may close before the last diagnostic timer runs.
            return

    def _notify_new_clip(self, clip_path: str) -> None:
        """Show the app's independent clip window, including while in the tray."""
        from steempeg.infra.os_notify import main_window_is_off_screen
        from steempeg.ui.settings_dialog import KEY_NOTIFY_ON_NEW_CLIP
        from steempeg.services.new_clip_trace import trace

        enabled = True
        if hasattr(self, "load_user_settings"):
            try:
                enabled = bool(self.load_user_settings().get(KEY_NOTIFY_ON_NEW_CLIP, True))
            except Exception:
                enabled = True
        if not enabled:
            trace(clip_path, "notification-disabled")
            return
        parent = getattr(self, "ui", None)
        away = main_window_is_off_screen(parent)
        self.show_new_clip_popup(clip_path)
        trace(clip_path, "notification-popup-shown", main_window_hidden=away)
        if away:
            from steempeg.infra.system_sound import play_system_sound

            play_system_sound()

    def open_clip_from_os_toast(self, clip_path: str) -> None:
        """Opens the Express player for a clip chosen from an OS notification."""
        path = os.path.normpath(str(clip_path or "").strip().strip('"'))
        if not path or not os.path.isdir(path):
            logging.info("OS toast clip is not a folder: %s", path)
            return
        self.open_express_player(path)

    def is_new_clip_watch_paused(self) -> bool:
        """Tells whether new Steam clips are currently ignored (tray menu toggle)."""
        watcher = getattr(self, "_new_clip_watcher", None)
        return bool(watcher is not None and watcher.is_paused())

    def set_new_clip_watch_paused(self, paused: bool) -> None:
        """Pauses or resumes new-clip popups; clips saved while paused stay quiet."""
        watcher = getattr(self, "_new_clip_watcher", None)
        if watcher is not None:
            watcher.set_paused(paused)

    def find_last_clip_for_express(self) -> str:
        """Returns the clip saved most recently this session, else the newest library clip, else ''."""
        last = getattr(self, "_last_new_clip_path", "") or ""
        if last and os.path.isdir(last):
            return last
        newest = self.list_newest_library_clips(1)
        return newest[0] if newest else ""

    def bring_main_window_forward(self) -> None:
        """Shows the main window from the tray / minimized state and focuses it."""
        tray = getattr(self, "_tray", None)
        if tray is not None:
            tray.show_main_window()
            return
        from steempeg.infra.window_focus import force_widget_foreground

        window = self.ui
        if window.isMinimized():
            window.setWindowState(
                (window.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
            )
        window.show()
        window.raise_()
        force_widget_foreground(window)

    def show_new_clip_popup(self, clip_path: str) -> None:
        """Shows the «New clip» corner card for a clip folder (also used by Dev Tools)."""
        from steempeg.services.new_clip_watcher import describe_new_clip
        from steempeg.ui.new_clip_popup import NewClipPopupStack
        from steempeg.ui.settings_prefs import load_new_clip_popup_corner

        info = describe_new_clip(
            clip_path,
            getattr(self, "game_names_cache", None),
            getattr(self, "cache_dir", ""),
        )
        if getattr(self, "_new_clip_popups", None) is None:
            self._new_clip_popups = NewClipPopupStack(
                self.open_express_player, self.express_new_clip_from_popup,
                corner=load_new_clip_popup_corner(self.load_user_settings()),
            )
        self._new_clip_popups.show_clip(info)
        self._resolve_new_clip_identity(info)

    def _resolve_new_clip_identity(self, info) -> None:
        """Fetch a missing game name and icon without blocking the card."""
        from steempeg.core.games import is_unresolved_game_name

        app_id = (info.app_id or "").strip()
        if not app_id:
            return
        needs_name = is_unresolved_game_name(info.game_name, app_id)
        cache_dir = getattr(self, "cache_dir", "") or ""
        cached_icon = games.game_icon_cache_path(cache_dir, app_id) if cache_dir else ""
        needs_icon = not (info.icon_path and os.path.isfile(info.icon_path))
        if cached_icon and os.path.isfile(cached_icon):
            needs_icon = False
        if not needs_name and not needs_icon:
            return

        from steempeg.ui.new_clip_popup import NewClipIdentityWorker

        host = self
        worker = NewClipIdentityWorker(app_id, cache_dir, needs_name, needs_icon)
        workers = getattr(self, "_new_clip_identity_workers", None)
        if workers is None:
            workers = []
            self._new_clip_identity_workers = workers
        workers.append(worker)

        def _apply(got_id: str, name: str, icon: str, clip_path: str = info.path) -> None:
            if name:
                cache = getattr(host, "game_names_cache", None)
                if cache is None:
                    cache = {}
                    host.game_names_cache = cache
                cache[got_id] = name
                if hasattr(host, "save_json_cache"):
                    host.save_json_cache()
            stack = getattr(host, "_new_clip_popups", None)
            if stack is not None:
                stack.update_game_face(clip_path, name, icon)

        def _drop() -> None:
            if worker in workers:
                workers.remove(worker)

        worker.resolved.connect(_apply)
        worker.finished.connect(_drop)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def list_newest_library_clips(self, count: int) -> list[str]:
        """Returns up to ``count`` saved Steam clips (``clip_*``) from the library, newest first."""
        stamped = []
        for row in getattr(self, "_library_clip_rows", None) or []:
            if not os.path.basename(os.path.normpath(row.full_path)).lower().startswith("clip_"):
                continue
            try:
                stamped.append((os.path.getmtime(row.full_path), row.full_path))
            except OSError:
                continue
        stamped.sort(reverse=True)
        return [path for _mtime, path in stamped[:count]]

    def _append_new_clip_to_library(self) -> None:
        """Runs the quiet new-clips-only scan, waiting for a running scan to finish first."""
        from steempeg.services.new_clip_trace import trace

        path = getattr(self, "_last_new_clip_path", "")
        if path:
            trace(path, "append-request", scan_active=getattr(self, "_clips_scan_active", False))
        scan = getattr(self, "_library_scan_worker", None)
        if getattr(self, "_clips_scan_active", False) or (scan is not None and scan.isRunning()):
            QTimer.singleShot(1500, self._append_new_clip_to_library)
            return
        self._append_new_clips_only()

    def _library_has_clip_row(self, clip_path: str) -> bool:
        """Checks whether a clip folder is already listed in the Clips library."""
        key = os.path.normcase(os.path.normpath(clip_path))
        for row in getattr(self, "_library_clip_rows", None) or []:
            if os.path.normcase(os.path.normpath(row.full_path)) == key:
                return True
        return False

    def open_new_clip_from_popup(self, clip_path: str, *, open_render_settings: bool = False) -> None:
        """Brings the main window forward and opens the clip once the library lists it."""
        self.bring_main_window_forward()
        self._open_new_clip_when_listed(
            clip_path, attempts_left=40, open_render_settings=open_render_settings
        )

    def _open_new_clip_when_listed(
        self, clip_path: str, *, attempts_left: int, open_render_settings: bool = False
    ) -> None:
        """Opens the clip in Clips Manager, retrying while the quiet scan is still adding it."""
        if self._library_has_clip_row(clip_path):
            self.open_source_clip(clip_path, play=True)
            if open_render_settings:
                QTimer.singleShot(400, self._show_render_settings_window)
            return
        if attempts_left <= 0:
            logging.warning("New clip never showed up in the library: %s", clip_path)
            return
        QTimer.singleShot(
            500,
            lambda: self._open_new_clip_when_listed(
                clip_path,
                attempts_left=attempts_left - 1,
                open_render_settings=open_render_settings,
            ),
        )

    def _show_render_settings_window(self) -> None:
        """Opens the Render Settings window, or raises it when it is already open."""
        dlg = getattr(self, "_desktop_render_settings_dlg", None)
        try:
            if dlg is not None and dlg.isVisible():
                dlg.raise_()
                dlg.activateWindow()
                return
        except RuntimeError:
            pass
        self.toggle_desktop_render_settings()

    def open_express_player(self, clip_path: str) -> None:
        """Opens the Steam-like Express mini player for a clip (one window per clip)."""
        from steempeg.services.new_clip_watcher import describe_new_clip
        from steempeg.ui.express_player import ExpressPlayerWindow
        from steempeg.infra.window_focus import force_widget_foreground

        players = getattr(self, "_express_players", None)
        if players is None:
            players = self._express_players = {}
        key = os.path.normcase(os.path.normpath(clip_path))
        existing = players.get(key)
        if existing is not None:
            try:
                existing.showNormal()
                existing.raise_()
                force_widget_foreground(existing)
                return
            except RuntimeError:
                players.pop(key, None)
        info = describe_new_clip(
            clip_path,
            getattr(self, "game_names_cache", None),
            getattr(self, "cache_dir", ""),
        )
        player = ExpressPlayerWindow(self, info)
        player.destroyed.connect(lambda _=None, k=key: players.pop(k, None))
        players[key] = player
        player.show()
        force_widget_foreground(player)
        QTimer.singleShot(0, player.open_clip)

    def start_express_render(
        self,
        clip_path: str,
        *,
        preset_name: str | None = None,
        trim_ms: tuple[int, int] | None = None,
    ):
        """Builds and starts a background Express render; returns the runner or None."""
        from steempeg.ui.express_render import build_express_job

        express_job = build_express_job(self, clip_path, preset_name=preset_name, trim_ms=trim_ms)
        if express_job is None:
            logging.warning("Express: could not build a job for %s", clip_path)
            return None
        return self.start_prepared_express_render(express_job)

    def start_prepared_express_render(self, express_job):
        """Start a prepared Express job without changing the main editor."""
        from steempeg.ui.express_render import ExpressRender

        render = ExpressRender(self, express_job, parent=self.ui)
        running = getattr(self, "_express_renders", None)
        if running is None:
            running = self._express_renders = []
        running.append(render)
        render.finished.connect(lambda *_args, r=render: self._forget_express_render(r))
        if not render.start():
            return None
        return render

    def _forget_express_render(self, render) -> None:
        """Drops a finished Express render from the keep-alive list."""
        running = getattr(self, "_express_renders", None) or []
        if render in running:
            running.remove(render)
        render.deleteLater()

    def add_express_clip_to_queue(
        self, clip_path: str, *, trim_ms: tuple[int, int] | None = None
    ) -> bool:
        """Queues a clip in the Render Queue with the Express recipe and the player's trim."""
        from steempeg.ui.express_render import build_express_job

        express_job = build_express_job(self, clip_path, trim_ms=trim_ms)
        if express_job is None:
            return False
        was_duplicate = bool(self.render_queue.contains_clip(clip_path))
        self._commit_queue_job(express_job.job, clip_path, was_duplicate, sync_ui=True)
        return True

    def recycle_clip(self, clip_path: str) -> None:
        """Moves a clip folder to the Recycle Bin and drops it from the library."""
        from steempeg.infra.recycle_bin import send_to_recycle_bin

        if hasattr(self, "release_media_before_delete"):
            self.release_media_before_delete(clip_path)
        try:
            from steempeg.infra.media_cache import purge_clip_media_cache

            purge_clip_media_cache(getattr(self, "cache_dir", None), clip_path)
        except Exception:
            logging.exception("Clip media-cache purge failed")
        send_to_recycle_bin(clip_path)
        logging.info("Moved clip to Recycle Bin: %s", clip_path)
        if hasattr(self, "_on_queue_source_removed"):
            self._on_queue_source_removed(clip_path)
        if hasattr(self, "_remove_library_clip_paths_from_ui"):
            self._remove_library_clip_paths_from_ui([clip_path])
            live = getattr(self, "_clip_live_paths", None)
            if isinstance(live, set):
                live.discard(os.path.normcase(os.path.normpath(clip_path)))
            if hasattr(self, "_persist_clips_library_snapshot"):
                try:
                    self._persist_clips_library_snapshot()
                except Exception:
                    logging.debug("Clip snapshot persist after recycle failed", exc_info=True)

    def express_new_clip_from_popup(self, clip_path: str):
        """Popup Express: renders right away with the automatic recipe (Original / max for Issues)."""
        logging.info("Express requested from popup: %s", clip_path)
        return self.start_express_render(clip_path, preset_name="")

    def _library_folder_changes_locked(self) -> bool:
        """Keep roots stable until both scan results and discovery are published."""
        return bool(getattr(self, "_clips_scan_active", False)
                    or getattr(self, "_progressive_clips_worker", None) is not None)

    def discover_steam_folders(self):
        """User action: merge any newly found Steam clip folders into the library."""
        if self._library_folder_changes_locked():
            return
        from steempeg.core.steam_paths import get_steam_path

        before = {os.path.normpath(p) for p in getattr(self, "clips_folders", [])}
        was_empty = not before
        added = self.auto_discover_steam_folders(save=True)
        after = {os.path.normpath(p) for p in getattr(self, "clips_folders", [])}

        if added:
            logging.info("Steam auto-discovery added %s folder(s): %s", len(added), added)
            if was_empty:
                self._reset_clips_filter_memory()
            else:
                for path in added:
                    self._include_library_root_in_saved_folders(path)
            # New Steam folders: probe new/changed clips (reuse cached health) with lazy cards.
            self.scan_clips(
                announce_duplicates=True, fast=False, force_health=False, lazy_cards=True
            )
            steempeg_information(
                self.ui,
                "Steam folders found",
                f"Added {len(added)} Steam clips folder(s):\n\n" + "\n".join(added),
            )
            return

        discovered = _merge_discovered_roots(
            discover_steam_clips_folders(), discover_steam_recording_roots()
        )
        if not discovered:
            steam = get_steam_path()
            steempeg_information(
                self.ui,
                "Steam folders",
                "No Steam Game Recording folders were found.\n\n"
                "Looked under:\n"
                f"{os.path.join(steam, 'userdata', '<Steam ID>', 'gamerecordings', 'clips')}\n"
                "Steam libraries and folders up to two levels deep on every local drive "
                "(looking for gamerecording.pb)",
            )
            return

        if before == after:
            steempeg_information(
                self.ui,
                "Steam folders",
                "All discovered Steam folders are already in your library.",
            )

    def choose_folder(self):
        """Pick the primary clips folder (first library root)."""
        if self._library_folder_changes_locked():
            return
        folder = QFileDialog.getExistingDirectory(
            self.ui, "Select primary clips folder", self._default_clips_dialog_path()
        )
        if not folder or self._library_folder_changes_locked():
            return
        folder = os.path.normpath(folder)
        was_empty = not bool(getattr(self, "clips_folders", None))
        if not self.clips_folders:
            self.clips_folders = [folder]
        else:
            if folder in self.clips_folders[1:]:
                self.clips_folders.remove(folder)
            self.clips_folders[0] = folder
        self.clips_folder = self.clips_folders[0]
        self.save_user_settings("user_cleared_library", False)
        self._save_clips_folders()
        self._update_folder_picker_label()
        # First folder after an empty library: Drop stale filters (old Folders
        # chips would hide every clip until Refresh).
        if was_empty:
            self._reset_clips_filter_memory()
        # First / primary folder: probe new/changed clips (reuse cached health) with lazy cards.
        self.scan_clips(
            announce_duplicates=True, fast=False, force_health=False, lazy_cards=True
        )

    def add_clips_folder(self):
        """Append another folder to the library scan list."""
        if self._library_folder_changes_locked():
            return
        folder = QFileDialog.getExistingDirectory(
            self.ui, "Add clips folder", self._default_clips_dialog_path()
        )
        if not folder or self._library_folder_changes_locked():
            return
        folder = os.path.normpath(folder)
        if folder in self.clips_folders:
            steempeg_information(self.ui, "Library folders", "That folder is already in the list.")
            return
        was_empty = not bool(getattr(self, "clips_folders", None))
        if not self.clips_folders:
            self.clips_folders = [folder]
            self.clips_folder = folder
        else:
            self.clips_folders.append(folder)
        self.save_user_settings("user_cleared_library", False)
        self._save_clips_folders()
        self._update_folder_picker_label()
        if was_empty:
            self._reset_clips_filter_memory()
        else:
            # New root must not stay invisible under a Folders filter that only
            # listed the older roots (looked like "only the last folder counts").
            self._include_library_root_in_saved_folders(folder)
        # New folder: probe new/changed clips (reuse cached health) with lazy cards.
        self.scan_clips(
            announce_duplicates=True, fast=False, force_health=False, lazy_cards=True
        )

    def _include_library_root_in_saved_folders(self, path: str) -> None:
        """Append a newly added library root to an active Folders filter list."""
        saved = getattr(self, "saved_filter_state", None)
        if not isinstance(saved, dict) or not saved.get("active"):
            return
        if "folders" not in saved:
            return
        folders = [p for p in (saved.get("folders") or []) if p]
        if not folders:
            return
        key = os.path.normcase(os.path.normpath(path))
        existing = {os.path.normcase(os.path.normpath(p)) for p in folders}
        if key in existing:
            return
        saved = dict(saved)
        saved["folders"] = folders + [os.path.normpath(path)]
        self.saved_filter_state = saved
        if hasattr(self, "_persist_library_filter_memory"):
            self._persist_library_filter_memory()
        menu = getattr(self, "filter_menu", None)
        if menu is not None:
            try:
                menu.deleteLater()
            except Exception:
                pass
            self.filter_menu = None

    def remove_clips_folder(self, path):
        """Remove one library root and rescan like Refresh (filters wiped)."""
        if self._library_folder_changes_locked():
            return
        if path in self.clips_folders:
            self.clips_folders.remove(path)
        self.clips_folder = self.clips_folders[0] if self.clips_folders else ""
        self._save_clips_folders()
        self._update_folder_picker_label()
        # Folder list changed — drop remembered filters. Leaving Folders/Games
        # chips pointed at the removed root left a blank library (badge still
        # active) until the user hit Refresh by hand.
        self._reset_clips_filter_memory()
        self.scan_clips(
            announce_duplicates=True, fast=False, force_health=False, lazy_cards=True
        )

    def clear_clips_folders(self):
        """Drop every saved library root."""
        if self._library_folder_changes_locked():
            return
        if not self.clips_folders:
            return
        if not steempeg_question(
            self.ui,
            "Clear library folders",
            "Remove all clips folders from the library?",
            detail="Use + → Discover Steam folders… or Choose Folder to add them again.",
        ):
            return
        if self._library_folder_changes_locked():
            return
        self.clips_folders = []
        self.clips_folder = ""
        self.save_user_settings("user_cleared_library", True)
        self._save_clips_folders()
        self._library_clip_rows = []
        clear_clips_library_cache(getattr(self, "cache_dir", None))
        self._reset_clips_filter_memory()
        self._update_folder_picker_label()
        self.scan_clips()

    def _folder_row_icon_button(
        self,
        icon_file: str,
        object_name: str,
        tooltip: str,
        callback,
    ) -> QPushButton:
        btn = QPushButton()
        btn.setObjectName(object_name)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(tooltip)
        icon_path = get_resource_path(icon_file)
        if os.path.isfile(icon_path):
            btn.setIcon(QIcon(icon_path))
            btn.setIconSize(QSize(15, 15))
        btn.clicked.connect(callback)
        return btn

    def _folder_panel_row(self, menu, path, is_main):
        """One folder row for the dropdown: label, optional replace, and remove ✕."""
        row = QWidget()
        row.setObjectName("FolderRow")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(10, 7, 8, 7)
        row_layout.setSpacing(8)

        exists = os.path.isdir(path)
        prefix = "★ " if is_main else ""
        display = path if len(path) <= 42 else "…" + path[-41:]
        label = QLabel(prefix + display)
        label.setObjectName("FolderRowLabel")
        label.setFont(tok.ui_qfont(13, weight=QFont.Weight.Bold))
        tip = "Main folder\n" if is_main else ""
        steam_id = steam_id_from_clips_folder(path)
        if steam_id:
            tip += f"Steam ID: {steam_id}\n"
        label.setToolTip(tip + (path if exists else f"{path}\n(Folder not found on disk)"))
        if not exists:
            label.setProperty("missing", True)
        row_layout.addWidget(label, 1)

        controls = []
        if is_main:
            btn_replace = self._folder_row_icon_button(
                "clipcutback.png",
                "FolderRowReplace",
                "Replace main folder (keeps additional folders)",
                lambda _checked=False: (menu.close(), self.choose_folder()),
            )
            row_layout.addWidget(btn_replace)
            controls.append(btn_replace)

        btn_x = self._folder_row_icon_button(
            "multiplier.png",
            "FolderRowRemove",
            "Remove this folder",
            lambda _checked=False, p=path: (menu.close(), self.remove_clips_folder(p)),
        )
        row_layout.addWidget(btn_x)
        controls.append(btn_x)

        frame = QWidget()
        frame.setObjectName("FolderRowFrame")
        frame_layout = QHBoxLayout(frame)
        frame_layout.setContentsMargins(12, 2, 12, 2)
        frame_layout.setSpacing(0)
        frame_layout.addWidget(row)

        action_row = QWidgetAction(menu)
        action_row.setDefaultWidget(frame)
        menu.addAction(action_row)
        return controls

    def show_folders_panel(self):
        """Dropdown panel (styled like Logs) listing the main + extra library folders."""
        from steempeg.ui.widgets.folder_picker_button import FolderScanHeader

        menu = QMenu(self.folder_picker)
        ut.set_stylesheet_if_changed(menu, ut.folders_menu_stylesheet())

        header = FolderScanHeader(menu)
        header_action = QWidgetAction(menu)
        header_action.setDefaultWidget(header)
        menu.addAction(header_action)
        menu.addSeparator()

        controls = []
        for idx, path in enumerate(self.clips_folders):
            controls.extend(self._folder_panel_row(menu, path, is_main=(idx == 0)))

        menu.addSeparator()
        action_discover = menu.addAction("🔍  Discover Steam folders…")
        action_discover.triggered.connect(self.discover_steam_folders)
        action_add = menu.addAction(
            "➕  Add another folder…" if self.clips_folders else "📂  Choose folder manually…"
        )
        action_add.triggered.connect(self.add_clips_folder if self.clips_folders else self.choose_folder)
        controls.extend((action_discover, action_add))

        if len(self.clips_folders) > 1:
            action_clear = menu.addAction("🧹  Clear list")
            action_clear.triggered.connect(self.clear_clips_folders)
            controls.append(action_clear)

        def sync_scan_state():
            busy = self._library_folder_changes_locked()
            total = int(getattr(self, "_scan_total", 0) or 0)
            done = int(getattr(self, "_scan_inserted", 0) or 0)
            percent = min(99, int(100 * done / total)) if total > 0 else None
            header.set_progress(busy, percent)
            for control in controls:
                control.setEnabled(not busy)
            self.folder_picker.main_btn.setEnabled(not busy)

        sync_scan_state()
        timer = QTimer(menu)
        timer.setInterval(80)
        timer.timeout.connect(sync_scan_state)
        timer.start()

        # Open the panel directly above the + button: align the panel's bottom-right
        # corner with the + 's top-right corner so it grows upward, not off to the side.
        btn = self.folder_picker.add_btn
        size = menu.sizeHint()
        top_right = btn.mapToGlobal(btn.rect().topRight())
        pos = QPoint(top_right.x() - size.width(), top_right.y() - size.height())
        try:
            menu.exec(pos)
        finally:
            timer.stop()
            header.set_progress(False)
            self.folder_picker.main_btn.setEnabled(not self._library_folder_changes_locked())
            menu.deleteLater()
