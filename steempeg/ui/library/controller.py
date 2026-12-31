"""Clip library: grid/list view, context menus, scanning, filtering and metadata.

Mixed into the main application. These methods populate and refresh the clip
library, drive the right-click menus and clip deletion, handle sorting/filtering,
resolve game names and icons, and let the user choose the clips folder. They run on
the application instance and reach its widgets and state through self.
"""
from __future__ import annotations

from dataclasses import replace
import logging
import math
import os
import re
import time
import shutil
from weakref import WeakSet
from PySide6.QtCore import (
    Qt,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    QTimer,
    QItemSelection,
    QItemSelectionModel,
    QPersistentModelIndex,
)
from PySide6.QtGui import QBrush, QColor, QCursor, QFont, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QTableWidgetItem,
    QWidget,
    QWidgetAction,
)
from steempeg.ui.icon_assets import health_icon
from steempeg.ui import design_tokens as tok
from steempeg.core import games
from steempeg.core.clip_identity import (
    session_duplicate_paths_to_drop,
)
from steempeg.core.clip_thumbnails import (
    clip_poster_cache_path_nostat,
    resolve_clip_thumbnail,
    resolve_clip_thumbnail_ui_safe,
)
from steempeg.ui.library.clip_poster_backfill import (
    ClipPosterBackfillWorker,
    ProgressivePosters,
    read_progressive_poster,
)
from steempeg.ui.library.scan_worker import LibraryScanWorker
from steempeg.ui.library.refresh_workers import (
    ClipDurationBackfillWorker,
    ClipHealthRecheckWorker,
    RenderedHealthRecheckWorker,
    RenderedRemuxWorker,
    SteamBannersRefreshWorker,
    SteamIconsRefreshWorker,
    SteamNamesRefreshWorker,
    SteamRecordingRootsWorker,
)
from steempeg.library.scan import (
    ScannedClip,
    _find_mpd,
    _parse_duration_from_mpd,
    clip_folder_default_sort_key,
)
from steempeg.library.clips_library_cache import (
    clear_clips_library_cache,
    clips_from_library_cache,
    save_clips_library_cache,
    seed_clips_from_health_cache,
)
from steempeg.core.dash import discovery, health, mpd
from steempeg.ui.library.filters import clip_folder_sort_key
from steempeg.core.steam_paths import (
    default_clips_dialog_path,
    discover_steam_clips_folders,
    discover_steam_recording_roots,
    steam_id_from_clips_folder,
)
from steempeg.infra.locale_time import format_clip_date, format_clip_time, parse_clip_datetime_text
from steempeg.infra import cache as json_cache
from steempeg.infra.paths import get_resource_path
from steempeg.ui.pro_appearance import render_status_color, themed_asset_path
from steempeg.ui.library.filters import FilterMenu
from steempeg.ui.library.grid_view import ClipCard
from steempeg.ui.message_dialog import (
    steempeg_confirm_delete,
    steempeg_critical,
    steempeg_information,
    steempeg_question,
    steempeg_warning,
)
from steempeg.ui import ui_theme as ut
from steempeg.ui.library.clips_filters_tags_notes import LibraryFiltersTagsNotesMixin
from steempeg.ui.library.clips_viewport import (
    LibraryClipsViewportMixin,
    _clips_card_cell_size,
)
from steempeg.ui.library.clips_sort_and_icons import LibrarySortIconsMixin


from steempeg.ui.library.clips_constants import (
    _CLIP_CURED_ROLE,
    _CLIP_DURATION_PLACEHOLDERS,
    _CLIP_HEALTH_ISSUES_ROLE,
    _CLIP_HEALTH_ROLE,
    _format_library_duration_sec,
    _library_root_is_covered,
    _merge_discovered_roots,
)


from steempeg.ui.library.clips_health_and_salvage import LibraryHealthSalvageMixin
from steempeg.ui.library.clips_selection_and_context import LibrarySelectionContextMixin
from steempeg.ui.library.clips_folders_and_watch import LibraryFoldersWatchMixin
from steempeg.ui.library.clips_scan import LibraryClipsScanMixin


class LibraryMixin(LibraryHealthSalvageMixin, LibrarySelectionContextMixin, LibraryFoldersWatchMixin, LibraryFiltersTagsNotesMixin, LibraryClipsScanMixin, LibraryClipsViewportMixin, LibrarySortIconsMixin):
    _REFRESH_PULSE_MIN_MS = 320

    _MULTI_SELECT_MODIFIERS = Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier

    _TOGGLE_SELECT_MODIFIERS = Qt.ControlModifier | Qt.AltModifier

    def _sync_library_scrollbars(self, *, force_hide: bool = False) -> None:
        from steempeg.ui.library.library_styles import sync_library_scrollbars

        sync_library_scrollbars(self, force_hide=force_hide)

    def _collect_library_app_ids(self):
        """Unique Steam app ids currently listed in the clips table."""
        ids = set()
        if not hasattr(self.ui, "table_clips"):
            return ids
        for row in range(self.ui.table_clips.rowCount()):
            item = self.ui.table_clips.item(row, 0)
            if not item:
                continue
            clip_path = item.data(Qt.UserRole)
            if not clip_path:
                continue
            parts = os.path.basename(clip_path).split("_")
            if len(parts) >= 2 and parts[1].isdigit():
                ids.add(parts[1])
        return ids

    def setup_refresh_menu(self):
        """Attach the Refresh ▾ dropdown (Light/Full per tab, Full All, Steam/health extras)."""
        btn = getattr(self, "btn_refresh", None)
        if btn is None or not hasattr(btn, "menu_btn"):
            return
        # Avoid stacking handlers if setup runs more than once.
        from steempeg.ui.signal_utils import safe_disconnect

        safe_disconnect(btn.menu_btn.clicked)

        def _show_menu():
            if hasattr(btn, "is_busy") and btn.is_busy():
                return
            menu = QMenu(self.ui)
            ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())

            from steempeg.ui.widgets.refresh_button import RefreshMenuHeader

            header = RefreshMenuHeader(menu)
            header_action = QWidgetAction(menu)
            header_action.setDefaultWidget(header)
            menu.addAction(header_action)
            menu.addSeparator()

            mode = getattr(self, "_library_panel_mode", "clips")

            if mode == "rendered":
                section_name = "Rendered videos"
                light_tip = (
                    "Quickly sync new or removed rendered files and missing previews "
                    "without clearing the list or filters."
                )
                full_tip = "Rescan the Records / export folder from scratch."
            elif mode == "screenshots":
                section_name = "Screenshots"
                light_tip = (
                    "Quickly sync new or removed screenshots and missing thumbnails "
                    "without clearing the list or filters."
                )
                full_tip = "Rescan the Screenshots folder and Steam userdata from scratch."
            else:
                section_name = "Clips Manager"
                light_tip = (
                    "Quickly pick up new or removed clips, missing previews, and durations "
                    "without closing your clip or clearing filters."
                )
                full_tip = "Rescan Clips Manager folders from scratch."

            action_light = menu.addAction(f"⚡  Light Refresh {section_name}")
            action_light.setToolTip(light_tip)
            action_light.triggered.connect(self.light_refresh_active_library_section)

            action_full = menu.addAction(f"🔄  Full Refresh {section_name}")
            action_full.setToolTip(full_tip)
            action_full.triggered.connect(self.full_refresh_active_library_section)

            action_full_all = menu.addAction("🔄  Full Refresh All")
            action_full_all.setToolTip(
                "Full rescan of Clips Manager, Rendered videos, and Screenshots from scratch."
            )
            action_full_all.triggered.connect(self.full_refresh_all_libraries)

            if mode == "clips":
                menu.addSeparator()
                action_icons = menu.addAction("🖼️  Refresh game icons from Steam…")
                action_banners = menu.addAction("🏞️  Refresh game banners from Steam…")
                action_names = menu.addAction("🏷️  Refresh game names from Steam…")
                menu.addSeparator()
                action_health = menu.addAction("🩺  Re-check clip health (ffprobe)…")

                action_icons.setToolTip(
                    "Re-downloads icons for games in your library. Uses the Steam CDN — "
                    "run only when icons look wrong."
                )
                action_banners.setToolTip(
                    "Re-downloads game hero banners from Steam for Clip info. "
                    "Uses the Steam CDN."
                )
                action_names.setToolTip(
                    "Re-fetches display names from the Steam store API. Uses network — "
                    "run only when a title is wrong."
                )
                action_health.setToolTip(
                    "Runs a full playback health pass (may call ffprobe per clip). "
                    "Does not rescan folders."
                )
                action_icons.triggered.connect(self.refresh_steam_icons)
                action_banners.triggered.connect(self.refresh_steam_banners)
                action_names.triggered.connect(self.refresh_steam_names)
                action_health.triggered.connect(self.recheck_clip_health)
            elif mode == "rendered":
                menu.addSeparator()
                action_rh = menu.addAction("🩺  Re-check rendered health…")
                action_rh.setToolTip(
                    "Re-probe duration metadata for files in the Rendered videos list "
                    "(not a full A/V corruption scan)."
                )
                action_rh.triggered.connect(self.recheck_rendered_health)

            menu.exec(btn.menu_btn.mapToGlobal(QPoint(0, btn.menu_btn.height())))

        btn.menu_btn.clicked.connect(_show_menu)

    def _any_user_refresh_running(self) -> bool:
        if getattr(self, "_clips_scan_active", False):
            return True
        if getattr(self, "_rendered_scan_active", False):
            return True
        shots_worker = getattr(self, "_steam_screenshots_worker", None)
        if shots_worker is not None and shots_worker.isRunning():
            return True
        return False

    def _apply_refresh_visual_lock(self, *, busy: bool) -> None:
        """Spin Refresh ▾ and freeze library shelves/controls without hiding scrollbars."""
        btn = getattr(self, "btn_refresh", None)
        ui = getattr(self, "ui", None)
        wait_tip = "Wait until library finishes refreshing…"
        view_names = (
            "grid_clips",
            "table_clips",
            "grid_rendered",
            "table_rendered",
            "grid_screenshots",
            "table_screenshots",
        )
        if busy:
            if btn is not None and hasattr(btn, "set_busy"):
                try:
                    btn.set_busy(True)
                except RuntimeError:
                    pass
            for name in view_names:
                w = getattr(self, name, None) or (
                    getattr(ui, name, None) if ui is not None else None
                )
                if w is not None:
                    try:
                        w.setEnabled(False)
                    except RuntimeError:
                        pass
            combo = getattr(self, "combo_sort", None)
            if combo is not None:
                try:
                    combo.setEnabled(False)
                    combo.setToolTip(wait_tip)
                except RuntimeError:
                    pass
            pill = getattr(self, "btn_filter_pill", None)
            if pill is not None:
                try:
                    pill.setEnabled(False)
                    pill.setToolTip(wait_tip)
                except RuntimeError:
                    pass
            return

        if getattr(self, "_clips_scan_active", False) and not getattr(
            self, "_scan_append_new_only", False
        ):
            self._sync_library_scan_interaction_lock(busy=True)
            if btn is not None and hasattr(btn, "set_busy"):
                try:
                    btn.set_busy(True)
                except RuntimeError:
                    pass
            return

        for name in view_names:
            w = getattr(self, name, None) or (
                getattr(ui, name, None) if ui is not None else None
            )
            if w is not None:
                try:
                    w.setEnabled(True)
                except RuntimeError:
                    pass
        combo = getattr(self, "combo_sort", None)
        if combo is not None:
            try:
                combo.setEnabled(True)
                combo.setToolTip("")
            except RuntimeError:
                pass
        pill = getattr(self, "btn_filter_pill", None)
        if pill is not None:
            try:
                pill.setEnabled(True)
                pill.setToolTip("Filters")
            except RuntimeError:
                pass
        if btn is not None and hasattr(btn, "set_busy"):
            try:
                btn.set_busy(False)
            except RuntimeError:
                pass

    def _begin_refresh_visual_feedback(self, *, light: bool) -> None:
        self._refresh_visual_active = True
        self._refresh_visual_is_light = bool(light)
        self._refresh_pulse_done = False
        self._apply_refresh_visual_lock(busy=True)
        timer = getattr(self, "_refresh_pulse_timer", None)
        if timer is None:
            timer = QTimer(getattr(self, "ui", None))
            timer.setSingleShot(True)
            timer.timeout.connect(self._on_refresh_pulse_done)
            self._refresh_pulse_timer = timer
        timer.start(self._REFRESH_PULSE_MIN_MS)

    def _on_refresh_pulse_done(self) -> None:
        self._refresh_pulse_done = True
        self._maybe_finish_refresh_visual_feedback()

    def _maybe_finish_refresh_visual_feedback(self) -> None:
        if not getattr(self, "_refresh_visual_active", False):
            return
        if self._any_user_refresh_running() or not getattr(
            self, "_refresh_pulse_done", True
        ):
            return
        self._refresh_visual_active = False
        self._refresh_visual_is_light = False
        self._apply_refresh_visual_lock(busy=False)
        if hasattr(self, "_sync_library_scrollbars"):
            QTimer.singleShot(0, self._sync_library_scrollbars)

    def light_refresh_active_library_section(self) -> None:
        """Light refresh only the active library tab (Clips / Rendered / Screenshots)."""
        self._begin_refresh_visual_feedback(light=True)
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode == "rendered":
            if hasattr(self, "light_refresh_rendered_library"):
                self.light_refresh_rendered_library()
            return
        if mode == "screenshots":
            if hasattr(self, "light_refresh_screenshots_library"):
                self.light_refresh_screenshots_library(only_if_loaded=False)
            return
        self.light_refresh_clips_library()

    def light_refresh_all_libraries(self) -> None:
        """Light refresh all libraries without forcing an unopened 8k Steam screenshot scan."""
        self._begin_refresh_visual_feedback(light=True)
        self.light_refresh_clips_library()
        if hasattr(self, "light_refresh_rendered_library"):
            self.light_refresh_rendered_library()
        if hasattr(self, "light_refresh_screenshots_library"):
            self.light_refresh_screenshots_library(only_if_loaded=True)

    def full_refresh_active_library_section(self) -> None:
        """Rescan only the active library tab (Clips / Rendered / Screenshots)."""
        self._begin_refresh_visual_feedback(light=False)
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode == "rendered":
            if hasattr(self, "set_status"):
                self.set_status("Refreshing Rendered videos…")
            if hasattr(self, "refresh_rendered_library"):
                self.refresh_rendered_library()
            return
        if mode == "screenshots":
            if hasattr(self, "refresh_screenshots_library"):
                self.refresh_screenshots_library(force=True)
            return
        if hasattr(self, "set_status"):
            self.set_status("Refreshing Clips Manager…")
        self.full_refresh_clips_library()

    def full_refresh_all_libraries(self) -> None:
        """Rescan every library panel from scratch (Clips + Rendered + Screenshots)."""
        self._begin_refresh_visual_feedback(light=False)
        if hasattr(self, "set_status"):
            self.set_status("Refreshing all libraries…")
        # Clips — always (even if another tab is active).
        self.full_refresh_clips_library()
        if hasattr(self, "refresh_rendered_library"):
            self.refresh_rendered_library()
        if hasattr(self, "refresh_screenshots_library"):
            self.refresh_screenshots_library(force=True)

    def refresh_active_library_section(self) -> None:
        """Backward-compatible alias for full per-tab refresh."""
        self.full_refresh_active_library_section()

    def refresh_all_libraries(self) -> None:
        """Backward-compatible alias for full refresh of all library tabs."""
        self.full_refresh_all_libraries()

    def _refresh_clips_missing_media(self) -> None:
        """Retry missing posters, durations, and cached Steam artwork without full rescan."""
        posters = getattr(self, "_progressive_clip_posters", None)
        if posters is not None and hasattr(posters, "clear_failed"):
            posters.clear_failed()
        if getattr(self, "_clips_progressive_active", False):
            if hasattr(self, "_schedule_clips_viewport_refresh"):
                self._schedule_clips_viewport_refresh(0)
        elif hasattr(self, "_schedule_clip_poster_backfill"):
            self._schedule_clip_poster_backfill(include_hidden=False)
        if hasattr(self, "_schedule_clip_duration_backfill"):
            self._schedule_clip_duration_backfill(live_only=False)
        QTimer.singleShot(0, lambda: self._start_startup_steam_meta_refresh(icons_only=True))

    def light_refresh_clips_library(self) -> None:
        """Quickly sync new/removed clips and missing media without resetting filters or player."""
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return
        if getattr(self, "_clips_scan_active", False):
            return
        worker = getattr(self, "_library_scan_worker", None)
        if worker is not None and worker.isRunning():
            return
        prog_worker = getattr(self, "_progressive_clips_worker", None)
        if prog_worker is not None and prog_worker.isRunning():
            return

        if not getattr(self, "_refresh_visual_active", False):
            self._begin_refresh_visual_feedback(light=True)

        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()

        rows = list(getattr(self, "_library_clip_rows", None) or [])
        missing_paths = [
            r.full_path
            for r in rows
            if getattr(r, "full_path", "") and not os.path.isdir(r.full_path)
        ]
        pruned = 0
        if missing_paths:
            if (
                hasattr(self, "_media_path_is_in_use")
                and any(self._media_path_is_in_use(p) for p in missing_paths)
                and hasattr(self, "close_current_clip")
            ):
                self.close_current_clip()
            pruned = self._remove_library_clip_paths_from_ui(missing_paths)
            if pruned:
                if hasattr(self, "reapply_saved_library_filters"):
                    self.reapply_saved_library_filters()
                elif hasattr(self, "sync_library_filter_view"):
                    self.sync_library_filter_view()
                if hasattr(self, "_persist_clips_library_snapshot"):
                    self._persist_clips_library_snapshot()

        self._light_refresh_clips_pruned = bool(pruned)
        self._refresh_clips_missing_media()

        library_roots = [
            f for f in (getattr(self, "clips_folders", None) or []) if f and os.path.exists(f)
        ]
        if not library_roots:
            self._light_refresh_clips_requested = False
            self._light_refresh_clips_pruned = False
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            if (
                getattr(self, "_library_panel_mode", "clips") == "clips"
                and hasattr(self, "update_status_indicator")
            ):
                self.update_status_indicator("Ready", "ready")
            return

        self._light_refresh_clips_requested = True
        self._append_new_clips_only()

    def _refresh_menu_busy(self) -> bool:
        for attr in (
            "_health_recheck_worker",
            "_rendered_health_recheck_worker",
            "_rendered_remux_worker",
            "_steam_icons_worker",
            "_steam_banners_worker",
            "_steam_names_worker",
            "_screenshot_names_worker",
        ):
            worker = getattr(self, attr, None)
            if worker is not None and worker.isRunning():
                return True
        return False

    def _steam_icon_is_cached(self, app_id: str) -> bool:
        """True when this game's icon file is already a real image."""
        path = games.game_icon_cache_path(self.cache_dir, app_id, fallback=False)
        try:
            return os.path.isfile(path) and os.path.getsize(path) > 100
        except OSError:
            return False

    def _steam_banner_is_cached(self, app_id: str) -> bool:
        """True when this game's banner file is already a real image."""
        path = games.game_banner_cache_path(self.cache_dir, app_id, fallback=False)
        try:
            return os.path.isfile(path) and os.path.getsize(path) > 100
        except OSError:
            return False

    def _steam_name_is_known(self, app_id: str) -> bool:
        """True when the name cache already has a real title for this app id."""
        name = str((getattr(self, "game_names_cache", None) or {}).get(str(app_id)) or "").strip()
        if not name:
            return False
        return not name.startswith("Unknown Game")

    def _start_startup_steam_meta_refresh(self, *, icons_only: bool = False) -> None:
        """Fill missing Steam artwork (icons + banners) and, on Full launch, missing names.

        Refresh ▾ still re-downloads everything. Startup only asks Steam for
        app ids whose icon, banner, or name is missing, so a second pass does
        not repeat work the scan just finished.
        """
        if self._refresh_menu_busy():
            QTimer.singleShot(500, lambda: self._start_startup_steam_meta_refresh(icons_only=icons_only))
            return
        app_ids = sorted(self._collect_library_app_ids())
        if not app_ids:
            logging.info(
                "Startup Full: no library app ids for Steam icons/banners/names refresh"
            )
            return
        icon_ids = [app_id for app_id in app_ids if not self._steam_icon_is_cached(app_id)]
        banner_ids = [app_id for app_id in app_ids if not self._steam_banner_is_cached(app_id)]
        name_ids = [] if icons_only else [app_id for app_id in app_ids if not self._steam_name_is_known(app_id)]
        self._startup_steam_banner_ids = banner_ids
        self._startup_steam_name_ids = name_ids
        if not icon_ids and not banner_ids and not name_ids:
            logging.info("Startup Full: game icons, banners, and names already cached")
            return
        logging.info(
            "Startup Full: %d icon(s), %d banner(s), and %d name(s) still missing",
            len(icon_ids),
            len(banner_ids),
            len(name_ids),
        )
        if icon_ids:
            self.refresh_steam_icons(
                quiet=True, chain_names=bool(name_ids), app_ids=icon_ids
            )
            return
        if banner_ids:
            self._startup_steam_banner_ids = None
            self.refresh_steam_banners(
                quiet=True, chain_names=bool(name_ids), app_ids=banner_ids
            )
            return
        self._steam_names_after_icons = False
        self.refresh_steam_names(quiet=True, app_ids=name_ids)

    def _steam_meta_progress_pct(self, done: int, total: int, *, stage: str) -> int:
        """Map icons (then optional names) onto one Full-style 0–100% strip."""
        total = max(1, int(total))
        done = max(0, min(int(done), total))
        frac = done / float(total)
        if stage == "icons":
            if getattr(self, "_steam_refresh_chain_names", False):
                pct = int(50.0 * frac)
                # Leave headroom so names can own 50–100.
                return min(pct, 49) if done >= total else pct
            return int(100.0 * frac)
        if getattr(self, "_steam_names_after_icons", False):
            return 50 + int(50.0 * frac)
        return int(100.0 * frac)

    def _paint_steam_meta_status(
        self,
        label: str,
        *,
        done: int,
        total: int,
        stage: str,
    ) -> None:
        """Purple loading wave + filling bar while Steam icons/names download."""
        self._steam_meta_refresh_active = True
        pct = self._steam_meta_progress_pct(done, total, stage=stage)
        text = f"{label} ({pct}%)"
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator(text, "busy", scan_phase="loading")
        elif hasattr(self, "set_status"):
            self.set_status(text)

    def _finish_steam_meta_status(self, msg: str, *, quiet: bool) -> None:
        """End Steam meta chrome: brief purple note, then Ready (never idle-green hang)."""
        self._steam_meta_refresh_active = False
        self._steam_names_after_icons = False
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator(msg, "accent", scan_phase=None)
            if hasattr(self, "_schedule_transient_status_clear"):
                # Quiet Full path: snap back quickly; menu refresh keeps the note a bit longer.
                self._schedule_transient_status_clear(1200 if quiet else 2800)
            else:
                self.update_status_indicator("Ready", "ready")
        elif hasattr(self, "set_status"):
            self.set_status(msg)

    def refresh_steam_icons(
        self,
        *,
        quiet: bool = False,
        chain_names: bool = False,
        app_ids: list | None = None,
    ):
        """Re-download game icons for every app id in the current library list.

        ``app_ids`` limits the job. Startup passes only ids with no cached file.
        """
        if self._refresh_menu_busy():
            if hasattr(self, "set_status"):
                self.set_status("A library refresh job is already running…")
            return
        ids = list(app_ids) if app_ids is not None else sorted(self._collect_library_app_ids())
        if not ids:
            return
        self._steam_refresh_quiet = bool(quiet)
        self._steam_refresh_chain_names = bool(chain_names)
        self._steam_names_after_icons = False
        self.game_icons_cache.clear()
        self._paint_steam_meta_status(
            f"Refreshing game icons from Steam (0/{len(ids)})",
            done=0,
            total=len(ids),
            stage="icons",
        )

        worker = SteamIconsRefreshWorker(ids, self.cache_dir, self.ui, prefer_network=not quiet)
        self._steam_icons_worker = worker
        worker.progress.connect(self._on_steam_icons_progress)
        worker.finished_icons.connect(self._on_steam_icons_finished)
        worker.failed.connect(self._on_refresh_worker_failed)
        worker.start()

    def _on_steam_icons_progress(self, done: int, total: int) -> None:
        self._paint_steam_meta_status(
            f"Refreshing game icons from Steam ({done}/{total})",
            done=done,
            total=total,
            stage="icons",
        )

    def _on_steam_icons_finished(self, payload: dict) -> None:
        self._steam_icons_worker = None
        quiet = bool(getattr(self, "_steam_refresh_quiet", False))
        chain = bool(getattr(self, "_steam_refresh_chain_names", False))
        self._steam_refresh_quiet = False
        self._steam_refresh_chain_names = False
        updated = int(payload.get("updated") or 0)
        total = int(payload.get("total") or 0)
        for app_id in payload.get("app_ids") or ():
            self.game_icons_cache.pop(str(app_id), None)

        # Patch table + live cards — full grid rebuild froze the shell.
        path_to_app: dict[str, str] = {}
        table = self.ui.table_clips
        table.setUpdatesEnabled(False)
        try:
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if not item:
                    continue
                clip_path = item.data(Qt.UserRole)
                if not clip_path:
                    continue
                parts = os.path.basename(str(clip_path)).split("_")
                if len(parts) >= 2 and parts[1].isdigit():
                    app_id = parts[1]
                    item.setIcon(self.get_game_icon(app_id, allow_download=False))
                    path_to_app[self._norm_clip_path_key(clip_path)] = app_id
        finally:
            table.setUpdatesEnabled(True)

        grid = getattr(self, "grid_clips", None)
        if grid is not None and path_to_app:
            from steempeg.ui.library.grid_view import ClipCard

            grid.setUpdatesEnabled(False)
            try:
                for i in range(grid.count()):
                    gitem = grid.item(i)
                    if gitem is None:
                        continue
                    app_id = path_to_app.get(
                        self._norm_clip_path_key(gitem.data(Qt.UserRole + 1))
                    )
                    if not app_id:
                        continue
                    card = grid.itemWidget(gitem)
                    if not isinstance(card, ClipCard) or not hasattr(card, "set_game_icon"):
                        continue
                    icon_path = games.game_icon_cache_path(self.cache_dir, app_id)
                    card.set_game_icon(icon_path)
            finally:
                grid.setUpdatesEnabled(True)

        msg = f"Refreshed {updated} of {total} game icon(s) from Steam."
        # Update the active player header icon if its game was refreshed.
        refreshed_ids = {str(aid) for aid in (payload.get("app_ids") or ())}
        if refreshed_ids:
            rows = getattr(self, "_library_clip_rows", None)
            if isinstance(rows, list) and rows:
                icon_paths_by_id = {
                    aid: games.game_icon_cache_path(self.cache_dir, aid)
                    for aid in refreshed_ids
                }
                rows_changed = False
                for idx, row in enumerate(rows):
                    aid = str(getattr(row, "app_id", "") or "").strip()
                    if aid not in icon_paths_by_id:
                        continue
                    new_path = icon_paths_by_id[aid]
                    if new_path and os.path.isfile(new_path) and getattr(row, "icon_disk_path", "") != new_path:
                        rows[idx] = replace(row, icon_disk_path=new_path)
                        rows_changed = True
                if rows_changed and hasattr(self, "_persist_clips_library_snapshot"):
                    self._persist_clips_library_snapshot()
        if refreshed_ids and hasattr(self, "_refresh_header_game_icon_shapes"):
            clip_path = self._current_header_clip_path() if hasattr(self, "_current_header_clip_path") else None
            active_app_id = self._app_id_for_clip_path(clip_path) if hasattr(self, "_app_id_for_clip_path") else None
            if active_app_id and str(active_app_id) in refreshed_ids:
                fresh_icon = games.game_icon_cache_path(self.cache_dir, str(active_app_id))
                if os.path.isfile(fresh_icon):
                    self.current_game_icon = fresh_icon
                self._refresh_header_game_icon_shapes()
        if quiet:
            logging.info("%s", msg)
        else:
            steempeg_information(self.ui, "Game icons", msg)
        banner_ids = getattr(self, "_startup_steam_banner_ids", None)
        if quiet and banner_ids:
            self._startup_steam_banner_ids = None
            self._steam_meta_refresh_active = True
            QTimer.singleShot(
                0,
                lambda ids=banner_ids, do_names=chain: self.refresh_steam_banners(
                    quiet=True, chain_names=do_names, app_ids=ids
                ),
            )
            return
        if chain:
            # Keep purple strip alive across the icons→names handoff.
            self._steam_names_after_icons = True
            self._steam_meta_refresh_active = True
            name_ids = getattr(self, "_startup_steam_name_ids", None)
            self._startup_steam_name_ids = None
            QTimer.singleShot(
                0,
                lambda ids=name_ids: self.refresh_steam_names(quiet=True, app_ids=ids),
            )
            return
        self._finish_steam_meta_status(msg, quiet=quiet)

    def refresh_steam_banners(
        self,
        *,
        quiet: bool = False,
        chain_names: bool = False,
        app_ids: list | None = None,
    ):
        """Re-download game hero banners from Steam for every app id in the library list."""
        if self._refresh_menu_busy():
            if hasattr(self, "set_status"):
                self.set_status("A library refresh job is already running…")
            return
        ids = list(app_ids) if app_ids is not None else sorted(self._collect_library_app_ids())
        if not ids:
            if chain_names:
                self._steam_names_after_icons = True
                self._steam_meta_refresh_active = True
                name_ids = getattr(self, "_startup_steam_name_ids", None)
                self._startup_steam_name_ids = None
                QTimer.singleShot(
                    0,
                    lambda nids=name_ids: self.refresh_steam_names(quiet=True, app_ids=nids),
                )
            return
        self._steam_refresh_quiet = bool(quiet)
        self._steam_refresh_chain_names = bool(chain_names)
        self._steam_names_after_icons = False
        self._paint_steam_meta_status(
            f"Refreshing game banners from Steam (0/{len(ids)})",
            done=0,
            total=len(ids),
            stage="icons",
        )

        worker = SteamBannersRefreshWorker(ids, self.cache_dir, self.ui, prefer_network=not quiet)
        self._steam_banners_worker = worker
        worker.progress.connect(self._on_steam_banners_progress)
        worker.finished_banners.connect(self._on_steam_banners_finished)
        worker.failed.connect(self._on_refresh_worker_failed)
        worker.start()

    def _on_steam_banners_progress(self, done: int, total: int) -> None:
        self._paint_steam_meta_status(
            f"Refreshing game banners from Steam ({done}/{total})",
            done=done,
            total=total,
            stage="icons",
        )

    def _on_steam_banners_finished(self, payload: dict) -> None:
        self._steam_banners_worker = None
        quiet = bool(getattr(self, "_steam_refresh_quiet", False))
        chain = bool(getattr(self, "_steam_refresh_chain_names", False))
        self._steam_refresh_quiet = False
        self._steam_refresh_chain_names = False
        updated = int(payload.get("updated") or 0)
        total = int(payload.get("total") or 0)
        msg = f"Refreshed {updated} of {total} game banner(s) from Steam."
        if quiet:
            logging.info("%s", msg)
        else:
            steempeg_information(self.ui, "Game banners", msg)
        if chain:
            self._steam_names_after_icons = True
            self._steam_meta_refresh_active = True
            name_ids = getattr(self, "_startup_steam_name_ids", None)
            self._startup_steam_name_ids = None
            QTimer.singleShot(
                0,
                lambda ids=name_ids: self.refresh_steam_names(quiet=True, app_ids=ids),
            )
            return
        self._finish_steam_meta_status(msg, quiet=quiet)

    def refresh_steam_names(self, *, quiet: bool = False, app_ids: list | None = None):
        """Re-fetch game names from Steam for every app id in the library list.

        ``app_ids`` limits the job. Startup passes only ids still named Unknown.
        """
        if self._refresh_menu_busy():
            if hasattr(self, "set_status"):
                self.set_status("A library refresh job is already running…")
            return
        ids = list(app_ids) if app_ids is not None else sorted(self._collect_library_app_ids())
        if not ids:
            self._steam_meta_refresh_active = False
            self._steam_names_after_icons = False
            return
        self._steam_refresh_quiet = bool(quiet)
        self._steam_refresh_chain_names = False
        after_icons = bool(getattr(self, "_steam_names_after_icons", False))
        self._paint_steam_meta_status(
            f"Refreshing game names from Steam (0/{len(ids)})",
            done=0,
            total=len(ids),
            stage="names",
        )
        # When chained, show the 50% floor immediately.
        if after_icons and hasattr(self, "update_status_indicator"):
            self.update_status_indicator(
                f"Refreshing game names from Steam (0/{len(ids)}) (50%)",
                "busy",
                scan_phase="loading",
            )

        worker = SteamNamesRefreshWorker(ids, self.ui, prefer_network=not quiet)
        self._steam_names_worker = worker
        worker.progress.connect(self._on_steam_names_progress)
        worker.finished_names.connect(self._on_steam_names_finished)
        worker.failed.connect(self._on_refresh_worker_failed)
        worker.start()

    def _on_steam_names_progress(self, done: int, total: int) -> None:
        # Throttle status paint — every id was flooding the UI thread.
        now = time.monotonic()
        last = float(getattr(self, "_steam_names_progress_paint_at", 0.0) or 0.0)
        if done < total and (now - last) < 0.12:
            return
        self._steam_names_progress_paint_at = now
        self._paint_steam_meta_status(
            f"Refreshing game names from Steam ({done}/{total})",
            done=done,
            total=total,
            stage="names",
        )

    def _apply_steam_names_to_clips_library(self, names: dict) -> int:
        """Patch table + live ClipCards in place — never rebuild the whole grid."""
        if not names or not hasattr(self.ui, "table_clips"):
            return 0
        by_id = {
            str(aid): str(name).strip()
            for aid, name in names.items()
            if str(aid).strip() and str(name or "").strip()
        }
        if not by_id:
            return 0

        touched = 0
        path_to_title: dict[str, str] = {}
        table = self.ui.table_clips
        table.setUpdatesEnabled(False)
        try:
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if not item:
                    continue
                clip_path = item.data(Qt.UserRole)
                if not clip_path:
                    continue
                parts = os.path.basename(str(clip_path)).split("_")
                if len(parts) < 2 or not parts[1].isdigit():
                    continue
                app_id = parts[1]
                name = by_id.get(app_id)
                if not name:
                    continue
                title = f"   {name}"
                if item.text() != title:
                    item.setText(title)
                    touched += 1
                path_to_title[self._norm_clip_path_key(clip_path)] = name
        finally:
            table.setUpdatesEnabled(True)

        grid = getattr(self, "grid_clips", None)
        if grid is not None and path_to_title:
            grid.setUpdatesEnabled(False)
            try:
                from steempeg.ui.library.grid_view import ClipCard

                for i in range(grid.count()):
                    gitem = grid.item(i)
                    if gitem is None:
                        continue
                    key = self._norm_clip_path_key(gitem.data(Qt.UserRole + 1))
                    title = path_to_title.get(key)
                    if not title:
                        continue
                    card = grid.itemWidget(gitem)
                    if isinstance(card, ClipCard) and hasattr(card, "set_title"):
                        card.set_title(title)
            finally:
                grid.setUpdatesEnabled(True)
        return touched

    def _on_steam_names_finished(self, payload: dict) -> None:
        self._steam_names_worker = None
        quiet = bool(getattr(self, "_steam_refresh_quiet", False))
        self._steam_refresh_quiet = False
        self._steam_refresh_chain_names = False
        names = payload.get("names") or {}
        for app_id, name in names.items():
            self.game_names_cache[app_id] = name
        self.save_json_cache()

        # In-place title patch — full build_netflix_grid() froze the shell here.
        self._apply_steam_names_to_clips_library(names)
        if names:
            by_id = {
                str(aid).strip(): str(name).strip()
                for aid, name in names.items()
                if str(aid).strip() and str(name or "").strip()
            }
            rows = getattr(self, "_library_clip_rows", None)
            if by_id and isinstance(rows, list) and rows:
                rows_changed = False
                for idx, row in enumerate(rows):
                    aid = str(getattr(row, "app_id", "") or "").strip()
                    resolved = by_id.get(aid)
                    if not resolved:
                        continue
                    new_title = f"   {resolved}"
                    if getattr(row, "game_name", "") != new_title:
                        rows[idx] = replace(row, game_name=new_title)
                        rows_changed = True
                if rows_changed and hasattr(self, "_persist_clips_library_snapshot"):
                    self._persist_clips_library_snapshot()

        if hasattr(self, "apply_screenshot_game_names"):
            try:
                self.apply_screenshot_game_names(names)
            except Exception:
                logging.debug("Screenshot name apply after Steam refresh failed", exc_info=True)
        updated = int(payload.get("updated") or 0)
        total = int(payload.get("total") or 0)
        msg = f"Refreshed {updated} of {total} game name(s) from Steam."
        if quiet:
            logging.info("%s", msg)
        else:
            steempeg_information(self.ui, "Game names", msg)
        self._finish_steam_meta_status(msg, quiet=quiet)

    def recheck_clip_health(self):
        """Full health pass for listed clips (ffprobe when needed). Off the UI thread."""
        if not hasattr(self.ui, "table_clips"):
            return
        if self._refresh_menu_busy():
            if hasattr(self, "set_status"):
                self.set_status("A library refresh job is already running…")
            return

        clip_paths = []
        for row in range(self.ui.table_clips.rowCount()):
            item = self.ui.table_clips.item(row, 0)
            if not item:
                continue
            clip_path = item.data(Qt.UserRole)
            if clip_path and os.path.isdir(clip_path):
                clip_paths.append(clip_path)
        if not clip_paths:
            return

        self._ensure_clip_health_cache()
        if hasattr(self, "set_status"):
            self.set_status(f"Re-checking clip health (0/{len(clip_paths)})…")

        worker = ClipHealthRecheckWorker(
            clip_paths, getattr(self, "_clip_health_cache", {}), self.ui
        )
        self._health_recheck_worker = worker
        worker.progress.connect(self._on_health_recheck_progress)
        worker.finished_recheck.connect(self._on_health_recheck_finished)
        worker.failed.connect(self._on_refresh_worker_failed)
        worker.start()

    def recheck_rendered_health(self) -> None:
        """Force-reprobe duration health for rendered output files off the UI thread."""
        if not hasattr(self, "table_rendered"):
            if hasattr(self, "_ensure_rendered_widgets"):
                self._ensure_rendered_widgets()
        table = getattr(self, "table_rendered", None)
        if table is None:
            return
        if self._refresh_menu_busy():
            if hasattr(self, "set_status"):
                self.set_status("A library refresh job is already running…")
            return

        paths: list[str] = []
        for row in range(table.rowCount()):
            cell = table.item(row, 0)
            if not cell:
                continue
            path = cell.data(Qt.ItemDataRole.UserRole)
            if path and os.path.isfile(path):
                paths.append(path)
        if not paths:
            if hasattr(self, "set_status"):
                self.set_status("No rendered files to check.")
            return

        self._ensure_rendered_health_cache()
        if hasattr(self, "set_status"):
            self.set_status(f"Re-checking rendered health (0/{len(paths)})…")

        worker = RenderedHealthRecheckWorker(
            paths, getattr(self, "cache_dir", None), self.ui
        )
        self._rendered_health_recheck_worker = worker
        worker.progress.connect(self._on_rendered_health_recheck_progress)
        worker.finished_recheck.connect(self._on_rendered_health_recheck_finished)
        worker.failed.connect(self._on_refresh_worker_failed)
        worker.start()

    def _on_rendered_health_recheck_progress(self, done: int, total: int) -> None:
        if hasattr(self, "set_status"):
            self.set_status(f"Re-checking rendered health ({done}/{total})…")

    def _on_rendered_health_recheck_finished(self, payload: dict) -> None:
        self._rendered_health_recheck_worker = None
        results = payload.get("results") or {}
        counts = payload.get("counts") or {}
        total = int(payload.get("total") or len(results))
        for path, assessment in results.items():
            self._store_rendered_health_cache(path, assessment)
        if results:
            self._save_rendered_health_cache()
            self._rendered_health_cache_dirty = 0

        healthy = int(counts.get(health.ClipHealth.HEALTHY.value, 0))
        degraded = int(counts.get(health.ClipHealth.DEGRADED.value, 0))
        cured = int(counts.get(health.ClipHealth.CURED.value, 0))
        dead = int(counts.get(health.ClipHealth.DEAD.value, 0))

        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()
        if hasattr(self, "set_status"):
            self.set_status(
                f"Rendered health: {healthy} healthy · {degraded} issues · "
                f"{cured} cured · {dead} dead"
            )
        steempeg_information(
            self.ui,
            "Rendered health",
            f"Checked {total} file(s).\n\n"
            f"Healthy: {healthy}\n"
            f"Issues: {degraded}\n"
            f"Cured: {cured}\n"
            f"Dead: {dead}\n\n"
            "This checks duration metadata only — not mid-file A/V corruption.",
        )
        if hasattr(self, "update_status_indicator") and not getattr(self, "_is_rendering", False):
            self.update_status_indicator("Ready", "ready")

    def _on_health_recheck_progress(self, done: int, total: int) -> None:
        if hasattr(self, "set_status"):
            self.set_status(f"Re-checking clip health ({done}/{total})…")

    def _on_health_recheck_finished(self, payload: dict) -> None:
        """Applies re-check results to the rows and reports totals, counting salvage-verified rows as Cured."""
        self._health_recheck_worker = None
        results = payload.get("results") or {}
        counts = payload.get("counts") or {}
        cache = payload.get("health_cache")
        if isinstance(cache, dict):
            self._clip_health_cache = cache
            self._save_clip_health_cache()

        shown_counts = dict(counts)
        cured_seen = set()
        for row in range(self.ui.table_clips.rowCount()):
            item = self.ui.table_clips.item(row, 0)
            if not item:
                continue
            clip_path = item.data(Qt.UserRole)
            if not clip_path:
                continue
            norm = os.path.normpath(clip_path)
            entry = results.get(norm)
            if not entry:
                continue
            level, issues = entry
            item.setData(_CLIP_HEALTH_ROLE, level)
            item.setData(_CLIP_HEALTH_ISSUES_ROLE, "\n".join(issues or []))
            if item.data(_CLIP_CURED_ROLE) and norm not in cured_seen:
                cured_seen.add(norm)
                shown_counts[level] = max(0, int(shown_counts.get(level, 0)) - 1)
                cured_key = health.ClipHealth.CURED.value
                shown_counts[cured_key] = int(shown_counts.get(cured_key, 0)) + 1
        counts = shown_counts

        if hasattr(self, "build_netflix_grid"):
            self.build_netflix_grid()
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()

        checked = int(payload.get("checked") or len(results))
        healthy = int(counts.get(health.ClipHealth.HEALTHY.value, 0))
        cured = int(counts.get(health.ClipHealth.CURED.value, 0))
        issues_n = int(counts.get(health.ClipHealth.DEGRADED.value, 0))
        dead = int(counts.get(health.ClipHealth.DEAD.value, 0))
        status = (
            f"Re-checked {checked} clip(s) — "
            f"healthy {healthy + cured}, issues {issues_n}, dead {dead}."
        )
        if hasattr(self, "set_status"):
            self.set_status(status)

        body = (
            f"Checked {checked} clip(s).\n\n"
            f"Healthy: {healthy}\n"
            f"Cured: {cured}\n"
            f"Issues: {issues_n}\n"
            f"Dead: {dead}"
        )
        steempeg_information(self.ui, "Clip health re-check", body)
        if hasattr(self, "update_status_indicator") and not getattr(self, "_is_rendering", False):
            self.update_status_indicator("Ready", "ready")

    def _on_refresh_worker_failed(self, message: str) -> None:
        quiet = bool(getattr(self, "_steam_refresh_quiet", False))
        chain = bool(getattr(self, "_steam_refresh_chain_names", False))
        self._steam_refresh_quiet = False
        self._steam_refresh_chain_names = False
        self._health_recheck_worker = None
        self._rendered_health_recheck_worker = None
        self._rendered_remux_worker = None
        self._steam_icons_worker = None
        self._steam_banners_worker = None
        self._steam_names_worker = None
        banner_ids = getattr(self, "_startup_steam_banner_ids", None)
        if quiet and banner_ids:
            self._startup_steam_banner_ids = None
            self._steam_meta_refresh_active = True
            QTimer.singleShot(
                0,
                lambda ids=banner_ids, do_names=chain: self.refresh_steam_banners(
                    quiet=True, chain_names=do_names, app_ids=ids
                ),
            )
            return
        if chain:
            # Icons failed mid-Full chain — keep strip busy and try names.
            self._steam_names_after_icons = True
            self._steam_meta_refresh_active = True
        else:
            self._steam_meta_refresh_active = False
            self._steam_names_after_icons = False
        if hasattr(self, "set_status"):
            self.set_status(f"Refresh failed: {message}")
        if quiet:
            logging.warning("Startup Steam refresh failed: %s", message)
            if chain:
                name_ids = getattr(self, "_startup_steam_name_ids", None)
                self._startup_steam_name_ids = None
                QTimer.singleShot(
                    0,
                    lambda ids=name_ids: self.refresh_steam_names(quiet=True, app_ids=ids),
                )
            elif hasattr(self, "update_status_indicator"):
                self.update_status_indicator("Ready", "ready")
            return
        steempeg_information(
            self.ui,
            "Refresh failed",
            f"Something went wrong during the background refresh.\n\n{message}",
        )
        if hasattr(self, "update_status_indicator") and not chain:
            self.update_status_indicator("Ready", "ready")
